import json
import os
import socket
import subprocess
import sys
from pathlib import Path

import pytest

from app.framework.config import paths, settings
from app.framework.config.environment import load_environment, standard_files


def test_service_root_owns_runtime_files():
    root = Path(__file__).resolve().parents[3]
    assert paths.ROOT == root
    assert paths.APPLICATION_FILE == root / "application.json"
    assert settings.TEMPLATE == json.loads((root / "template.json").read_text("utf-8"))


def test_shipped_environments_have_safe_defaults():
    files = standard_files(paths.ROOT)
    assert [item.path.name for item in files] == [".env.local", ".env.test", ".env.production"]
    local, test, production = (item.values for item in files)
    assert local["AGENT_AUTH_MODE"] == "development"
    assert test["AGENT_AUTH_MODE"] == production["AGENT_AUTH_MODE"] == "required"
    assert local["SERVER_HOST"] == test["SERVER_HOST"] == "127.0.0.1"
    assert local["SERVER_PORT"] == test["SERVER_PORT"] == "15002"
    assert production["SERVER_HOST"] == "0.0.0.0"
    assert production["SERVER_PORT"] == "8000"
    for item in files:
        assert item.values["AGENT_API_PREFIX"] == "/api"
        for key in ("OPENAI_API_KEY", "NACOS_USERNAME", "NACOS_PASSWORD",
                    "MCP_SERVICE_AUTH_VALUE", "POSTGRESQL_DATABASE_URL"):
            assert item.values[key] == ""


@pytest.mark.parametrize(("original", "replacement"), [
    ("APP_ENV=test", "APP_ENV=local"),
    ("AGENT_AUTH_MODE=required", "AGENT_AUTH_MODE=development"),
    ("OPENAI_API_KEY=", "OPENAI_API_KEY=example"),
    ("SERVER_PORT=15002", "SERVER_PORT=15002\nSERVER_PORT=15003"),
    ("SERVER_PORT=15002", "# SERVER_PORT=15002"),
    ("SERVER_PORT=15002", "#\nSERVER_PORT=15002"),
    ("SERVER_PORT=15002", "# 用途遗漏\nSERVER_PORT=15002"),
    ("SERVER_PORT=15002", "# 单位：端口号，非敏感\nSERVER_PORT=15002"),
    ("SERVER_PORT=15002", "# Port，单位：无，非敏感\nSERVER_PORT=15002"),
    ("SERVER_PORT=15002", "# 监听端口，单位：无\nSERVER_PORT=15002"),
])
def test_standard_files_reject_contract_drift(tmp_path, original, replacement):
    for name in ("local", "test", "production"):
        path = paths.ROOT / f".env.{name}"
        text = path.read_text("utf-8")
        if name == "test":
            text = text.replace(original, replacement)
        (tmp_path / path.name).write_text(text, "utf-8")
    with pytest.raises(ValueError, match=r"\.env\.test"):
        standard_files(tmp_path)


def test_process_overrides_private_then_standard_then_defaults(tmp_path):
    (tmp_path / ".env.local").write_text("APP_ENV=local\nSERVER_PORT=8000\nOPENAI_MODEL=demo\n", "utf-8")
    (tmp_path / ".env.local.local").write_text(
        "SERVER_PORT=1234\nOPENAI_API_KEY='a=b#c'\nOPENAI_BASE_URL=http://unused\n", "utf-8"
    )
    env = {"OPENAI_BASE_URL": ""}
    assert load_environment(tmp_path, env) == "local"
    assert env == {"APP_ENV": "local", "SERVER_PORT": "1234", "OPENAI_MODEL": "demo",
                   "OPENAI_API_KEY": "a=b#c", "OPENAI_BASE_URL": ""}


@pytest.mark.parametrize("disabled", [False, True])
def test_environment_selection_is_strict_and_isolated(tmp_path, disabled):
    env = {"PYTHON_DOTENV_DISABLED": "1"} if disabled else {}
    with pytest.raises(ValueError, match="APP_ENV"):
        load_environment(tmp_path, {**env, "APP_ENV": "staging"})
    if disabled:
        assert load_environment(tmp_path, env) == "local"
        assert env == {"PYTHON_DOTENV_DISABLED": "1"}
    else:
        with pytest.raises(ValueError, match=r"\.env\.local"):
            load_environment(tmp_path, env)


@pytest.mark.parametrize("wrong", [".env.production", ".env.production.local"])
def test_conflicting_app_env_is_rejected_before_loading(tmp_path, wrong):
    (tmp_path / ".env.production").write_text("APP_ENV=production\nSERVER_PORT=8000", "utf-8")
    (tmp_path / wrong).write_text("APP_ENV=local", "utf-8")
    env = {"APP_ENV": "production"}
    with pytest.raises(ValueError, match="APP_ENV"):
        load_environment(tmp_path, env)
    assert env == {"APP_ENV": "production"}


@pytest.mark.parametrize("name", ["test", "production"])
def test_formal_environments_forbid_development_identity(name):
    result = subprocess.run(
        [sys.executable, "-S", "-c", "from app.framework.config.settings import auth_mode; auth_mode()"],
        env=dict(os.environ, APP_ENV=name, AGENT_AUTH_MODE="development"),
        capture_output=True,
        text=True,
    )
    assert result.returncode != 0
    assert "AGENT_AUTH_MODE" in result.stderr and name in result.stderr


def test_listener_preflight_rejects_an_occupied_address_until_released():
    with socket.create_server(("127.0.0.1", 0)) as occupied:
        host, port = occupied.getsockname()
        command = [sys.executable, "-m", "scripts.listener", "--check-bind", host, str(port)]
        result = subprocess.run(command, capture_output=True, text=True)
        assert result.returncode != 0
        assert f"Cannot bind {host}:{port}" in result.stderr
    subprocess.run(command, check=True)


def test_listener_defaults_and_bounds(monkeypatch):
    assert settings.server_listener() == ("127.0.0.1", 15002)
    monkeypatch.setenv("SERVER_HOST", "localhost")
    monkeypatch.setenv("SERVER_PORT", "65535")
    assert settings.server_listener() == ("localhost", 65535)
    for value in ("0", "-1", "65536", "tcp"):
        monkeypatch.setenv("SERVER_PORT", value)
        with pytest.raises(ValueError, match="SERVER_PORT"):
            settings.server_listener()


def test_api_prefix_requires_nonempty_absolute_path_segments(monkeypatch):
    assert settings.api_prefix() == "/api"
    monkeypatch.setenv("AGENT_API_PREFIX", " /api/agent-1_2 ")
    assert settings.api_prefix() == "/api/agent-1_2"
    for invalid in ("", "/", "api", "/api/", "/api//v1", "/api v1", "/api?x", "/api/../v1"):
        monkeypatch.setenv("AGENT_API_PREFIX", invalid)
        with pytest.raises(ValueError, match="AGENT_API_PREFIX"):
            settings.api_prefix()
