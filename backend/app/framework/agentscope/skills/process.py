"""Own one isolated interpreter, including descendants and both output pipes."""
import asyncio
import os
import signal
import subprocess
import sys
from contextlib import suppress
from pathlib import Path

from .catalog import joined


class OutputLimitExceeded(Exception):
    pass


async def read_pipe(stream, limit):
    data = bytearray()
    while chunk := await stream.read(65536):
        if len(data) + len(chunk) > limit:
            raise OutputLimitExceeded
        data.extend(chunk)
    return data


async def send(stream, data, release_input):
    try:
        async with release_input():
            stream.write(data)
            await stream.drain()
    finally:
        stream.close()


def windows_job(pid):
    import win32api
    import win32con
    import win32job

    job = win32job.CreateJobObject(None, "")
    try:
        info = win32job.QueryInformationJobObject(job, win32job.JobObjectExtendedLimitInformation)
        info["BasicLimitInformation"]["LimitFlags"] |= win32job.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        win32job.SetInformationJobObject(job, win32job.JobObjectExtendedLimitInformation, info)
        handle = win32api.OpenProcess(win32con.PROCESS_SET_QUOTA | win32con.PROCESS_TERMINATE, False, pid)
        try:
            win32job.AssignProcessToJobObject(job, handle)
        finally:
            handle.Close()
    except BaseException:
        job.Close()
        raise
    return job


async def drain(stream):
    while await stream.read(65536):
        pass


async def stop_tree(start, job, pipes):
    # A cancelled caller can leave creation in flight. Do not lose the returned handle.
    await asyncio.gather(start, return_exceptions=True)
    if job is not None:
        job.Close()
    if start.cancelled() or start.exception() is not None:
        return
    process = start.result()
    process.stdin.close()
    if os.name == "nt":
        if job is None and process.returncode is None:
            process.kill()
    else:
        with suppress(ProcessLookupError):
            os.killpg(process.pid, signal.SIGTERM)
    for task in pipes:
        task.cancel()
    await asyncio.gather(*pipes, return_exceptions=True)
    done = asyncio.gather(process.wait(), drain(process.stdout), drain(process.stderr))
    if os.name != "nt":
        await asyncio.wait([done], timeout=2)
        with suppress(ProcessLookupError):
            os.killpg(process.pid, signal.SIGKILL)
    await done


async def run_process(root, path, work, data, release_input, *, operation_id=None):
    env = {"LANG": "C.UTF-8", "TEMP": str(work), "TMP": str(work), "TMPDIR": str(work)}
    if operation_id is not None:
        env["AGENT_OPERATION_ID"] = operation_id
    if os.name == "nt":
        env["SystemRoot"] = os.environ["SystemRoot"]
    start = asyncio.create_task(asyncio.create_subprocess_exec(
        sys.executable, "-I", "-B", Path(__file__).with_name("bootstrap_script.py"), root, path,
        cwd=work, env=env, start_new_session=os.name != "nt",
        creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
        stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE))
    job = None
    pipes = []
    try:
        process = await asyncio.shield(start)
        if os.name == "nt":
            job = windows_job(process.pid)
        pipes = [asyncio.create_task(op) for op in (
            send(process.stdin, data, release_input), read_pipe(process.stdout, 1024 * 1024),
            read_pipe(process.stderr, 65536))]
        _, stdout, _ = await asyncio.gather(*pipes)
        if await process.wait() != 0:
            raise ValueError
        return stdout.decode()
    finally:
        await joined(stop_tree(start, job, pipes))


async def cancel_processes(tasks):
    for task in tasks:
        if not task.cancelling():
            task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)
