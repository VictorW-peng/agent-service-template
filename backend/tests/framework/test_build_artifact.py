"""Exercise the installed command-line interfaces outside a template checkout."""
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tarfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture
def service(tmp_path):
    for name in ("template.json", "pyproject.toml", "uv.lock", "uv.toml", ".python-version",
                 ".env.example", ".gitignore", "AGENTS.md"):
        shutil.copyfile(ROOT / name, tmp_path / name)
    for entry in ROOT.glob("*.sh"):
        shutil.copy(entry, tmp_path)
    for directory in ("app", "scripts", "windows"):
        shutil.copytree(ROOT / directory, tmp_path / directory,
                        ignore=shutil.ignore_patterns("tests", "__pycache__"))
    return tmp_path


def command(service, script, *args):
    return subprocess.run([sys.executable, "-I", service / "scripts" / script, *args],
                          cwd=service.parent, capture_output=True, text=True)


def test_project_name_is_local_to_the_service_and_safe_for_pid_files(service):
    def name():
        return command(service, "template.py", "project-name")

    assert name().stdout.strip() == "agent-service-template-backend"
    manifest = service / "application.json"
    manifest.write_text('{"name":"chat-agent","version":"1.0.0"}')
    assert name().stdout.strip() == "chat-agent"
    manifest.write_text('{"name":"../other","version":"1.0.0"}')
    assert name().returncode != 0


ENTRIES = ("install", "verify", "build", "start", "stop", "restart", "clean")


def create_venv(service):
    path = service / (".venv-windows" if os.name == "nt" else ".venv")
    subprocess.run([sys.executable, "-m", "venv", "--without-pip", path], check=True)


def control(service, action, *args):
    if os.name == "nt":
        entry = ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass",
                 "-File", service / "windows" / f"{action}.ps1"]
    else:
        entry = ["bash", service / f"{action}.sh"]
    return subprocess.run([*entry, *args], cwd=service.parent, capture_output=True, timeout=120)


@pytest.mark.skipif(os.name != "nt", reason="Windows PowerShell entrypoints")
@pytest.mark.parametrize("name", ["Project", "RepeatedStart"])
def test_windows_project_scripts(service, name):
    script = Path(f"windows/tests/{name}.Tests.ps1")
    (service / script).parent.mkdir()
    shutil.copyfile(ROOT / script, service / script)
    subprocess.run(["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass",
                    "-File", service / script], cwd=service.parent, check=True, timeout=30)


@pytest.mark.parametrize("action", ["start", "restart"])
def test_production_never_starts_or_restarts(action, service):
    assert control(service, action, "production").returncode == 2


def test_clean_only_removes_outputs_after_stop(service):
    preserved = [".env.local", ".env.test", ".env.production",
                 ".runtime/service.log", ".venv/file", ".venv-windows/file"]
    for name in [*preserved, "dist/build", ".pytest_cache/file"]:
        (service / name).parent.mkdir(exist_ok=True)
        (service / name).write_text("keep")
    record = service / ".runtime/other.pid"
    record.write_text(str(os.getpid()))
    assert control(service, "clean").returncode != 0
    assert (service / "dist/build").exists()
    record.unlink()
    result = control(service, "clean")
    assert result.returncode == 0, result.stderr
    assert not (service / "dist").exists() and not (service / ".pytest_cache").exists()
    assert all((service / name).read_text() == "keep" for name in preserved)


@pytest.mark.parametrize("action", ["install", "verify", "build"])
def test_scripts_refuse_malformed_lock(service, action):
    if action == "build":
        create_venv(service)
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

    assert listener() == ["127.0.0.1", "15432", "http://127.0.0.1:15432/api/health"]
    (service / ".env.test").write_text("AGENT_API_PREFIX=/api/test\nSERVER_PORT=1234\n")
    assert listener() == ["127.0.0.1", "15432", "http://127.0.0.1:15432/api/test/health"]


def test_build_deployable_archive(service):
    create_venv(service)
    for name in ("app/tests/hidden.py", "app/.venv-custom/a.py", "app/.agent-workspace/file.md",
                 "app/.runtime/run.py", "app/__pycache__/file.py", "scripts/tests/example.py",
                 "scripts/dev.py", "windows/tests/check.ps1", "dist/private.py",
                 ".env.local", ".env.test", ".env.production", ".env.local.local",
                 "app/.env.private", ".env.private", ".venv/lib.py", "local.sh"):
        (service / name).parent.mkdir(parents=True, exist_ok=True)
        (service / name).write_bytes(b"EXCLUDED")
    (service / "application.json").write_text('{"name":"chat-agent","version":"1.0.0"}')
    (service / "verify.sh").write_bytes(b"#!/bin/bash\r\nexit 0\r\n")
    result = command(service, "build_artifact.py", "test")
    assert result.returncode == 0, result.stderr
    archive = service / "dist/chat-agent-1.0.0-test.tar.gz"
    digest = (archive.parent / (archive.name + ".sha256")).read_text().split()
    assert digest == [hashlib.sha256(archive.read_bytes()).hexdigest(), archive.name]
    with tarfile.open(archive) as bundle:
        files = {}
        for member in bundle:
            assert member.isfile() and member.name.startswith("chat-agent-1.0.0/")
            content = bundle.extractfile(member).read()
            assert content != b"EXCLUDED"
            if member.name.endswith(".sh"):
                assert b"\r" not in content and member.mode & 0o111
            files[member.name.split("/", 1)[1]] = content
    assert files["BUILD_ENV"] == b"test\n"
    assert {"app/serve.py", "application.json", "template.json", "uv.lock", ".python-version",
            ".env.example", "scripts/template.py",
            "scripts/build_artifact.py", "windows/process-job.cs", "scripts/listener.py"} <= files.keys()
    for action in ENTRIES:
        assert f"{action}.sh" in files and f"windows/{action}.ps1" in files
    manifest = files.pop("MANIFEST.sha256").decode().splitlines()
    assert sorted(manifest) == sorted(f"{hashlib.sha256(data).hexdigest()}  {name}"
                                      for name, data in files.items())


@pytest.mark.parametrize("action", ["start", "restart"])
def test_debug_requires_local(action, service):
    assert control(service, action, "test", "--show-model-requests").returncode == 2


def test_example_is_checked_before_publication(service):
    example = service / ".env.example"
    text = example.read_text("utf-8").replace("OPENAI_API_KEY=", "OPENAI_API_KEY=unsafe")
    example.write_text(text, "utf-8")
    result = command(service, "build_artifact.py", "local")
    assert result.returncode != 0 and ".env.example" in result.stderr
    assert not (service / "dist").exists()


def test_build_rejects_invalid_lockfile(service):
    (service / "uv.lock").write_text("")
    result = command(service, "build_artifact.py", "local")
    assert result.returncode != 0 and "uv.lock" in result.stderr
    assert not (service / "dist").exists()
