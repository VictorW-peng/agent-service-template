"""Standalone file sync uses a disposable worktree, never the developer's environment."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from unittest.mock import patch

import pytest

from scripts import setup_local as setup


@pytest.fixture
def source(tmp_path, monkeypatch):
    src = Path(setup.__file__).resolve().parents[1]
    for name in (".gitignore", "startup.json"):
        shutil.copyfile(src / name, tmp_path / name)
    for item in json.loads((src / "startup.json").read_text("utf8"))["inputs"]:
        monkeypatch.delenv(item["key"], raising=False)
    monkeypatch.setattr("sys.stdin.isatty", lambda: False)
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    return tmp_path


def test_standalone_update_and_reentry(source, capsys):
    files = [source / f".env.{name}" for name in setup.ENVIRONMENTS]
    local = b"# keep\r\nDATABASE_TYPE=sqlite\r\nSERVER_PORT=23456\r\nOLD_VALUE=private-sentinel\r\n"
    files[0].write_bytes(local)
    with patch.dict(os.environ, OPENAI_API_KEY="process-only"):
        _, ready = setup.sync_environment(source, "update")
    assert not ready
    assert files[0].read_bytes().startswith(local)
    assert (source / setup.PENDING).exists()
    (source / setup.PENDING).unlink()
    first = [file.read_bytes() for file in files]
    assert [setup.parse(data)["DATABASE_TYPE"] for data in first] == ["sqlite", "postgresql", "postgresql"]
    assert all(b"process-only" not in data for data in first)
    assert all(b"private-sentinel" not in data for data in first[1:])
    files[0].write_bytes(first[0].replace(b"AGENT_AUTH_MODE=development", b""))
    _, ready = setup.sync_environment(source, "launch")
    assert ready and not (source / setup.PENDING).exists()
    assert setup.parse(files[0].read_bytes())["DATABASE_TYPE"] == "sqlite"
    assert setup.parse(files[0].read_bytes())["AGENT_AUTH_MODE"] == "development"
    final = [file.read_bytes() for file in files]
    setup.sync_environment(source, "update")
    assert final == [file.read_bytes() for file in files]
    output = capsys.readouterr().out
    assert "OLD_VALUE" in output and "private-sentinel" not in output and "process-only" not in output


def test_standalone_rejects_legacy_url_and_defaults_to_postgres(source):
    local = source / ".env.local"
    raw = b"POSTGRESQL_DATABASE_URL=private-sentinel"
    local.write_bytes(raw)
    with pytest.raises(ValueError, match="POSTGRESQL_DATABASE_URL") as error:
        setup.sync_environment(source, "launch")
    assert "private-sentinel" not in str(error.value)
    assert local.read_bytes() == raw
    local.unlink()
    with pytest.raises(ValueError, match="DATABASE_PASSWORD"):
        setup.sync_environment(source, "update")
    assert setup.parse(local.read_bytes())["DATABASE_TYPE"] == "postgresql"


def test_update_skips_current_install_and_stops_before_changes(source, monkeypatch):
    monkeypatch.setattr(setup, "__file__", str(source / "scripts/setup_local.py"))
    monkeypatch.setattr(sys, "argv", ["setup_local.py", "update"])
    (source / ".env.local").write_text("DATABASE_TYPE=sqlite\n")
    with patch.object(setup, "dependencies_current", return_value=False), \
            patch.object(setup, "service", side_effect=ValueError("running")) as service:
        with pytest.raises(ValueError, match="running"):
            setup.main()
        service.assert_called_once_with(source, "status")
        assert not (source / ".env.test").exists()
    with patch.object(setup, "dependencies_current", return_value=True), \
            patch.object(setup, "service") as service:
        assert setup.main() == 0
        service.assert_not_called()
        assert (source / setup.PENDING).read_bytes() == b"installed\n"
        monkeypatch.setattr(sys, "argv", ["setup_local.py", "launch"])
        assert setup.main() == 0
        service.assert_called_once_with(source, "prepare", "local")
        assert not (source / setup.PENDING).exists()


def test_renamed_secret_and_explicit_blank_are_not_replaced(source, capsys):
    path = source / "startup.json"
    schema = json.loads(path.read_text("utf8"))
    key = next(i for i in schema["inputs"] if i["key"] == "OPENAI_API_KEY")
    key["renamed_from"] = "OLD_KEY"
    path.write_text(json.dumps(schema), encoding="utf8")
    local = source / ".env.local"
    local.write_bytes(b"DATABASE_TYPE=sqlite\nOLD_KEY=unprinted\n")
    setup.sync_environment(source, "launch")
    out = capsys.readouterr().out
    assert "OLD_KEY" in out and "unprinted" not in out
    saved = local.read_bytes()
    for extra in (b"OPENAI_API_KEY=second\n", b"DATABASE_TYPE=\n"):
        data = saved + extra if extra.startswith(b"OPENAI") else saved.replace(b"DATABASE_TYPE=sqlite\n", extra)
        local.write_bytes(data)
        with pytest.raises(ValueError):
            setup.sync_environment(source, "launch")
        assert data == local.read_bytes()


@pytest.mark.parametrize(("key", "value"), [
    ("SERVER_PORT", "70000"), ("AGENT_ACCESS_RECHECK_SECONDS", "abc"),
    ("AGENT_INTEGRATION_QUEUE_TIMEOUT_MS", "0.5"), ("RUN_TIMEOUT_SECONDS", "-1"),
])
def test_invalid_value_stops_before_writes(source, key, value):
    local = source / ".env.local"
    raw = f"DATABASE_TYPE=sqlite\n{key}={value}\n".encode()
    local.write_bytes(raw)
    with pytest.raises(ValueError, match=key) as failure:
        setup.sync_environment(source, "launch")
    assert "第 2 行" in str(failure.value) and value not in str(failure.value)
    assert local.read_bytes() == raw and not (source / setup.PENDING).exists()


def test_bridge_token_is_generated_once_in_isolated_launcher(source):
    root = Path(setup.__file__).resolve().parents[1]
    for name in ("scripts/setup_local.py", "app/framework/config/environment.py", "app/framework/config/paths.py",
                 "app/framework/config/startup_contract.py", "app/framework/config/startup.schema.json"):
        (source / name).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(root / name, source / name)
    local = source / ".env.local"
    local.write_text("AGENT_BRIDGE_ENABLED=true\nAGENT_AUTH_MODE=required\nAGENT_BRIDGE_COOKIE_NAME=app_session_agent_local\n"
                     "AGENT_BRIDGE_BASE_URL=https://fixture.invalid\nDATABASE_USERNAME=runner\nDATABASE_PASSWORD=fixture\n"
                     "OPENAI_BASE_URL=\nAGENT_ACCESS_RECHECK_SECONDS=0.25\n")
    for name in ("test", "production"):
        (source / f".env.{name}").touch()
    env = {k: v for k, v in os.environ.items() if k not in {"APP_ENV", "APP_ENV_FILE"}}
    command = [sys.executable, "-I", "-B", "-X", "utf8", "-S", "scripts/setup_local.py", "launch"]
    first = subprocess.run(command, cwd=source, env=env, capture_output=True, check=True)
    token = setup.parse(local.read_bytes())["AGENT_BRIDGE_TOKEN"]
    assert token and token.encode() not in first.stdout + first.stderr
    subprocess.run(command, cwd=source, env=env, capture_output=True, check=True)
    assert setup.parse(local.read_bytes())["AGENT_BRIDGE_TOKEN"] == token
    assert all(token.encode() not in (source / f".env.{env}").read_bytes() for env in ("test", "production"))


def test_composition_uses_process_overrides_on_every_sync(source, monkeypatch):
    local = source / ".env.local"
    local.write_text("AGENT_LIGHT_ENABLED=true\nAUTH_WEB_ORIGINS=https://fixture.invalid\n"
                     "DATABASE_USERNAME=runner\nDATABASE_PASSWORD=fixture\n")
    monkeypatch.setenv("AGENT_API_PREFIX", "/api/agent")
    monkeypatch.setenv("AGENT_AUTH_MODE", "required")
    for _ in range(2):
        setup.sync_environment(source, "update")
    assert setup.parse(local.read_bytes())["AGENT_LIGHT_ENABLED"] == "true"


def test_business_required_value_cannot_be_explicitly_blank(source):
    path = source / "startup.json"
    data = json.loads(path.read_bytes())
    field = dict(data["inputs"][0], key="LOCAL_CODE", defaults={}, empty_allowed=True, when={"action": ["start"]})
    field.pop("derive")
    data["business_inputs"] = [field]
    path.write_text(json.dumps(data))
    (source / ".env.local").write_text("DATABASE_TYPE=sqlite\nLOCAL_CODE=\n")
    with pytest.raises(ValueError, match="LOCAL_CODE"):
        setup.sync_environment(source, "launch")


BRIDGE = dict(AGENT_AUTH_MODE="required", AGENT_BRIDGE_ENABLED="true", AGENT_ID="agent",
              AGENT_BRIDGE_BASE_URL="https://fixture.invalid", AGENT_BRIDGE_COOKIE_NAME="app_session_agent_local",
              DATABASE_TYPE="postgresql", DATABASE_USERNAME="runner", DATABASE_PASSWORD="fixture")


def write_local(root, values):
    data = "\n".join(setup.assignment(key, value) for key, value in values.items()).encode()
    (root / ".env.local").write_bytes(data)
    return data


@pytest.mark.parametrize(("key", "value"), [
    ("AGENT_ID", " bad-secret"), ("AGENT_BRIDGE_COOKIE_NAME", "bad-secret"),
    ("AGENT_BRIDGE_TOKEN", "bad secret"), ("AGENT_BRIDGE_TOKEN", "bad,secret"),
    ("AGENT_BRIDGE_TOKEN", "REPLACE_WITH_SECRET"), ("DATABASE_TYPE", "sqlite"),
    ("AGENT_BRIDGE_BASE_URL", "https://name@fixture.invalid"),
    ("AGENT_BRIDGE_BASE_URL", "http://fixture.invalid"), ("AGENT_BRIDGE_BASE_URL", "https://fixture.invalid:0"),
    ("AGENT_BRIDGE_BASE_URL", "https://fixture.invalid:65536"),
    ("AGENT_BRIDGE_BASE_URL", "https://999.999.999.999"),
    ("AGENT_BRIDGE_BASE_URL", "https://invalid..测试"),
    ("AGENT_BRIDGE_BASE_URL", "https://xn--.invalid"),
    ("AGENT_BRIDGE_BASE_URL", "https://fixture.invalid/path"),
    ("AGENT_BRIDGE_BASE_URL", "https://fixture.invalid?bad-secret"),
    ("AGENT_BRIDGE_BASE_URL", "https://fixture.invalid#bad-secret"),
    ("MODEL_CONTEXT_WINDOW", "-1"), ("MODEL_OUTPUT_RESERVE", "abc"),
    ("MODEL_COMPRESSION_TRIGGER_RATIO", "1.0"), ("AGENT_MCP_DELEGATION_MAX_TTL_SECONDS", "3601"),
    ("AGENT_ACCESS_RECHECK_SECONDS", "   "),
])
def test_bad_bridge_or_scalar_stops_wizard_and_listener(source, capsys, key, value):
    values = BRIDGE | {key: value}
    original = write_local(source, values)
    for env in ("test", "production"):
        (source / f".env.{env}").touch()
    with (patch.object(setup.secrets, "token_urlsafe", return_value="random-secret"),
          patch.object(setup, "save") as save):
        with pytest.raises(ValueError, match=key) as failure:
            setup.sync_environment(source, "launch")
        save.assert_not_called()
    assert (source / ".env.local").read_bytes() == original
    assert not (source / ".env.test").read_bytes() and not (source / ".env.production").read_bytes()
    assert not (source / ".startup").exists()
    process = dict(os.environ, APP_ENV="local", PYTHON_DOTENV_DISABLED="1", AGENT_BRIDGE_TOKEN="random-secret")
    process.pop("APP_ENV_FILE", None)
    run = subprocess.run([sys.executable, "-B", "-S", "-m", "scripts.listener"],
                         capture_output=True, text=True, env=process | values)
    assert run.returncode and key in run.stderr
    diagnostic = str(failure.value) + capsys.readouterr().out + run.stdout + run.stderr
    assert "secret" not in diagnostic and "REPLACE_WITH_SECRET" not in diagnostic


@pytest.mark.parametrize("location", ["file", "process", "both"])
def test_legacy_bridge_token_never_triggers_generation(source, monkeypatch, capsys, location):
    path = source / "startup.json"
    data = json.loads(path.read_bytes())
    item = next(i for i in data["inputs"] if i["key"] == "AGENT_BRIDGE_TOKEN")
    item["renamed_from"] = "OLD_BRIDGE_TOKEN"
    path.write_text(json.dumps(data))
    values = BRIDGE.copy()
    if location == "file":
        values["OLD_BRIDGE_TOKEN"] = "old-secret"
    else:
        monkeypatch.setenv("OLD_BRIDGE_TOKEN", "old-secret")
    if location == "both":
        monkeypatch.setenv("AGENT_BRIDGE_TOKEN", "new-secret")
    original = write_local(source, values)
    with patch.object(setup.secrets, "token_urlsafe") as generate:
        with pytest.raises(ValueError, match="OLD_BRIDGE_TOKEN") as failure:
            setup.sync_environment(source, "launch")
        generate.assert_not_called()
    assert "secret" not in str(failure.value) + capsys.readouterr().out
    assert (source / ".env.local").read_bytes() == original and not (source / ".startup").exists()


def test_agent_control_and_quoted_assignment_follow_shared_syntax():
    from app.framework.config.startup_contract import parse_env

    literal = "  KEY = 'value # = $'  "
    assert setup.parse(literal.encode()) == parse_env(literal)
    with pytest.raises(ValueError, match="第 2 行.*AGENT_MIGRATION_INPUT") as failure:
        setup.parse(b"# comment\nAGENT_MIGRATION_INPUT=bad-secret")
    assert "bad-secret" not in str(failure.value)


def test_window_relation_uses_merged_process_and_file(source, monkeypatch):
    monkeypatch.setenv("MODEL_CONTEXT_WINDOW", "2000000")
    original = write_local(source, dict(DATABASE_TYPE="sqlite", MODEL_OUTPUT_RESERVE="1200000"))
    _, resolved = setup.environment.resolve_environment(source, {"MODEL_CONTEXT_WINDOW": "2000000"})
    assert resolved["MODEL_OUTPUT_RESERVE"] == "1200000"
    setup.sync_environment(source, "launch")
    assert (source / ".env.local").read_bytes().startswith(original)
    monkeypatch.setenv("MODEL_CONTEXT_WINDOW", "1200000")
    with patch.object(setup, "save") as save, pytest.raises(ValueError, match="MODEL_OUTPUT_RESERVE"):
        setup.sync_environment(source, "launch")
    save.assert_not_called()


@pytest.mark.parametrize("origin", ["https://例え.테스트", "https://测试.internal"])
def test_international_bridge_host_passes_wizard_and_listener(source, origin):
    write_local(source, BRIDGE | {"AGENT_BRIDGE_BASE_URL": origin})
    setup.sync_environment(source, "launch")
    local = source / ".env.local"
    assert setup.parse(local.read_bytes())["AGENT_BRIDGE_BASE_URL"] == origin
    result = subprocess.run([sys.executable, "-B", "-S", "-m", "scripts.listener"],
                            env=dict(os.environ, APP_ENV="local", APP_ENV_FILE=str(local)), capture_output=True)
    assert result.returncode == 0, result.stderr
