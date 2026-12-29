"""Exercise the installed command-line interfaces outside a template checkout."""
import json
import os
import shutil
import socket
import subprocess
import sys
import sysconfig
import time
from pathlib import Path

import pytest

from app.framework.config.environment import CONFIG_KEYS

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture
def service(tmp_path, monkeypatch):
    # Importing the application in the pytest process resolves local defaults.
    # Let the installed service resolve its own selection and process overrides.
    for key in (*CONFIG_KEYS, "APP_ENV", "APP_ENV_FILE"):
        monkeypatch.delenv(key, raising=False)
    for name in ("template.json", "startup.json", "pyproject.toml", "uv.lock", "uv.toml", ".python-version",
                 ".env.example", ".gitignore", "AGENTS.md"):
        shutil.copyfile(ROOT / name, tmp_path / name)
    shutil.copy(ROOT / ("service.ps1" if os.name == "nt" else "service.sh"), tmp_path)
    for directory in ("app", "scripts"):
        shutil.copytree(ROOT / directory, tmp_path / directory,
                        ignore=shutil.ignore_patterns("tests", "__pycache__"))
    return tmp_path


def command(service, script, *args):
    return subprocess.run([sys.executable, "-I", service / "scripts" / script, *args],
                          cwd=service.parent, capture_output=True, text=True)


def test_project_name_is_local_to_the_service_and_safe_for_pid_files(service):
    def name():
        return command(service, "service_identity.py")

    assert name().stdout.strip() == "agent-service-template-backend"
    manifest = service / "application.json"
    manifest.write_text('{"name":"chat-agent","version":"1.0.0"}')
    assert name().stdout.strip() == "chat-agent"
    manifest.write_text('{"name":"../other","version":"1.0.0"}')
    assert name().returncode != 0
    manifest.write_text('{"name":"chat-agent","version":"01.0.0"}')
    assert name().returncode != 0


def test_service_root_has_only_two_entrypoints():
    scripts = {p.name for p in ROOT.iterdir() if p.suffix in {".sh", ".ps1", ".bat", ".cmd"}}
    assert scripts == {"service.sh", "service.ps1"}
    assert not (ROOT / "windows").exists()


def create_venv(service):
    path = service / ".venv"
    subprocess.run([sys.executable, "-m", "venv", "--without-pip", path], check=True)
    return path


def service_command(service, *args):
    if os.name == "nt":
        return ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass",
                "-File", service / "service.ps1", *args]
    return ["bash", service / "service.sh", *args]


def control(service, *args):
    return subprocess.run(service_command(service, *args), cwd=service.parent, capture_output=True, timeout=120)


def test_service_help_is_read_only(service):
    result = control(service)
    assert result.returncode == 0, result.stderr
    for word in ("setup [local]", "install", "run ", "start", "restart", "stop", "status", "logs", "test", "verify", "clean",
                 ".env.local", ".env.test", ".runtime"):
        assert word.encode() in result.stdout
    assert b"build" not in result.stdout
    assert control(service, "build").returncode == 2
    assert control(service, "unknown").returncode == 2
    assert not (service / ".runtime").exists()


def test_service_forwards_selectors_and_pytest_exit_codes(service, monkeypatch):
    venv = create_venv(service)
    site = next(venv.rglob("site-packages"))
    (site / "local-pytest.pth").write_text(sysconfig.get_path("purelib") + "\n", encoding="utf-8")
    monkeypatch.setenv("PYTEST_DISABLE_PLUGIN_AUTOLOAD", "1")
    for group in ("tests/business", "tests/framework", "scripts/tests"):
        folder = service / group
        folder.mkdir(parents=True)
        test = folder / f"test_{group.replace('/', '_')}.py"
        test.write_text("def test_selected(): pass\ndef test_other(): assert False\n")
    runtime = service / ".runtime"
    runtime.mkdir()
    record = runtime / "other.pid"
    record.write_text(str(os.getpid()))
    node = "tests/business/test_tests_business.py"
    assert control(service, "test", node + "::test_selected").returncode == 0
    assert control(service, "test", "-k", "selected and not other").returncode == 0
    assert control(service, "test", "-k", "nothing_matches").returncode == 5
    assert control(service, "test").returncode == 2
    failed = control(service, "test", node)
    assert failed.returncode == 1 and b"test_other" in failed.stdout
    assert control(service, "verify").returncode != 0
    record.unlink()
    full = control(service, "verify")
    assert full.returncode and b"3 failed, 3 passed" in full.stdout


def wait_for_output(process, output, marker):
    deadline = time.monotonic() + 20
    while marker not in output.read_bytes() and process.poll() is None and time.monotonic() < deadline:
        time.sleep(0.1)
    assert marker in output.read_bytes(), output.read_bytes()
    assert process.poll() is None


def test_service_diagnostics_are_read_only(service):
    runtime = service / ".runtime"
    assert control(service, "status").returncode == 3
    assert control(service, "logs").returncode != 0
    assert not runtime.exists()
    create_venv(service)
    if os.name == "nt":
        runtime /= "windows"
        log, record = runtime / "service.log", runtime / "service.json"
        stale = json.dumps(dict(root=str(service), token="1" * 32, processId=2147483647,
                                created="1", executable=sys.executable))
    else:
        log, record = (runtime / f"agent-service-template-backend.{ext}" for ext in ("log", "pid"))
        stale = "2147483647"
    runtime.mkdir(parents=True)
    record.write_text(stale)
    log.write_text("first line\n" + "middle\n" * 100 + "last line\n")
    result = control(service, "status")
    assert result.returncode not in (0, 3) and b"stale" in (result.stderr + result.stdout).lower()
    output = service / "console"
    with output.open("wb") as stream, subprocess.Popen(
        service_command(service, "logs"), cwd=service.parent, stdout=stream, stderr=subprocess.STDOUT
    ) as logs:
        try:
            wait_for_output(logs, output, b"last line")
            assert b"first line" not in output.read_bytes()
            with log.open("a") as target:
                target.write("new event\n")
            wait_for_output(logs, output, b"new event")
            assert output.read_bytes().count(b"last line") == 1
        finally:
            logs.terminate()
    assert record.read_text() == stale
    assert set(runtime.iterdir()) == {record, log}


@pytest.fixture
def http_service(service, monkeypatch):
    """A real managed process with a controllable HTTP response, no application dependencies."""
    create_venv(service)
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        monkeypatch.setenv("SERVER_PORT", str(sock.getsockname()[1]))
    monkeypatch.setenv("AGENT_API_PREFIX", "/custom")
    (service / "app/serve.py").write_text("""
from http.server import HTTPServer, BaseHTTPRequestHandler
from pathlib import Path
import json
import os
import sys
import time

if "--check" in sys.argv:
    assert os.environ["APP_ENV"] == "production"
    assert sys.argv[1:] == ["--check", "--expected-name", "quality-agent", "--expected-version", "1.0.0"]
    if Path("invalid").exists():
        sys.exit("invalid production config")
    sys.exit(0)

class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        ready = self.path == os.environ["AGENT_API_PREFIX"] + "/health" and not Path("busy").exists()
        self.send_response(200 if ready else 503)
        self.end_headers()
        if os.environ["APP_ENV"] == "production":
            version = "0.9.0" if Path("wrong-version").exists() else "1.0.0"
            self.wfile.write(json.dumps(dict(status="ok", app="quality-agent", version=version,
                                             model_configured=True)).encode())

print("started", os.environ["APP_ENV"], os.getpid())
while Path("wait").exists():
    time.sleep(0.05)
if Path("fail").exists():
    sys.exit("failed before listening")
HTTPServer((sys.argv[2], int(sys.argv[4])), Handler).serve_forever()
""")
    try:
        yield service
    finally:
        stopped = control(service, "stop")
        assert stopped.returncode == 0, stopped.stderr


@pytest.fixture
def running_service(http_service):
    started = control(http_service, "start")
    assert started.returncode == 0, started.stderr + started.stdout
    return http_service


@pytest.mark.skipif(sys.platform != "linux", reason="Linux runtime installation")
def test_production_install_uses_only_locked_runtime_dependencies(service, monkeypatch):
    # Use the actual lock and venv. Intercept only package downloads.
    monkeypatch.setenv("REAL_UV", shutil.which("uv"))
    uv = service / "uv"
    uv.write_text("""#!/bin/bash
if [[ $1 == pip && $2 == sync ]]; then
    printf '%s\\n' "$@" > sync-args
    exit 0
fi
exec "$REAL_UV" "$@"
""")
    uv.chmod(0o755)
    monkeypatch.setenv("PATH", f"{service}:{os.environ['PATH']}")
    wheels = service / "target wheels"
    wheels.mkdir()
    assert control(service, "install", "production", "--refresh-lock").returncode == 2
    result = control(service, "install", "production", "--wheels", wheels.relative_to(service.parent))
    assert result.returncode == 0, result.stderr
    assert (service / ".venv/bin/python").is_file()
    packages = (service / ".runtime/requirements.lock.txt").read_text()
    assert "fastapi==" in packages and "pytest==" not in packages
    args = (service / "sync-args").read_text().splitlines()
    assert {"--require-hashes", "--offline", "--no-index"} <= set(args)
    assert args[args.index("--find-links") + 1] == str(wheels)


@pytest.mark.skipif(sys.platform != "linux", reason="Linux production lifecycle")
def test_production_preflight_and_readiness(http_service, monkeypatch):
    service = http_service
    monkeypatch.setenv("AGENT_AUTH_MODE", "required")
    app = dict(name="quality-agent", version="1.0.0", baseline=dict(version="0.1.0", commit="a" * 40))
    (service / "application.json").write_text(json.dumps(app))
    checked = control(service, "check", "production")
    assert checked.returncode == 0, checked.stderr
    started = control(service, "start", "production")
    assert started.returncode == 0, started.stdout + started.stderr
    pid = (service / ".runtime/quality-agent.pid").read_bytes().strip()
    ready = b"Service ready: PID " + pid + b", production,"
    assert ready in started.stdout
    (service / "invalid").touch()
    failed = control(service, "restart", "production")
    assert failed.returncode and b"invalid production config" in failed.stderr
    monkeypatch.setenv("AGENT_API_PREFIX", "/new")
    assert ready in control(service, "status").stdout
    (service / "wrong-version").touch()
    assert b"not ready" in control(service, "status").stderr
    assert control(service, "stop").returncode == 0
    (service / "invalid").unlink()
    record = service / "release.json"
    record.write_text(json.dumps(dict(app, commit="b" * 40, version="2.0.0")))
    failed = control(service, "run", "production")
    assert failed.returncode and b"release.json" in failed.stderr
    record.write_text(json.dumps(dict(app, commit="b" * 40)))
    (service / "fail").touch()
    foreground = control(service, "run", "production")
    assert b"started production" in foreground.stdout and b"failed before listening" in foreground.stderr


def test_run_streams_in_foreground_without_background_state(http_service):
    service = http_service
    gate = service / "wait"
    gate.touch()
    (service / "fail").touch()
    output = service / "console"
    with output.open("wb") as stream, subprocess.Popen(
        service_command(service, "run", "test"), cwd=service.parent, stdout=stream, stderr=subprocess.STDOUT
    ) as foreground:
        try:
            wait_for_output(foreground, output, b"started test ")
            assert control(service, "status").returncode == 3
            assert not list((service / ".runtime").rglob("*.log"))
        finally:
            gate.unlink()
        assert foreground.wait(timeout=20) != 0
    assert b"failed before listening" in output.read_bytes()
    assert control(service, "run", "test", "--show-model-requests").returncode == 2


def test_start_streams_only_new_logs_then_reports_server_pid(http_service):
    service = http_service
    log = service / ".runtime" / ("windows/service.log" if os.name == "nt" else "agent-service-template-backend.log")
    log.parent.mkdir(parents=True)
    log.write_bytes(b"previous launch\n")
    gate = service / "wait"
    gate.touch()
    output = service / "console"
    with output.open("wb") as stream, subprocess.Popen(
        service_command(service, "start"), cwd=service.parent, stdout=stream, stderr=subprocess.STDOUT
    ) as launch:
        try:
            wait_for_output(launch, output, b"started local ")
        finally:
            gate.unlink()
        assert launch.wait(timeout=30) == 0, output.read_bytes()
    console = output.read_bytes()
    assert b"previous launch" not in console and console.count(b"started local ") == 1
    pid = console.split(b"started local ")[1].split()[0]
    ready = b"Service ready: PID " + pid + b", local, http://127.0.0.1:"
    assert ready in console
    for action in ("status", "start"):
        result = control(service, action)
        assert result.returncode == 0 and ready in result.stdout
        assert b"started local " not in result.stdout
    assert b"previous launch" in log.read_bytes()


def test_failed_start_prints_final_log(http_service):
    (http_service / "fail").touch()
    result = control(http_service, "start")
    assert result.returncode != 0
    assert b"failed before listening" in result.stdout + result.stderr


def test_service_checks_health_of_the_recorded_listener(running_service, monkeypatch):
    service = running_service
    assert control(service, "start").returncode == 0
    assert control(service, "run").returncode != 0
    with monkeypatch.context() as changes:
        changes.setenv("AGENT_API_PREFIX", "/different")
        status = control(service, "status")
        assert status.returncode == 0 and b"/custom/health" in status.stdout
        changed = control(service, "start")
        assert changed.returncode and b"restart" in (changed.stdout + changed.stderr).lower()
    (service / "busy").touch()
    for action in ("status", "start"):
        result = control(service, action)
        assert result.returncode and b"not ready" in (result.stdout + result.stderr).lower()


def test_service_restart_preserves_service_until_preflight_succeeds(running_service, monkeypatch):
    service = running_service
    status = control(service, "status").stdout
    for key, value in (("AGENT_AUTH_MODE", "unknown"), ("SERVER_PORT", "70000"),
                       ("AGENT_API_PREFIX", "relative"), ("AGENT_RUN_TOKEN_LIMIT", "0"),
                       ("AGENT_RUN_TOKEN_LIMIT", "private-value"), ("AGENT_RUN_TOKEN_LIMIT", "9223372036854775808")):
        with monkeypatch.context() as changes:
            changes.setenv(key, value)
            failed = control(service, "restart")
            assert failed.returncode and key.encode() in failed.stdout + failed.stderr
            if key == "AGENT_RUN_TOKEN_LIMIT" and value != "0":
                assert value.encode() not in failed.stdout + failed.stderr
            current = control(service, "status")
            assert current.returncode == 0 and current.stdout == status
    with monkeypatch.context() as changes:
        changes.setenv("AGENT_AUTH_MODE", "required")
        failed = control(service, "restart", "local", "--show-model-requests")
        assert failed.returncode and b"AGENT_AUTH_MODE=development" in failed.stdout + failed.stderr
        assert control(service, "status").stdout == status
    lock = service / "uv.lock"
    original = lock.read_bytes()
    lock.write_text("version = [")
    assert control(service, "restart").returncode != 0
    assert control(service, "status").stdout == status
    lock.write_bytes(original)
    monkeypatch.setenv("AGENT_RUN_TOKEN_LIMIT", "10000")
    assert control(service, "restart", "test").returncode == 0
    changed = control(service, "status")
    assert changed.returncode == 0 and b"test" in changed.stdout and changed.stdout != status
    assert control(service, "stop").returncode == 0
    assert control(service, "status").returncode == 3


@pytest.mark.skipif(os.name != "nt", reason="Windows PowerShell entrypoints")
@pytest.mark.parametrize("name", ["Project", "RepeatedStart", "ShutdownBudget"])
def test_windows_project_scripts(service, name):
    script = Path(f"scripts/windows/tests/{name}.Tests.ps1")
    (service / script).parent.mkdir()
    shutil.copyfile(ROOT / script, service / script)
    subprocess.run(["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass",
                    "-File", service / script], cwd=service.parent, check=True, timeout=30)


@pytest.mark.skipif(os.name != "nt", reason="Linux supports production")
@pytest.mark.parametrize("action", ["install", "run", "start", "restart", "check"])
def test_windows_rejects_production(action, service):
    assert control(service, action, "production").returncode == 2
    assert not (service / ".runtime").exists()


def test_clean_only_removes_caches_after_stop(service):
    preserved = [".env.local", ".env.test", ".env.production", ".runtime/service.log",
                 ".venv/file", "dist/agent-1.0.0-compose/release.env"]
    caches = [".pytest_cache", ".ruff_cache", ".mypy_cache"]
    for name in [*preserved, *(f"{cache}/file" for cache in caches)]:
        (service / name).parent.mkdir(parents=True, exist_ok=True)
        (service / name).write_text("keep")
    record = service / ".runtime/other.pid"
    record.write_text(str(os.getpid()))
    assert control(service, "clean").returncode != 0
    assert all((service / cache / "file").exists() for cache in caches)
    record.unlink()
    result = control(service, "clean")
    assert result.returncode == 0, result.stderr
    assert all(not (service / cache).exists() for cache in caches)
    assert all((service / name).read_text() == "keep" for name in preserved)


@pytest.mark.parametrize("action", ["install", "verify"])
def test_scripts_refuse_malformed_lock(service, action):
    (service / "uv.lock").write_text("version = [")
    failed = control(service, action)
    assert failed.returncode != 0
    assert b"uv.lock" in (failed.stdout + failed.stderr).lower()
    assert not (service / "dist").exists()


@pytest.mark.parametrize("action", ["stop", "restart"])
def test_refuse_a_different_live_process(service, action):
    runtime = service / ".runtime"
    runtime.mkdir()
    with subprocess.Popen([sys.executable, "-c", "import time;time.sleep(180)"]) as other:
        try:
            if os.name == "nt":
                (runtime / "windows").mkdir()
                record = runtime / "windows/service.json"
                record.write_text(json.dumps(dict(root=str(service), token="1" * 32, processId=other.pid,
                                                  created="1", executable=sys.executable)))
            else:
                create_venv(service)
                record = runtime / "agent-service-template-backend.pid"
                record.write_text(str(other.pid))
            result = control(service, action)
            assert result.returncode != 0
            assert b"identity mismatch" in (result.stdout + result.stderr).lower()
            status = control(service, "status")
            assert status.returncode and b"identity mismatch" in (status.stdout + status.stderr).lower()
            assert record.exists() and other.poll() is None
        finally:
            other.terminate()


def test_listener_uses_only_the_selected_file_or_process(service):
    env = dict(os.environ, APP_ENV="test", SERVER_PORT="15432")
    env.pop("PYTHON_DOTENV_DISABLED", None)
    (service / ".env.local").write_text("AGENT_AUTH_MODE=development\n")

    def listener():
        return subprocess.run([sys.executable, "-m", "scripts.listener"], cwd=service,
                              env=env, text=True, capture_output=True, check=True).stdout.splitlines()

    assert listener() == ["127.0.0.1", "15432", "http://127.0.0.1:15432/api/health", "10"]
    (service / ".env.test").write_text("AGENT_API_PREFIX=/api/test\nSERVER_PORT=1234\nAGENT_RUN_TOKEN_LIMIT=private-value\n")
    with pytest.raises(subprocess.CalledProcessError) as failure:
        listener()
    assert "AGENT_RUN_TOKEN_LIMIT" in failure.value.stderr
    assert "private-value" not in failure.value.stderr
    env["AGENT_RUN_TOKEN_LIMIT"] = "42"
    assert listener() == ["127.0.0.1", "15432", "http://127.0.0.1:15432/api/test/health", "10"]


@pytest.mark.parametrize("action", ["run", "start", "restart"])
@pytest.mark.parametrize("environment", ["test", "production"])
def test_debug_requires_local(action, environment, service):
    assert control(service, action, environment, "--show-model-requests").returncode == 2
    assert not (service / ".runtime").exists()
