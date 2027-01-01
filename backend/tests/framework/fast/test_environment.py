import json
import os
import socket
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

from app.framework.config import paths, settings
from app.framework.config.environment import CONFIG_KEYS, load_environment, read_example


def test_service_root_owns_runtime_files():
    root = Path(__file__).resolve().parents[3]
    assert paths.ROOT == root
    assert paths.APPLICATION_FILE == root / "application.json"
    assert settings.TEMPLATE == json.loads((root / "template.json").read_text("utf-8"))


def test_example_is_safe_to_copy_for_local_development():
    example = read_example(paths.ROOT)
    assert example["MODEL_THINKING_PARAM"] == ""
    assert "APP_ENV" not in example
    assert example["AGENT_AUTH_MODE"] == "development"
    assert example["SERVER_HOST"] == "127.0.0.1"
    assert example["SERVER_PORT"] == "15002"
    assert example["AGENT_API_PREFIX"] == "/api"
    assert example["AGENT_RUN_TOKEN_LIMIT"] == ""
    assert "AGENT_RUN_TOKEN_LIMIT" not in os.environ
    assert example["AGENT_KNOWLEDGE_CONFIG"] == ""
    assert "AGENT_KNOWLEDGE_CONFIG" not in os.environ
    for key in ("OPENAI_API_KEY", "NACOS_USERNAME", "NACOS_PASSWORD",
                "MCP_SERVICE_AUTH_VALUE", "DATABASE_PASSWORD"):
        assert example[key] == ""


@pytest.mark.parametrize("replacement", [
    "SERVER_PORT=15888", "SERVER_PORT=15002\nSERVER_PORT=15003",
    "SERVER_PORT=15002\nOPENAI_API_KEY=unsafe", "SERVER_PORT=15002\nAPP_ENV=test",
])
def test_example_rejects_contract_drift(tmp_path, replacement):
    (tmp_path / "startup.json").write_bytes((paths.ROOT / "startup.json").read_bytes())
    text = (paths.ROOT / ".env.example").read_text("utf-8")
    (tmp_path / ".env.example").write_text(text.replace("SERVER_PORT=15002", replacement), "utf-8")
    with pytest.raises(ValueError):
        read_example(tmp_path)


def test_external_file_is_exclusive_and_required(tmp_path):
    path = tmp_path / "provided"
    env = {"APP_ENV": "production", "APP_ENV_FILE": str(path), "AGENT_PRINCIPAL_ID": ""}
    with pytest.raises(ValueError, match="APP_ENV_FILE"):
        load_environment(tmp_path, env)
    path.write_bytes(b'AGENT_PRINCIPAL_ID=ignored\r\nDATABASE_PASSWORD = "  x#=y$%\\z  "\r\n')
    (tmp_path / ".env.production").write_text("invalid")
    load_environment(tmp_path, env)
    assert env["DATABASE_PASSWORD"] == "  x#=y$%\\z  "
    assert env["AGENT_PRINCIPAL_ID"] == ""
    process = {"APP_ENV": "production"}
    load_environment(tmp_path, process)
    assert "DATABASE_PASSWORD" not in process


@pytest.mark.parametrize("raw", [b"\xef\xbb\xbfOPENAI_MODEL=x", b"A=x\rB=y", b"APP_ENV_FILE=x", b"OPENAI_MODEL='x"])
def test_bad_file_encoding_or_control(tmp_path, raw):
    (tmp_path / ".env.local").write_bytes(raw)
    with pytest.raises(ValueError):
        load_environment(tmp_path, {})


@pytest.mark.parametrize("name", ["local", "test"])
def test_only_selected_file_is_loaded_and_process_wins(tmp_path, name):
    for other in (".env", ".env.example", ".env.local", ".env.test", ".env.production",
                  f".env.{name}.local"):
        (tmp_path / other).write_text("must not be read", "utf-8")
    (tmp_path / f".env.{name}").write_text(
        "SERVER_PORT=1234\nOPENAI_API_KEY='a=b#c'\nOPENAI_BASE_URL=http://unused\n", "utf-8"
    )
    env = {"APP_ENV": name, "OPENAI_BASE_URL": ""}
    assert load_environment(tmp_path, env) == name
    assert env.items() >= {"APP_ENV": name, "SERVER_PORT": "1234",
                   "OPENAI_API_KEY": "a=b#c", "OPENAI_BASE_URL": ""}.items()


@pytest.mark.parametrize("filename", [".env.local", "provided"])
@pytest.mark.parametrize("secret", ["WEKNORA_API_KEY", "BROWSER_TEST_KNOWLEDGE_KEY", "SITE_SEARCH_KEY"])
def test_private_credentials_follow_active_knowledge_binding(tmp_path, monkeypatch, filename, secret):
    from app.framework.knowledge.config import load_config
    from support.knowledge import configuration

    (tmp_path / "kb.json").write_text(json.dumps(configuration(key_env=secret)), "utf-8")
    (tmp_path / filename).write_text(
        f"AGENT_KNOWLEDGE_CONFIG=kb.json\n{secret}=kb-value\nMCP_CUSTOM_TOKEN=Bearer custom\n"
        "UNRELATED_TOKEN=hidden\nMCP_OTHER_TOKEN=ignored\nKNOWLEDGE_OTHER=ignored\n", "utf-8")
    env = {"MCP_OTHER_TOKEN": "", "KNOWLEDGE_OTHER": "process"}
    if filename == "provided":
        env["APP_ENV_FILE"] = filename
    load_environment(tmp_path, env)
    assert env[secret] == "kb-value" and env["MCP_CUSTOM_TOKEN"] == "Bearer custom"
    assert env["MCP_OTHER_TOKEN"] == "" and env["KNOWLEDGE_OTHER"] == "process"
    assert "UNRELATED_TOKEN" not in env
    monkeypatch.setattr(paths, "ROOT", tmp_path)
    monkeypatch.setattr(os, "environ", env)
    assert load_config().key_env == secret


@pytest.mark.parametrize("key", ["AGENT_CONTAINER", "PYTHON_DOTENV_DISABLED", "OPENAI_API_KEY"])
def test_private_knowledge_binding_cannot_export_control_or_declared_keys(tmp_path, key):
    from support.knowledge import configuration

    (tmp_path / "kb.json").write_text(json.dumps(configuration(key_env=key)), "utf-8")
    (tmp_path / ".env.local").write_text(f"AGENT_KNOWLEDGE_CONFIG=kb.json\n{key}=1\n", "utf-8")
    env = {}
    with pytest.raises(ValueError, match="invalid key_env"):
        load_environment(tmp_path, env)
    assert not env


@pytest.mark.parametrize("bad", ["secret\tvalue", "secret\x7f", "非 ASCII", ""])
def test_invalid_private_mcp_header_is_rejected_atomically(tmp_path, bad):
    (tmp_path / ".env.local").write_text(f"MCP_CUSTOM_TOKEN={bad}\n", "utf-8")
    env = {}
    with pytest.raises(ValueError, match="MCP_CUSTOM_TOKEN"):
        load_environment(tmp_path, env)
    assert not env


def test_local_is_the_default_and_can_run_without_a_file(tmp_path):
    (tmp_path / ".env.example").write_text("AGENT_AUTH_MODE=development", "utf-8")
    env = {"OPENAI_MODEL": "injected"}
    assert load_environment(tmp_path, env) == "local"
    assert env["OPENAI_MODEL"] == "injected"
    env = {}
    (tmp_path / ".env.local").write_text("SERVER_PORT=15003", "utf-8")
    assert load_environment(tmp_path, env) == "local"
    assert env["SERVER_PORT"] == "15003"


@pytest.mark.parametrize("disabled", [False, True])
def test_environment_selection_is_strict_and_isolated(tmp_path, disabled):
    env = {"PYTHON_DOTENV_DISABLED": "1"} if disabled else {}
    with pytest.raises(ValueError, match="APP_ENV"):
        load_environment(tmp_path, {**env, "APP_ENV": "staging"})
    (tmp_path / ".env.local").write_text("invalid config", "utf-8")
    if disabled:
        assert load_environment(tmp_path, env) == "local"
        assert env["PYTHON_DOTENV_DISABLED"] == "1"
    else:
        with pytest.raises(ValueError, match=r"\.env\.local"):
            load_environment(tmp_path, env)


def test_conflicting_app_env_is_rejected_before_loading(tmp_path):
    (tmp_path / ".env.production").write_text("SERVER_PORT=8000\nAPP_ENV=local", "utf-8")
    env = {"APP_ENV": "production", "APP_ENV_FILE": str(tmp_path / ".env.production")}
    with pytest.raises(ValueError, match="APP_ENV"):
        load_environment(tmp_path, env)
    assert "SERVER_PORT" not in env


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


def test_listener_preflight_rejects_an_occupied_address_until_released(monkeypatch):
    monkeypatch.setenv("AGENT_RUN_TOKEN_LIMIT", "invalid")
    with socket.create_server(("127.0.0.1", 0)) as occupied:
        host, port = occupied.getsockname()
        command = [sys.executable, "-m", "scripts.listener", "--check-bind", host, str(port)]
        result = subprocess.run(command, capture_output=True, text=True)
        assert result.returncode != 0
        assert f"Cannot bind {host}:{port}" in result.stderr
    subprocess.run(command, check=True)


def test_listener_rejects_invalid_knowledge_before_restart():
    result = subprocess.run(
        [sys.executable, "-B", "-m", "scripts.listener"],
        env=dict(os.environ, AGENT_KNOWLEDGE_CONFIG="../private-marker.json"),
        capture_output=True, text=True,
    )
    assert result.returncode != 0
    assert "AGENT_KNOWLEDGE_CONFIG" in result.stderr and "private-marker" not in result.stderr


def test_run_token_limit_is_optional_positive_decimal_int64():
    assert settings.run_token_limit(None) is None
    assert settings.run_token_limit("   ") is None
    assert settings.run_token_limit(" 0001 ") == 1
    assert settings.run_token_limit("9223372036854775807") == 2**63 - 1
    for value in ("0", "-3", "1.5", "1e2", "1_000", "１２", "9223372036854775808", "1" * 5000):
        with pytest.raises(ValueError, match="AGENT_RUN_TOKEN_LIMIT") as error:
            settings.run_token_limit(value)
        assert value not in str(error.value)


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


def test_projectized_sample_can_omit_inactive_inputs(tmp_path):
    (tmp_path / "startup.json").write_bytes((paths.ROOT / "startup.json").read_bytes())
    example = (paths.ROOT / ".env.example").read_text("utf-8")
    target = tmp_path / ".env.example"
    target.write_text(example.replace("# AGENT_BRIDGE_TOKEN=", ""), "utf-8")
    assert "AGENT_BRIDGE_TOKEN" not in read_example(tmp_path)
    target.write_text(example.replace("# DATABASE_PASSWORD=", ""), "utf-8")
    with pytest.raises(ValueError):
        read_example(tmp_path)


def test_explicit_empty_is_not_a_listener_or_timeout_default(tmp_path):
    with pytest.raises(ValueError, match="AGENT_ACCESS_TIMEOUT_SECONDS"):
        load_environment(tmp_path, {"AGENT_ACCESS_TIMEOUT_SECONDS": ""})


@pytest.mark.parametrize("host,override,expected", [
    ("127.0.0.1", None, "host.docker.internal"), ("localhost", None, "host.docker.internal"),
    ("::1", None, "host.docker.internal"), ("db.internal", None, "db.internal"),
    ("10.8.0.12", None, "10.8.0.12"), ("127.0.0.1", "localhost", "localhost"),
    ("localhost", "", None),
])
def test_container_rewrites_only_file_loopback(tmp_path, host, override, expected):
    private = tmp_path / "local.env"
    private.write_text("DATABASE_HOST=" + host)
    env = {"APP_ENV_FILE": str(private), "AGENT_CONTAINER": "1", "APP_ENV": "local"}
    if override is not None:
        env["DATABASE_HOST"] = override
    if expected is None:
        with pytest.raises(ValueError, match="DATABASE_HOST"):
            load_environment(tmp_path, env)
        assert env["DATABASE_HOST"] == ""
    else:
        load_environment(tmp_path, env)
        assert env["DATABASE_HOST"] == expected


def test_business_inputs_apply_to_selected_environment(tmp_path):
    data = json.loads((paths.ROOT / "startup.json").read_bytes())
    field = dict(data["inputs"][0], key="FACTORY_CODE", defaults={}, when={"environment": ["test"]})
    field.pop("derive")
    data["business_inputs"] = [field]
    (tmp_path / "startup.json").write_text(json.dumps(data))
    load_environment(tmp_path, {})
    with pytest.raises(ValueError, match="FACTORY_CODE"):
        load_environment(tmp_path, {"APP_ENV": "test"})
    load_environment(tmp_path, {"APP_ENV": "test", "FACTORY_CODE": "a"})


def test_unknown_private_inputs_are_preserved_but_never_exported(tmp_path):
    path = tmp_path / ".env.local"
    original = b"DEPRECATED_KEY=kept\nAGENT_CONTAINER=1\nDATABASE_HOST=127.0.0.1\nSERVER_PORT=10010\n"
    path.write_bytes(original)
    env = {}
    load_environment(tmp_path, env)
    assert "DEPRECATED_KEY" not in env and "AGENT_CONTAINER" not in env
    assert env["SERVER_PORT"] == "10010" and env["DATABASE_HOST"] == "127.0.0.1"
    assert path.read_bytes() == original


@pytest.mark.parametrize("key", ["APP_ENV", "APP_ENV_FILE", "FIRST_ADMIN_FILE", "FIRST_ADMIN_PASSWORD",
                                 "DATABASE_MIGRATION_CREDENTIAL_FILE", "DATABASE__URL", "DATABASE_URL",
                                 "POSTGRESQL_DATABASE_URL"])
def test_forbidden_private_keys_are_rejected_even_with_unknown_keys(tmp_path, key):
    (tmp_path / ".env.local").write_text(f"DEPRECATED_KEY=kept\n{key}=secret-marker\n")
    with pytest.raises(ValueError) as error:
        load_environment(tmp_path, {})
    assert "secret-marker" not in str(error.value)


@pytest.mark.parametrize("name", ["local", "test", "production"])
def test_invalid_model_url_never_becomes_configured(tmp_path, monkeypatch, name):
    env = dict(APP_ENV=name, OPENAI_BASE_URL="private-invalid", OPENAI_MODEL="fixture", OPENAI_API_KEY="fixture")
    with pytest.raises(ValueError, match="OPENAI_BASE_URL") as failure:
        load_environment(tmp_path, env)
    assert "private-invalid" not in str(failure.value)
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    assert settings.missing_settings() == ["OPENAI_BASE_URL"]


@pytest.mark.parametrize("name", ["local", "test"])
def test_empty_deferred_input_preserves_model_free_login(tmp_path, name):
    env = dict(APP_ENV=name, OPENAI_BASE_URL="", OPENAI_API_KEY="", OPENAI_MODEL="")
    load_environment(tmp_path, env)
    assert all(env[key] == "" for key in settings.MODEL_ENV)


def test_deferred_business_input_is_required_in_production(tmp_path):
    data = json.loads((paths.ROOT / "startup.json").read_bytes())
    field = next(i for i in data["inputs"] if i["key"] == "OPENAI_BASE_URL")
    data["business_inputs"] = [dict(field, key="BUSINESS_URL")]
    (tmp_path / "startup.json").write_text(json.dumps(data))
    for env in ("local", "test"):
        load_environment(tmp_path, {"APP_ENV": env})
        load_environment(tmp_path, {"APP_ENV": env, "BUSINESS_URL": ""})
    for settings in ({}, {"BUSINESS_URL": ""}, {"BUSINESS_URL": "bad"}):
        with pytest.raises(ValueError, match="BUSINESS_URL"):
            load_environment(tmp_path, {"APP_ENV": "production", **settings})
    load_environment(tmp_path, {"APP_ENV": "production", "BUSINESS_URL": "https://fixture.invalid"})


@pytest.mark.parametrize("name", ["test", "production"])
def test_non_development_container_keeps_private_loopback(tmp_path, name):
    path = tmp_path / "private.env"
    path.write_text("DATABASE_HOST=127.0.0.1")
    env = {"APP_ENV": name, "APP_ENV_FILE": str(path), "AGENT_CONTAINER": "1"}
    load_environment(tmp_path, env)
    assert env["DATABASE_HOST"] == "127.0.0.1"


@pytest.mark.parametrize("value", ["0", "-1", "abc", "nan", "inf"])
def test_invalid_recheck_is_rejected_before_binding(tmp_path, value):
    env = {"AGENT_ACCESS_RECHECK_SECONDS": value}
    for parse in (lambda: load_environment(tmp_path, env), lambda: settings.TimeoutSettings(env)):
        with pytest.raises(ValueError, match="AGENT_ACCESS_RECHECK_SECONDS") as failure:
            parse()
        assert value not in str(failure.value)
    assert env == {"AGENT_ACCESS_RECHECK_SECONDS": value}


def test_settings_can_parse_an_isolated_mapping(tmp_path):
    env = {"APP_ENV": "test", "AGENT_ACCESS_RECHECK_SECONDS": "0.25", "NACOS_USERNAME": "isolated",
           "AGENT_PRINCIPAL_ID": "identity"}
    before = os.environ.copy()
    assert settings.bind_environment(env, root=tmp_path) == "test"
    assert settings.TimeoutSettings(env).access_recheck == 0.25
    assert settings.NacosSettings(env).username == "isolated"
    assert settings.auth_mode(env) == "required"
    assert settings.service_identity(env)[0] == "identity"
    assert settings.missing_settings(env) == list(settings.MODEL_ENV)
    assert os.environ == before


def test_settings_import_leaves_private_environment_unbound(tmp_path):
    private = tmp_path / ".env.local"
    private.write_text("broken")
    script = """
import os
from pathlib import Path

before = os.environ.copy()
from app.framework.config import settings
from app.framework.config.settings import timeout_seconds, run_token_limit

assert timeout_seconds("TIMEOUT", 10, {"TIMEOUT": "0.25"}) == 0.25
assert run_token_limit("5") == 5
assert settings.APP_ENV == "local" and os.environ == before
try:
    settings.bind_environment()
except ValueError as error:
    assert "APP_ENV_FILE" in str(error)
else:
    raise AssertionError("expected invalid file")
assert settings.APP_ENV == "local" and os.environ == before
Path(os.environ["APP_ENV_FILE"]).write_text("SERVER_PORT=15003")
assert settings.bind_environment() == "local" and os.environ["SERVER_PORT"] == "15003"
Path(os.environ["APP_ENV_FILE"]).write_text("broken")
assert settings.bind_environment() == "local"
"""
    env = {k: v for k, v in os.environ.items() if k not in CONFIG_KEYS | {"APP_ENV"}}
    subprocess.run([sys.executable, "-S", "-B", "-c", script], cwd=paths.ROOT,
                   env=dict(env, APP_ENV_FILE=str(private)), check=True)


def test_required_business_input_is_action_specific(tmp_path):
    data = json.loads((paths.ROOT / "startup.json").read_bytes())
    field = dict(data["inputs"][0], key="MIGRATION_CODE", defaults={}, when={"action": ["db-migrate"]})
    field.pop("derive")
    data["business_inputs"] = [field]
    (tmp_path / "startup.json").write_text(json.dumps(data))
    for action in ("check", "db-inspect", "start"):
        load_environment(tmp_path, {}, action=action)
    with pytest.raises(ValueError, match="MIGRATION_CODE"):
        load_environment(tmp_path, {}, action="db-migrate")
    load_environment(tmp_path, {"MIGRATION_CODE": "fixture"}, action="db-migrate")


@pytest.mark.parametrize(("overrides", "key"), [
    ({"AGENT_BRIDGE_ENABLED": "true", "AGENT_LIGHT_ENABLED": "true"}, "AGENT_API_PREFIX"),
    ({"AGENT_LIGHT_ENABLED": "true"}, "AGENT_API_PREFIX"),
    ({"AGENT_LIGHT_ENABLED": "true", "AGENT_API_PREFIX": " /api/agent "}, "AGENT_API_PREFIX"),
    ({"AGENT_BRIDGE_ENABLED": "true"}, "AGENT_AUTH_MODE"),
    ({"AGENT_LIGHT_ENABLED": "true", "AGENT_API_PREFIX": "/api/agent"}, "AGENT_AUTH_MODE"),
    ({"SERVER_HOST": "bad address"}, "SERVER_HOST"),
    ({"AGENT_INTEGRATION_QUEUE_TIMEOUT_MS": "1.5"}, "AGENT_INTEGRATION_QUEUE_TIMEOUT_MS"),
    ({"AGENT_INTEGRATION_QUEUE_TIMEOUT_MS": "-1"}, "AGENT_INTEGRATION_QUEUE_TIMEOUT_MS"),
    ({"AGENT_SHUTDOWN_TIMEOUT_SECONDS": "61"}, "AGENT_SHUTDOWN_TIMEOUT_SECONDS"),
    ({"MCP_CALL_TIMEOUT_SECONDS": "nan"}, "MCP_CALL_TIMEOUT_SECONDS"),
])
def test_invalid_runtime_settings_fail_during_resolution(tmp_path, overrides, key):
    with pytest.raises(ValueError, match=key):
        load_environment(tmp_path, overrides.copy())


@pytest.fixture
def isolated_binding(monkeypatch):
    with patch.dict(os.environ, {}, clear=True):
        monkeypatch.setattr(settings, "_binding", None)
        monkeypatch.setattr(settings, "_binding_history", [])
        monkeypatch.setattr(settings, "_published_env", "local")
        monkeypatch.setattr(settings, "APP_ENV", "local")
        yield


def test_rebinding_replaces_only_injected_values(isolated_binding, tmp_path):
    local = tmp_path / ".env.local"
    local.write_text("AGENT_PRINCIPAL_ID=old-owner\nSERVER_PORT=16000\n")
    os.environ["OPENAI_MODEL"] = "process"
    assert settings.bind_environment(root=tmp_path) == "local"
    assert os.environ["DATABASE_MIGRATION_MODE"] == "auto"
    os.environ["APP_ENV"] = "production"
    os.environ["APP_ENV_FILE"] = str(tmp_path / "missing")
    with pytest.raises(ValueError, match="APP_ENV_FILE"):
        settings.bind_environment(root=tmp_path, action="check")
    assert settings.APP_ENV == "local"
    with pytest.raises(ValueError, match="AGENT_AUTH_MODE"):
        settings.auth_mode()
    del os.environ["APP_ENV_FILE"]
    assert settings.bind_environment(root=tmp_path) == settings.APP_ENV == "production"
    assert os.environ["DATABASE_MIGRATION_MODE"] == "validate"
    assert os.environ["AGENT_AUTH_MODE"] == "required" and os.environ["OPENAI_MODEL"] == "process"
    assert "AGENT_PRINCIPAL_ID" not in os.environ and "SERVER_PORT" not in os.environ
    os.environ["APP_ENV_FILE"] = str(local)
    settings.bind_environment(root=tmp_path)
    assert os.environ["SERVER_PORT"] == "16000"
    os.environ["SERVER_PORT"] = "17000"
    del os.environ["APP_ENV_FILE"]
    os.environ.update(APP_ENV="local", PYTHON_DOTENV_DISABLED="1")
    settings.bind_environment(root=tmp_path)
    assert os.environ["SERVER_PORT"] == "17000" and "AGENT_PRINCIPAL_ID" not in os.environ
    del os.environ["PYTHON_DOTENV_DISABLED"]
    settings.bind_environment(root=tmp_path)
    assert os.environ["AGENT_PRINCIPAL_ID"] == "old-owner"


def test_rebinding_to_production_removes_private_credentials(isolated_binding, tmp_path):
    from support.knowledge import configuration

    (tmp_path / "kb.json").write_text(json.dumps(configuration(key_env="SITE_SEARCH_KEY")), "utf-8")
    (tmp_path / ".env.local").write_text(
        "AGENT_KNOWLEDGE_CONFIG=kb.json\nSITE_SEARCH_KEY=local-key\nMCP_CUSTOM_TOKEN=local-token\n", "utf-8")
    os.environ.update(SITE_SEARCH_KEY="", MCP_CUSTOM_TOKEN="from-process")
    assert settings.bind_environment(root=tmp_path) == "local"
    assert os.environ["SITE_SEARCH_KEY"] == "" and os.environ["MCP_CUSTOM_TOKEN"] == "from-process"
    del os.environ["SITE_SEARCH_KEY"], os.environ["MCP_CUSTOM_TOKEN"]
    assert settings.bind_environment(root=tmp_path) == "local"
    assert os.environ["SITE_SEARCH_KEY"] == "local-key" and os.environ["MCP_CUSTOM_TOKEN"] == "local-token"
    del os.environ["SITE_SEARCH_KEY"]
    assert settings.bind_environment(root=tmp_path) == "local"
    assert os.environ["SITE_SEARCH_KEY"] == "local-key"
    os.environ["APP_ENV"] = "production"
    assert settings.bind_environment(root=tmp_path) == "production"
    assert "SITE_SEARCH_KEY" not in os.environ and "MCP_CUSTOM_TOKEN" not in os.environ


def test_restored_local_values_stay_local_across_repeated_patches(isolated_binding, tmp_path):
    (tmp_path / ".env.local").write_text("AGENT_AUTH_MODE=required\nDATABASE_PASSWORD=local-only\n")
    for _ in range(2):
        assert settings.bind_environment(root=tmp_path) == "local"
        assert os.environ["DATABASE_PASSWORD"] == "local-only"
        with patch.dict(os.environ, APP_ENV="production"):
            assert settings.bind_environment(root=tmp_path) == "production"
            assert "DATABASE_PASSWORD" not in os.environ
            assert os.environ["DATABASE_MIGRATION_MODE"] == "validate"


def test_binding_recovers_after_patch_and_revalidates_hits(isolated_binding):
    from app import bootstrap

    os.environ["PYTHON_DOTENV_DISABLED"] = "1"
    with patch.dict(os.environ, DATABASE_TYPE="sqlite"):
        bootstrap.create_app()
    assert "PROJECT_ID" not in os.environ
    bootstrap.create_app()
    assert os.environ["PROJECT_ID"]
    with patch.dict(os.environ, AGENT_ACCESS_RECHECK_SECONDS=""):
        for entry in (bootstrap.create_app, bootstrap.check_application):
            with pytest.raises(ValueError, match="AGENT_ACCESS_RECHECK_SECONDS"):
                entry()
    os.environ["APP_ENV"] = "production"
    settings.bind_environment()
    os.environ["AGENT_AUTH_MODE"] = "development"
    for entry in (bootstrap.create_app, bootstrap.check_application):
        with pytest.raises(ValueError, match="AGENT_AUTH_MODE"):
            entry()


def test_first_bind_is_serialized_and_monkeypatch_is_inert(isolated_binding, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    from time import sleep

    os.environ["APP_ENV_FILE"] = "missing"
    with monkeypatch.context() as mp:
        mp.setattr(settings, "APP_ENV", "production")
        assert settings.APP_ENV == "production" and settings._binding is None
    del os.environ["APP_ENV_FILE"]
    os.environ["PYTHON_DOTENV_DISABLED"] = "1"
    load = settings.load_environment
    ready = Barrier(2)

    def slow_load(*args, **kwargs):
        sleep(0.05)
        return load(*args, **kwargs)

    def bind(_):
        ready.wait(timeout=5)
        return settings.bind_environment()

    with patch.object(settings, "load_environment", side_effect=slow_load) as loader, ThreadPoolExecutor(2) as pool:
        assert list(pool.map(bind, range(2))) == ["local", "local"]
        loader.assert_called_once()


@pytest.mark.parametrize("key", ["RUN_TIMEOUT_SECONDS", "AGENT_ACCESS_RECHECK_SECONDS",
                                 "AGENT_SHUTDOWN_TIMEOUT_SECONDS", "AGENT_INTEGRATION_QUEUE_TIMEOUT_MS",
                                 "AGENT_INTEGRATION_TIMEOUT_SECONDS", "MODEL_CONTEXT_WINDOW"])
@pytest.mark.parametrize("value", ["", "   "])
def test_required_numeric_values_never_default_when_explicit(tmp_path, key, value):
    from app.framework.config.environment import validate_runtime_values

    (tmp_path / ".env.local").write_text(f'{key}="{value}"')
    with pytest.raises(ValueError, match=key):
        load_environment(tmp_path, {})
    with pytest.raises(ValueError, match=key):
        validate_runtime_values({key: value})


@pytest.mark.parametrize(("key", "value"), [
    ("MODEL_CONTEXT_WINDOW", "-1"), ("MODEL_OUTPUT_RESERVE", "abc"), ("MODEL_OUTPUT_RESERVE", "100"),
    ("MODEL_COMPRESSION_TRIGGER_RATIO", "0"), ("MODEL_COMPRESSION_TRIGGER_RATIO", "0.91"),
    ("MODEL_COMPRESSION_TRIGGER_RATIO", "0.8_0"), ("MODEL_COMPRESSION_TRIGGER_RATIO", "nan"),
    ("AGENT_MCP_DELEGATION_MAX_TTL_SECONDS", "3601"), ("AGENT_MCP_CONFIRMATION_MAX_TTL_SECONDS", "0"),
    ("AGENT_MCP_ACCESS_CLOCK_SKEW_SECONDS", "301"), ("AGENT_MCP_ACCESS_CLOCK_SKEW_SECONDS", "-1"),
])
def test_scalar_limits_are_checked_before_publication(tmp_path, key, value):
    env = {"MODEL_CONTEXT_WINDOW": "100", key: value}
    with pytest.raises(ValueError, match=key):
        load_environment(tmp_path, env)
    assert "PROJECT_ID" not in env


def test_scalar_limits_allow_boundary_values(tmp_path):
    env = dict(MODEL_CONTEXT_WINDOW="100", MODEL_OUTPUT_RESERVE="99", MODEL_COMPRESSION_TRIGGER_RATIO="0.9",
               AGENT_MCP_DELEGATION_MAX_TTL_SECONDS="3600", AGENT_MCP_CONFIRMATION_MAX_TTL_SECONDS="1",
               AGENT_MCP_ACCESS_CLOCK_SKEW_SECONDS="300", AGENT_RUN_TOKEN_LIMIT="")
    load_environment(tmp_path, env)


def test_agent_only_control_is_rejected_outside_shared_contract(tmp_path):
    from app.framework.config.startup_contract import parse_env

    key = "AGENT_MIGRATION_INPUT"
    assert parse_env(f"{key}=temporary") == {key: "temporary"}
    (tmp_path / ".env.local").write_text(f"{key}=temporary")
    with pytest.raises(ValueError, match="APP_ENV"):
        load_environment(tmp_path, {})
    data = json.loads((paths.ROOT / "startup.json").read_bytes())
    data["inputs"][0]["renamed_from"] = key
    (tmp_path / "startup.json").write_text(json.dumps(data))
    with pytest.raises(ValueError, match=key):
        read_example(tmp_path)


@pytest.mark.parametrize(("name", "overrides", "key"), [
    ("local", {"AGENT_BRIDGE_BASE_URL": "http://[::1]:65535/"}, None),
    ("test", {"AGENT_BRIDGE_BASE_URL": "http://localhost:1"}, None),
    ("production", {"AGENT_BRIDGE_BASE_URL": "https://bridge.invalid"}, None),
    ("production", {"AGENT_BRIDGE_BASE_URL": "http://localhost"}, "AGENT_BRIDGE_BASE_URL"),
    ("test", {"AGENT_BRIDGE_BASE_URL": "https://localhost", "AGENT_CONTAINER": "1"}, "AGENT_BRIDGE_BASE_URL"),
    ("test", {"AGENT_BRIDGE_BASE_URL": "https://[::1]invalid"}, "AGENT_BRIDGE_BASE_URL"),
    ("test", {"AGENT_BRIDGE_BASE_URL": "https://999.999.999.999"}, "AGENT_BRIDGE_BASE_URL"),
    ("test", {"AGENT_BRIDGE_BASE_URL": "https://invalid..测试"}, "AGENT_BRIDGE_BASE_URL"),
    ("test", {"AGENT_BRIDGE_BASE_URL": "https://xn--.invalid"}, "AGENT_BRIDGE_BASE_URL"),
    ("test", {"AGENT_BRIDGE_BASE_URL": "https://.invalid"}, "AGENT_BRIDGE_BASE_URL"),
    ("test", {"AGENT_BRIDGE_BASE_URL": "https://invalid."}, "AGENT_BRIDGE_BASE_URL"),
    ("test", {"AGENT_BRIDGE_BASE_URL": "https://例え.테스트"}, None),
    ("test", {"AGENT_BRIDGE_BASE_URL": "https://测试.internal"}, None),
    ("test", {"AGENT_BRIDGE_BASE_URL": "https://bridge.invalid:"}, "AGENT_BRIDGE_BASE_URL"),
    ("test", {"TOKEN_SECRET": "private-token"}, "AGENT_BRIDGE_TOKEN"),
    ("test", {"AGENT_MCP_DELEGATION_SECRET": "private-token"}, "AGENT_BRIDGE_TOKEN"),
])
def test_bridge_checks_match_client(tmp_path, name, overrides, key):
    from app.business.foundation_client import build_client

    env = dict(APP_ENV=name, AGENT_AUTH_MODE="required", AGENT_ID="tools", AGENT_BRIDGE_ENABLED="true",
               AGENT_BRIDGE_BASE_URL="https://bridge.invalid", AGENT_BRIDGE_COOKIE_NAME=f"app_session_tools_{name}",
               AGENT_BRIDGE_TOKEN="private-token", DATABASE_TYPE="postgresql") | overrides
    if key is None:
        load_environment(tmp_path, env)
        assert build_client(env, transport=object()) is not None
    else:
        for validate in (lambda: load_environment(tmp_path, env), lambda: build_client(env)):
            with pytest.raises(ValueError, match=key) as failure:
                validate()
            assert "private-token" not in str(failure.value)


@pytest.mark.parametrize("change", ["none", "override", "OPENAI_API_KEY", "SERVER_PORT", "PROJECT_ID"])
def test_consecutive_production_patches_without_local_rebind(isolated_binding, tmp_path, change):
    (tmp_path / ".env.local").write_text(
        "AGENT_AUTH_MODE=required\nDATABASE_PASSWORD=local-only\nOPENAI_API_KEY=local-key\n"
    )
    settings.bind_environment(root=tmp_path)
    if change not in ("none", "override"):
        del os.environ[change]
    if change == "override":
        with patch.dict(os.environ, DATABASE_PASSWORD="temporary"):
            settings.bind_environment(root=tmp_path)
            assert os.environ["DATABASE_PASSWORD"] == "temporary"
    for _ in range(2):
        assert os.environ["DATABASE_PASSWORD"] == "local-only"
        with patch.dict(os.environ, APP_ENV="production"):
            assert settings.bind_environment(root=tmp_path) == "production"
            assert {"DATABASE_PASSWORD", "OPENAI_API_KEY"}.isdisjoint(os.environ)
            assert os.environ["DATABASE_MIGRATION_MODE"] == "validate"
            assert os.environ["DATABASE_TARGET_FILE"] == ".startup/targets/production.json"


def test_fresh_binding_rejects_explicit_auth_even_if_an_older_profile_matches(isolated_binding, tmp_path):
    settings.bind_environment(root=tmp_path)
    with patch.dict(os.environ, APP_ENV="production", AGENT_AUTH_MODE="required", OPENAI_MODEL="fixture", clear=True):
        settings.bind_environment(root=tmp_path)
    with patch.dict(os.environ, APP_ENV="production", clear=True):
        settings.bind_environment(root=tmp_path)
        os.environ.update(OPENAI_MODEL="fixture", AGENT_AUTH_MODE="development")
        with pytest.raises(ValueError, match="AGENT_AUTH_MODE"):
            settings.bind_environment(root=tmp_path)


def test_same_selector_preserves_override_matching_an_older_injection(isolated_binding, tmp_path):
    (tmp_path / ".env.local").write_text("DATABASE_PASSWORD=from-file\n")
    settings.bind_environment(root=tmp_path)
    os.environ.update(DATABASE_PASSWORD="temporary", SERVER_PORT="16000", OPENAI_MODEL="process")
    settings.bind_environment(root=tmp_path)
    os.environ.update(DATABASE_PASSWORD="from-file", APP_ENV="production")
    assert settings.bind_environment(root=tmp_path) == "production"
    assert os.environ["DATABASE_PASSWORD"] == "from-file"


@pytest.mark.parametrize("keys", [(), ("SERVER_HOST", "SERVER_PORT", "AGENT_API_PREFIX"),
                                  ("PROJECT_ID", "APP_NAME", "DATABASE_TARGET_FILE")])
def test_fresh_process_keeps_explicit_values_equal_to_previous_defaults(isolated_binding, tmp_path, keys):
    settings.bind_environment(root=tmp_path)
    assert os.environ["AGENT_AUTH_MODE"] == "development"
    explicit = {key: os.environ[key] for key in keys}
    with patch.dict(os.environ, explicit, APP_ENV="production", AGENT_AUTH_MODE="development", clear=True):
        with pytest.raises(ValueError, match="AGENT_AUTH_MODE"):
            settings.bind_environment(root=tmp_path)
        assert os.environ["AGENT_AUTH_MODE"] == "development"


def test_bridge_client_uses_selected_environment_without_overriding_explicit_mapping(isolated_binding, monkeypatch):
    from app.business.foundation_client import build_client

    monkeypatch.setattr(settings, "APP_ENV", "production")
    os.environ.update(AGENT_ID="tools", AGENT_BRIDGE_ENABLED="true", AGENT_BRIDGE_TOKEN="bridge-only",
                      AGENT_BRIDGE_BASE_URL="https://fixture.invalid",
                      AGENT_BRIDGE_COOKIE_NAME="app_session_tools_production")
    assert build_client(transport=object()).cookie_name == "app_session_tools_production"
    with pytest.raises(ValueError, match="AGENT_BRIDGE_COOKIE_NAME"):
        build_client(dict(os.environ), transport=object())
    os.environ["AGENT_BRIDGE_COOKIE_NAME"] = "app_session_tools_local"
    with pytest.raises(ValueError, match="AGENT_BRIDGE_COOKIE_NAME"):
        build_client(transport=object())


def test_production_file_replaces_injections_after_deletion_and_override(isolated_binding, tmp_path):
    (tmp_path / ".env.local").write_text("DATABASE_PASSWORD=local-password\nOPENAI_API_KEY=local-key\n")
    (tmp_path / "prod.env").write_text("DATABASE_PASSWORD=prod-password\nOPENAI_API_KEY=prod-key\n"
                                       "OPENAI_MODEL=file-model\n")
    settings.bind_environment(root=tmp_path)
    for _ in range(2):
        with patch.dict(os.environ, APP_ENV="production", APP_ENV_FILE="prod.env",
                        AGENT_AUTH_MODE="required", OPENAI_MODEL="process-model"):
            del os.environ["SERVER_PORT"]
            assert settings.bind_environment(root=tmp_path, action="check") == "production"
            assert os.environ["DATABASE_PASSWORD"] == "prod-password"
            assert os.environ["OPENAI_API_KEY"] == "prod-key"
            assert os.environ["DATABASE_MIGRATION_MODE"] == "validate"
            assert os.environ["DATABASE_TARGET_FILE"] == ".startup/targets/production.json"
            assert os.environ["OPENAI_MODEL"] == "process-model"
