"""Run J01 locally with the Agent interpreter and a separate locked MCP interpreter."""

import argparse
from contextlib import contextmanager, redirect_stderr, redirect_stdout
import io
import json
import os
from pathlib import Path
import secrets
import socket
import subprocess
import sys
import tempfile
import time
from urllib.error import URLError
from urllib.request import build_opener, ProxyHandler


HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]


def audit_events(text, event):
    for line in text.splitlines():
        if line.startswith("{"):
            record = json.loads(line)
            if record.get("event_type") == event:
                yield record


@contextmanager
def service(options, directory, credentials):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    url = f"http://127.0.0.1:{port}"
    log = directory / "server.log"
    app = directory / "instance"
    app.mkdir()
    command = [options.mcp_python, "-B", "-u", HERE / "equipment.py", options.mcp_root, app, str(port)]
    env = dict(os.environ, **credentials, APP_ENV="local", NACOS_ENABLED="false", NACOS_REQUIRED="false",
               OBSERVABILITY_AUDIT_INCLUDE_START="true", PYTHONUTF8="1", PYTHONDONTWRITEBYTECODE="1")
    env.pop("JOINT_WRITE_APP", None)
    if options.writes:
        from app.framework.config.settings import service_identity
        env["JOINT_WRITE_APP"] = service_identity()[1]
    http = build_opener(ProxyHandler({}))
    with log.open("wb") as output:
        process = subprocess.Popen(command, cwd=directory, env=env, stdout=output, stderr=subprocess.STDOUT)
        try:
            deadline = time.monotonic() + 60
            while time.monotonic() < deadline:
                if process.poll() is not None:
                    raise RuntimeError("MCP process stopped before readiness")
                try:
                    with http.open(url + "/health/readiness", timeout=1) as response:
                        assert "equipment" in json.load(response)["modules"]
                        break
                except (URLError, TimeoutError):
                    time.sleep(0.1)
            else:
                raise TimeoutError("MCP readiness")
            yield url, app, log
            assert process.poll() is None
        finally:
            if process.poll() is None:
                process.terminate()
            process.wait(timeout=20)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mcp-root", required=True, type=Path)
    parser.add_argument("--mcp-python", required=True, type=Path)
    parser.add_argument("--writes", action="store_true", help="Check confirmed writes on the disposable source")
    options = parser.parse_args()
    options.mcp_root = options.mcp_root.resolve(strict=True)
    options.mcp_python = options.mcp_python.absolute()
    if not __debug__:
        parser.error("Assertions must be enabled")
    sys.path[:0] = [str(ROOT / "backend"), str(ROOT / "backend/tests")]
    from app.framework.config.environment import CONFIG_KEYS

    # Clear Agent settings and the MCP template's own configuration before either starts.
    for key in (*CONFIG_KEYS, "APP_ENV", "STORE_TEST_POSTGRESQL_URL"):
        os.environ.pop(key, None)
    for key in list(os.environ):
        if key.upper().startswith(("APP_", "MCP_", "NACOS_", "SERVER_", "DEMO_", "EQUIPMENT_",
                                   "OBSERVABILITY_", "SECURITY_")):
            del os.environ[key]
    os.environ.update(PYTHON_DOTENV_DISABLED="1", NO_PROXY="127.0.0.1,localhost", APP_ENV="local")
    credentials = {key: secrets.token_urlsafe(36) for key in (
        "SECURITY_BEARER_TOKEN", "MCP_DELEGATION_SECRET", "OBSERVABILITY_AUDIT_HMAC_SECRET")}
    temp = ROOT / ".codex-temp"
    temp.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="equipment-", dir=temp) as folder:
        directory = Path(folder)
        with service(options, directory, credentials) as (url, app, log):
            captured = io.StringIO()
            with redirect_stderr(captured), redirect_stdout(captured):
                if options.writes:
                    from write_probe import exercise
                else:
                    from agent_probe import exercise
                probe = exercise(url, app, credentials)
            deadline = time.monotonic() + 12
            while True:
                text = log.read_text("utf-8")
                finished = list(audit_events(text, "tool.finished"))
                if len(finished) >= len(probe.sent):
                    break
                if time.monotonic() > deadline:
                    raise TimeoutError("missing MCP audit events")
                time.sleep(0.1)
            probe.verify(captured.getvalue(), text, finished, list(audit_events(text, "tool.started")),
                         [json.loads(line) for line in (app / "source.jsonl").read_text("utf-8").splitlines()])
    print("J01 writes PASS" if options.writes else "J01 PASS")


if __name__ == "__main__":
    main()
