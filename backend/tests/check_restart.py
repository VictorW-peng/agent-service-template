"""Exercise the five documented hard-stop windows. Run from backend with
uv run --locked python tests/check_restart.py.
Set STORE_TEST_POSTGRESQL_URL only for a dedicated PostgreSQL test database.
"""
import argparse
import asyncio
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
from uuid import uuid4


WINDOWS = ("accepted", "partial", "preview", "sdk-saved", "committed")


def wait_until(check, timeout=45):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = check()
        if value:
            return value
        time.sleep(0.05)
    raise TimeoutError("Restart scenario did not reach the requested boundary")


def exercise(directory, window):
    env = dict(os.environ, OPENAI_MODEL="restart-check", OPENAI_API_KEY="fixture",
               OPENAI_BASE_URL="http://fixture.invalid/v1", NACOS_MCP_POLICY_DATA_ID="",
               AGENT_ID="restart-" + uuid4().hex, AGENT_WORKSPACE_DIR=str(directory / "workspace"))
    script = [sys.executable, str(Path(__file__).resolve()), "--worker", str(directory), window]
    env["PYTHON_DOTENV_DISABLED"] = "1"
    env["AGENT_PRINCIPAL_ID"] = "restart-check"
    env.pop("POSTGRESQL_DATABASE_URL", None)
    env.pop("POSTGRESQL_MIGRATION_URL", None)
    postgres = env.pop("STORE_TEST_POSTGRESQL_URL", None)
    if postgres:
        env["POSTGRESQL_DATABASE_URL"] = postgres
    with subprocess.Popen([*script, "--phase", "create"], env=env) as child:
        try:
            def stopped_at_boundary():
                if child.poll() is not None:
                    raise RuntimeError(f"Scenario process exited with status {child.returncode}")
                return (directory / "visible.json").exists()
            # Preparing the history for a crash window can exceed 90 seconds
            # over a remote PostgreSQL connection. Keep each run's own deadline.
            wait_until(stopped_at_boundary, timeout=240 if postgres else 90)
        finally:
            child.kill()
            child.wait()
    before = (directory / "calls").read_bytes()
    (directory / "at-crash.calls").write_bytes(before)
    for phase in ("first-restart", "second-restart"):
        subprocess.run([*script, "--phase", phase], env=env, check=True, timeout=90)
        if phase == "first-restart":
            assert (directory / "calls").read_bytes() == before, "Restart replayed an input or tool"
    print(f"PASS {window}", flush=True)


def worker(directory, window, phase):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from contextlib import aclosing
    from dataclasses import replace
    from unittest.mock import patch
    from fastapi.testclient import TestClient
    from support.runs import model_client, model_stream
    import httpx2 as httpx
    from app.framework.agentscope.service import AgentService
    from app.main import create_app
    from app.framework.db.store import Store
    from app.bootstrap import application as default_app
    from app.extensions import RunHooks

    reached = threading.Event()
    armed = threading.Event()
    prefix_saved = asyncio.Event()

    async def barrier():
        reached.set()
        await asyncio.Event().wait()

    def log_call(value):
        with (directory / "calls").open("a", encoding="utf-8") as stream:
            stream.write(value + "\n")

    def lookup(key: str) -> str:
        """Look up a verification value."""
        log_call("tool:" + key)
        return key.upper()

    class PreviewStream(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield model_stream({"content": "prefix"}, None).content
            await prefix_saved.wait()
            yield model_stream({"content": "unconfirmed"}, None).content
            # Keep the SDK from finishing its reply or invoking the archive.
            await asyncio.Event().wait()

    def model(request):
        body = json.loads(request.content)
        messages = body["messages"]
        prompt = next(msg for msg in reversed(messages) if msg["role"] == "user")
        log_call("model")
        if armed.is_set() and window == "preview":
            return httpx.Response(200, headers={"content-type": "text/event-stream"}, stream=PreviewStream())
        choices = []
        if armed.is_set() and window == "partial" and "crash-window" in str(prompt) and messages[-1]["role"] != "tool":
            calls = [{"index": i, "id": key, "type": "function",
                      "function": {"name": "lookup", "arguments": json.dumps({"key": key})}}
                     for i, key in enumerate(("known", "pending"))]
            choices = [({"role": "assistant", "content": "partial"}, None),
                       ({"tool_calls": calls}, "tool_calls")]
        elif "check-followup" in str(prompt):
            choices = [({"role": "assistant", "content": "original" if "after-original" in str(messages) else "regenerated"}, "stop")]
        else:
            choices = [({"role": "assistant", "content": "persisted answer"}, "stop")]
        frames = []
        for delta, reason in choices:
            chunk = {"id": "restart", "model": "restart", "created": 1, "object": "chat.completion.chunk",
                     "choices": [{"index": 0, "delta": delta, "finish_reason": reason}]}
            frames.append("data: " + json.dumps(chunk) + "\n\n")
        return httpx.Response(200, headers={"content-type": "text/event-stream"},
                              text="".join(frames) + "data: [DONE]\n\n")

    execute, append, finish = AgentService.execute, Store.append, Store.finish

    async def execute_at_boundary(service, *args, **kwargs):
        if armed.is_set() and window == "accepted":
            await barrier()
        return await execute(service, *args, **kwargs)

    async def append_at_boundary(store, rid, event_type, payload, **kwargs):
        preview = armed.is_set() and window == "preview" and event_type == "answer.delta"
        if preview and prefix_saved.is_set():
            await barrier()
        result = await append(store, rid, event_type, payload, **kwargs)
        if preview:
            prefix_saved.set()
        if armed.is_set() and window == "partial" and event_type == "tool.started" and payload["tool_call_id"] == "pending":
            await barrier()
        return result

    async def finish_at_boundary(store, rid, status, **kwargs):
        if armed.is_set() and window == "sdk-saved" and status == "completed":
            await barrier()
        result = await finish(store, rid, status, **kwargs)
        if armed.is_set() and window == "committed" and status == "completed":
            await barrier()
        return result

    def open_client(**kwargs):
        return model_client(model, **kwargs)

    def bind(run):
        async def archive(answer):
            log_call("archive:" + run.run_id)
        return RunHooks(after_saved=archive)

    application = create_app(business=replace(default_app, local_tools=(lookup,), bind=bind))
    with patch("app.framework.agentscope.model.DefaultAsyncHttpxClient", open_client), patch.object(AgentService, "execute", execute_at_boundary), \
         patch.object(Store, "append", append_at_boundary), patch.object(Store, "finish", finish_at_boundary), \
         TestClient(application) as client:
        backend = client.app.state.runs.store.engine.dialect.name
        assert backend == ("postgresql" if os.getenv("POSTGRESQL_DATABASE_URL") else "sqlite")
        print(f"{window} {phase}: {backend}", flush=True)
        if phase == "create":
            first = client.post("/api/runs", json={"input": "baseline"})
            assert first.status_code == 202, first.text
            sid, baseline = first.json()["session_id"], first.json()["run_id"]
            wait_until(lambda: client.get("/api/runs/" + baseline).json()["status"] == "completed")
            def add_turn(question):
                accepted = client.post("/api/runs", json={"input": question, "session_id": sid})
                assert accepted.status_code == 202, accepted.text
                run = accepted.json()["run_id"]
                wait_until(lambda: client.get("/api/runs/" + run).json()["status"] == "completed")
                return run
            original = add_turn("crash-window")
            head = add_turn("after-original")
            armed.set()
            attempt = client.post("/api/runs/" + original + "/retry")
            assert attempt.status_code == 202, attempt.text
            rid = attempt.json()["run_id"]
            assert reached.wait(40), "Crash barrier was not reached"
            visible = client.get("/api/runs/" + rid).json()
            if window == "preview":
                assert visible["status"] == "running" and visible["answer"] == "prefix", visible

                async def preview():
                    runs = application.state.runs
                    cursor = await runs.revision(sid)
                    async with asyncio.timeout(10), aclosing(runs.subscribe(sid, cursor, live=True)) as stream:
                        ready = await anext(stream)
                        assert ready["active_run_id"] == rid and ready["through"] == 1, ready
                        row = await anext(stream)
                        assert row == dict(type="answer.preview", session_id=sid, run_id=rid,
                                           n=2, text="unconfirmed"), row

                client.portal.call(preview)
            archived = (directory / "calls").read_text(encoding="utf-8").splitlines().count("archive:" + rid)
            assert archived == int(window in ("sdk-saved", "committed")), archived
            if window == "partial":
                assert visible["answer"] == "partial", visible
                assert {t["tool_call_id"] for t in visible["tools"]} == {"known", "pending"}, visible
            # Publish the marker only after serialization and fs close.
            staging = directory / "visible.pending"
            staging.write_text(json.dumps([sid, baseline, original, head, rid, visible]), encoding="utf-8")
            staging.replace(directory / "visible.json")
            threading.Event().wait()
        else:
            sid, baseline, original, head, rid, visible = json.loads((directory / "visible.json").read_text(encoding="utf-8"))
            snapshot = client.get("/api/sessions/" + sid).json()
            restored = client.get("/api/runs/" + rid).json()
            assert [r["run_id"] for r in snapshot["runs"]] == [baseline, original, head, rid], snapshot
            assert restored["retry_of_run_id"] == original, restored
            assert restored == snapshot["runs"][-1], restored
            assert restored["base_run_id"] == baseline, restored
            assert snapshot["active_run_id"] is None, snapshot
            assert snapshot["context_head_run_id"] == (rid if window == "committed" else head), snapshot
            assert restored["status"] == ("completed" if window == "committed" else "interrupted"), restored
            expected = {"accepted": "", "partial": "partial", "preview": "prefix"}.get(window, "persisted answer")
            assert restored["answer"] == expected == visible["answer"], restored
            if window == "partial":
                by_id = {t["tool_call_id"]: t for t in restored["tools"]}
                assert by_id["known"]["output"] == "KNOWN", restored
                assert by_id["pending"]["status"] == "unknown", restored
            checkpoint = directory / "restored.json"
            if phase == "first-restart":
                checkpoint.write_text(json.dumps(snapshot), encoding="utf-8")
            else:
                assert json.loads(checkpoint.read_text(encoding="utf-8")) == snapshot, snapshot
                assert (directory / "calls").read_bytes() == (directory / "at-crash.calls").read_bytes()
                followup = client.post("/api/runs", json={"session_id": sid, "input": "check-followup"}).json()
                def result():
                    run = client.get("/api/runs/" + followup["run_id"]).json()
                    return run["answer"] if run["status"] == "completed" else None
                assert wait_until(result) == ("regenerated" if window == "committed" else "original")
                assert client.delete("/api/sessions/" + sid).status_code == 204


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--window", choices=WINDOWS)
    parser.add_argument("--worker", nargs=2, metavar=("DIRECTORY", "WINDOW"))
    parser.add_argument("--phase", choices=("create", "first-restart", "second-restart"))
    args = parser.parse_args()
    if args.worker:
        worker(Path(args.worker[0]), args.worker[1], args.phase)
    else:
        for stage in (args.window,) if args.window else WINDOWS:
            with tempfile.TemporaryDirectory() as scratch:
                exercise(Path(scratch), stage)
