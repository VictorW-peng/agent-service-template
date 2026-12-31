import json
import os
import socket
import subprocess
import sys
from dataclasses import replace
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from threading import Thread

import pytest
from fastapi.testclient import TestClient

from app import bootstrap, serve
from app.framework.config import settings
from app.framework.db.errors import DatabaseStartupError
from support.access import TestAccess


@pytest.fixture
def production(monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "APP_ENV", "production")
    monkeypatch.setattr(settings, "PROJECT", {"name": "fixture", "version": "1.2.3"})
    business = replace(bootstrap.application, access=TestAccess().policy)
    monkeypatch.setattr(bootstrap, "application", business)
    monkeypatch.setenv("AGENT_WORKSPACE_DIR", str(tmp_path))
    monkeypatch.setenv("OPENAI_API_KEY", "test-secret")
    monkeypatch.setenv("OPENAI_BASE_URL", "http://model.invalid")
    monkeypatch.setenv("OPENAI_MODEL", "fixture")
    monkeypatch.setenv("AGENT_AUTH_MODE", "required")
    monkeypatch.setenv("DATABASE_TYPE", "postgresql")
    monkeypatch.setenv("DATABASE_HOST", "db.invalid")
    monkeypatch.setenv("DATABASE_PORT", "5433")
    monkeypatch.setenv("DATABASE_NAME", "fixture")
    monkeypatch.setenv("DATABASE_SSL_MODE", "require")
    monkeypatch.setenv("DATABASE_USERNAME", "user")
    monkeypatch.setenv("DATABASE_PASSWORD", "test-secret")
    return business


def command(monkeypatch, *args):
    monkeypatch.setattr(sys, "argv", ["app.serve", *args])
    serve.main()


def test_preflight_does_not_listen_or_connect(production, monkeypatch, tmp_path):
    def unexpected(*args):
        pytest.fail("preflight attempted network I/O")

    monkeypatch.setenv("AGENT_RUN_TOKEN_LIMIT", "10000")
    monkeypatch.setattr(socket.socket, "bind", unexpected)
    monkeypatch.setattr(socket.socket, "connect", unexpected)
    command(monkeypatch, "--check", "--expected-name", "fixture", "--expected-version", "1.2.3")
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize(("key", "value", "reason"), [
    ("APP_ENV", "test", "APP_ENV"),
    ("AGENT_AUTH_MODE", "development", "AGENT_AUTH_MODE"),
    ("OPENAI_API_KEY", "", "OPENAI_API_KEY"),
    ("OPENAI_BASE_URL", " ", "OPENAI_BASE_URL"),
    ("OPENAI_BASE_URL", "test-secret", "OPENAI_BASE_URL"),
    ("OPENAI_MODEL", "", "OPENAI_MODEL"),
    ("DATABASE_PASSWORD", "", "DATABASE_PASSWORD"),
    ("DATABASE_TYPE", "sqlite", "DATABASE_TYPE"),
    ("DATABASE_PORT", "0", "DATABASE_PORT"),
    ("DATABASE_PORT", "99999", "DATABASE_PORT"),
    ("DATABASE_SSL_MODE", "test-secret", "DATABASE_SSL_MODE"),
    ("AGENT_WORKSPACE_DIR", __file__, "AGENT_WORKSPACE_DIR"),
    ("AGENT_WORKSPACE_DIR", "", "AGENT_WORKSPACE_DIR"),
    ("AGENT_API_PREFIX", "test-secret", "AGENT_API_PREFIX"),
    ("MODEL_GENERATION_PARAMS", '{"test-secret": 1}', "MODEL_GENERATION_PARAMS"),
])
def test_reject_configuration(production, monkeypatch, capsys, key, value, reason):
    if key == "APP_ENV":
        monkeypatch.setattr(settings, key, value)
    else:
        monkeypatch.setenv(key, value)
    with pytest.raises(SystemExit) as exit:
        command(monkeypatch, "--check")
    assert exit.value.code != 0
    out, err = capsys.readouterr()
    assert reason in err
    assert "test-secret" not in out + err


@pytest.mark.parametrize("value", ["0", "private-value", "9223372036854775808"])
def test_preflight_and_startup_reject_the_same_run_limit(production, monkeypatch, capsys, value):
    monkeypatch.setenv("AGENT_RUN_TOKEN_LIMIT", value)
    with pytest.raises(SystemExit):
        command(monkeypatch, "--check")
    err = capsys.readouterr().err
    assert "AGENT_RUN_TOKEN_LIMIT" in err and value not in err
    with pytest.raises(ValueError, match="AGENT_RUN_TOKEN_LIMIT") as failure:
        with TestClient(bootstrap.create_app(business=production)):
            pytest.fail("unexpected startup")
    assert value not in str(failure.value)


def test_formal_access_policy_required(production, monkeypatch, capsys):
    monkeypatch.setattr(bootstrap, "application", replace(production, access=None))
    with pytest.raises(SystemExit):
        command(monkeypatch, "--check")
    assert "application.access" in capsys.readouterr().err


@pytest.mark.parametrize("field", ["name", "version"])
def test_reject_wrong_manifest_identity(production, monkeypatch, capsys, field):
    with pytest.raises(SystemExit):
        command(monkeypatch, "--check", "--expected-" + field, "test-secret")
    err = capsys.readouterr().err
    assert "mismatch" in err and field in err
    assert "test-secret" not in err


def test_invalid_listener_rejected_without_echoing_input(production, monkeypatch, capsys):
    monkeypatch.setenv("SERVER_PORT", "test-secret")
    with pytest.raises(SystemExit):
        command(monkeypatch, "--check")
    err = capsys.readouterr().err
    assert "SERVER_PORT" in err and "test-secret" not in err


def test_production_startup_never_falls_back_to_sqlite(production, monkeypatch, tmp_path):
    monkeypatch.delenv("DATABASE_PASSWORD")
    with pytest.raises(DatabaseStartupError, match="DATABASE_PASSWORD"):
        with TestClient(bootstrap.create_app(business=production)):
            pytest.fail("unexpected startup")
    assert not (tmp_path / ".storage").exists()


@pytest.fixture
def listener(monkeypatch, production):
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            self.server.paths.append(self.path)
            self.send_response(self.server.status)
            self.end_headers()
            self.wfile.write(json.dumps(self.server.body).encode())

    with HTTPServer(("127.0.0.1", 0), Handler) as server:
        server.paths = []
        server.status = 200
        server.body = {"app": "fixture", "version": "1.2.3", "status": "ok", "model_configured": True}
        monkeypatch.setenv("SERVER_HOST", "0.0.0.0")
        monkeypatch.setenv("SERVER_PORT", str(server.server_port))
        monkeypatch.setenv("AGENT_API_PREFIX", "/custom/prefix")
        thread = Thread(target=server.serve_forever, args=(0.01,))
        thread.start()
        try:
            yield server
        finally:
            server.shutdown()
            thread.join()


def test_health_targets_actual_listener(listener, monkeypatch):
    command(monkeypatch, "--check-health", "--expected-name", "fixture", "--expected-version", "1.2.3")
    monkeypatch.setenv("SERVER_HOST", "192.0.2.1")
    monkeypatch.setenv("SERVER_PORT", "1")
    command(monkeypatch, "--check-health", "--host", "127.0.0.1", "--port", str(listener.server_port))
    assert listener.paths == ["/custom/prefix/health"] * 2


@pytest.mark.parametrize("environment", ["local", "test"])
def test_optional_model_never_weakens_health_contract(listener, monkeypatch, environment):
    monkeypatch.setattr(settings, "APP_ENV", environment)
    listener.body["model_configured"] = False
    command(monkeypatch, "--check-health")
    listener.body.pop("model_configured")
    with pytest.raises(SystemExit):
        command(monkeypatch, "--check-health")


def test_direct_production_start_rejects_placeholder_model(production, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "REPLACE_WITH_MODEL_KEY")
    with pytest.raises(bootstrap.CheckError, match="OPENAI_API_KEY"):
        with TestClient(bootstrap.create_app(business=production)):
            pytest.fail("unexpected startup")


def test_lightweight_probe_checks_the_installed_manifest_without_sdk(listener):
    listener.body.update(app=bootstrap.PROJECT["name"], version=bootstrap.PROJECT["version"])
    probe = [sys.executable, "-B", "-S", "-m", "app.framework.config.health"]
    subprocess.run([*probe, "--expected-name", listener.body["app"]], check=True)
    reject = subprocess.run([*probe, "--expected-version", "wrong"], capture_output=True)
    assert reject.returncode and b"version mismatch" in reject.stderr
    assert listener.paths == ["/custom/prefix/health"]


@pytest.mark.parametrize(("field", "value"), [
    ("status", "test-secret"), ("app", "other"), ("version", "1.2.2"),
    ("model_configured", False), ("model_configured", 1), ("HTTP", 503),
])
def test_health_rejects_unready_or_incorrect_instance(listener, monkeypatch, capsys, field, value):
    if field == "HTTP":
        listener.status = value
    else:
        listener.body[field] = value
    with pytest.raises(SystemExit):
        command(monkeypatch, "--check-health")
    err = capsys.readouterr().err
    assert field in err
    assert "test-secret" not in err


@pytest.mark.parametrize("environment", ["local", "test", "production"])
def test_health_identifies_only_development_instances(monkeypatch, environment):
    monkeypatch.setattr(settings, "APP_ENV", environment)
    monkeypatch.setenv("PROJECT_ID", "quality-hub")
    monkeypatch.setenv("AGENT_AUTH_MODE", "required")
    app = bootstrap.create_app(business=replace(bootstrap.application, access=TestAccess().policy))
    app.state.missing = []
    response = TestClient(app).get("/api/health")
    assert response.status_code == 200
    assert "project_id" not in response.json()
    headers = {k: v for k, v in response.headers.items() if k.startswith("x-app-")}
    assert headers == ({} if environment == "production" else {
        "x-app-project": "quality-hub", "x-app-service": "agent", "x-app-env": environment,
    })


def test_direct_production_startup_requires_explicit_workspace(production, monkeypatch):
    monkeypatch.delenv("AGENT_WORKSPACE_DIR")
    with pytest.raises(bootstrap.CheckError, match="AGENT_WORKSPACE_DIR"):
        bootstrap.check_production("fixture", "1.2.3")
    with pytest.raises(bootstrap.CheckError, match="AGENT_WORKSPACE_DIR"):
        bootstrap._runtime_settings(bootstrap.create_app(business=production), production, False, None)


@pytest.mark.parametrize(("key", "value"), [
    ("AGENT_BRIDGE_COOKIE_NAME", "bad-secret"),
    ("AGENT_API_PREFIX", "/custom"),
])
def test_production_bridge_import_errors_are_redacted(key, value):
    env = {k: v for k, v in os.environ.items() if k.upper() in {"PATH", "SYSTEMROOT", "TEMP", "TMP"}}
    env.update(APP_ENV="production", AGENT_AUTH_MODE="required", AGENT_ID="agent", AGENT_BRIDGE_ENABLED="true",
               AGENT_BRIDGE_BASE_URL="https://fixture.invalid", AGENT_BRIDGE_COOKIE_NAME="app_session_agent_production",
               AGENT_BRIDGE_TOKEN="sensitive-fixture-only")
    env[key] = value
    result = subprocess.run([sys.executable, "-B", "-m", "app.serve", "--check"], env=env, capture_output=True)
    assert result.returncode == 2 and result.stderr.rstrip().endswith(f"invalid {key}".encode())
    assert value.encode() not in result.stdout + result.stderr
    assert b"sensitive-fixture-only" not in result.stdout + result.stderr and b"Traceback" not in result.stderr


@pytest.mark.parametrize(("message", "expected"), [
    ("Invalid AGENT_BRIDGE_TOKEN: bad-secret", "invalid AGENT_BRIDGE_TOKEN"),
    ("Invalid UNKNOWN_FIELD: bad-secret", "invalid app.business.application or runtime settings"),
])
def test_production_check_sanitises_validator_messages(production, monkeypatch, message, expected):
    def fail(**kwargs):
        raise ValueError(message)

    monkeypatch.setattr(bootstrap, "create_app", fail)
    with pytest.raises(bootstrap.CheckError) as error:
        bootstrap.check_production(None, None)
    assert str(error.value) == expected


def test_health_ignores_broken_startup_configuration(listener, monkeypatch, capsys):
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.setenv("RUN_TIMEOUT_SECONDS", "bad-secret")
    monkeypatch.setenv("APP_ENV_FILE", "missing")
    monkeypatch.setenv("AGENT_BRIDGE_ENABLED", "true")
    listener.body.update(app=bootstrap.PROJECT["name"], version=bootstrap.PROJECT["version"])
    monkeypatch.setattr(settings, "PROJECT", bootstrap.PROJECT)
    url = f"http://127.0.0.1:{listener.server_port}/custom/prefix/health"
    for healthy in (True, False):
        listener.body["model_configured"] = healthy
        if healthy:
            command(monkeypatch, "--check-health")
        else:
            with pytest.raises(SystemExit):
                command(monkeypatch, "--check-health")
            assert "model_configured" in capsys.readouterr().err
        result = subprocess.run([sys.executable, "-B", "-S", "-m", "scripts.listener", "--check-health", url],
                                capture_output=True)
        assert result.returncode == (0 if healthy else 1)
        assert b"bad-secret" not in result.stderr and b"Traceback" not in result.stderr
    assert listener.paths == ["/custom/prefix/health"] * 4


@pytest.mark.parametrize("business_first", [True, False])
def test_default_business_follows_bound_bridge_in_both_import_orders(tmp_path, business_first):
    private = tmp_path / "bridge.env"
    private.write_text("AGENT_BRIDGE_ENABLED=true\nAGENT_AUTH_MODE=required\nAGENT_ID=tools\n"
                       "AGENT_BRIDGE_COOKIE_NAME=app_session_tools_local\nAGENT_BRIDGE_TOKEN=first-token\n"
                       "AGENT_BRIDGE_BASE_URL=https://fixture.invalid\nDATABASE_TYPE=postgresql\n")
    script = """
import os
from app import bootstrap
from unittest.mock import patch

if BUSINESS_FIRST:
    from app.business import agent
    assert agent.application.access is None
first = bootstrap.check_application()
assert first.access is not None
os.environ["AGENT_BRIDGE_TOKEN"] = "second-token"
assert bootstrap.create_app().state.business.access is not first.access
for key, invalid in (("AGENT_BRIDGE_COOKIE_NAME", "bad-secret"), ("AGENT_BRIDGE_TOKEN", "bad secret"),
                     ("AGENT_BRIDGE_BASE_URL", "http://bad-secret.invalid")):
    with patch.dict(os.environ, {key: invalid}):
        for entry in (bootstrap.create_app, bootstrap.check_application):
            try:
                entry()
            except ValueError as exc:
                assert key in str(exc) and invalid not in str(exc)
            else:
                raise AssertionError(key)
os.environ.update(AGENT_BRIDGE_ENABLED="false", AGENT_AUTH_MODE="development")
assert bootstrap.create_app().state.business.access is None
"""
    env = {k: v for k, v in os.environ.items() if k.upper() in {"PATH", "SYSTEMROOT", "TEMP", "TMP"}}
    subprocess.run([sys.executable, "-B", "-c", script.replace("BUSINESS_FIRST", str(business_first))],
                   env=dict(env, APP_ENV_FILE=str(private)), check=True, timeout=90)


@pytest.mark.parametrize("explicit", [True, False])
def test_health_reads_only_listener_values_without_binding(listener, monkeypatch, tmp_path, explicit):
    private = tmp_path / ("compose.env" if explicit else ".env.test")
    private.write_text(f"SERVER_HOST=127.0.0.1\nSERVER_PORT={listener.server_port}\n"
                       "AGENT_API_PREFIX=/api/agent\nRUN_TIMEOUT_SECONDS=bad-secret\n")
    for key in ("SERVER_HOST", "SERVER_PORT", "AGENT_API_PREFIX", "RUN_TIMEOUT_SECONDS"):
        monkeypatch.delenv(key, raising=False)
    if explicit:
        monkeypatch.setenv("APP_ENV_FILE", str(private))
    else:
        monkeypatch.setattr(settings, "APP_ENV", "test")
        monkeypatch.setattr(settings, "ROOT", tmp_path)
        monkeypatch.delenv("PYTHON_DOTENV_DISABLED", raising=False)
    before = os.environ.copy()
    command(monkeypatch, "--check-health")
    assert os.environ == before
    monkeypatch.setenv("AGENT_API_PREFIX", "/from/process")
    command(monkeypatch, "--check-health")
    assert listener.paths == ["/api/agent/health", "/from/process/health"]


def test_default_assembly_preserves_project_export(monkeypatch):
    from types import ModuleType
    from app import business
    from app.business import agent

    monkeypatch.delitem(vars(bootstrap), "application", raising=False)
    for key, value in dict(AGENT_BRIDGE_ENABLED="true", AGENT_AUTH_MODE="required", DATABASE_TYPE="postgresql",
                           AGENT_ID="tools", AGENT_BRIDGE_TOKEN="bridge-only",
                           AGENT_BRIDGE_COOKIE_NAME="app_session_tools_local",
                           AGENT_BRIDGE_BASE_URL="https://fixture.invalid").items():
        monkeypatch.setenv(key, value)
    # Simulate a project editing just the public assignment in its copy of agent.py.
    project = ModuleType(agent.__name__)
    source = Path(agent.__file__).read_text("utf-8")
    lines = ["application = build_application(include_tooling=False)" if line.startswith("application = ") else line
             for line in source.splitlines()]
    exec(compile("\n".join(lines), agent.__file__, "exec"), vars(project))
    monkeypatch.setattr(business, "agent", project)
    monkeypatch.setattr(business, "application", project.application)
    assert project.application.access and not project.application.local_tools
    assert bootstrap.create_app().state.business is project.application
    assert bootstrap.check_application() is project.application
