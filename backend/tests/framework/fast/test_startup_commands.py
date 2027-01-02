"""Public short-action protocol. No live database or user configuration."""
import io
import json
import os
import ssl
from contextlib import asynccontextmanager
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest

from app.framework.config.environment import CONFIG_KEYS, load_environment, read_example

ROOT = Path(__file__).resolve().parents[3]
PRIVATE = "sensitive-fixture-only"


def invoke(*args, **settings):
    env = {k: v for k, v in os.environ.items()
           if k not in CONFIG_KEYS | {"APP_ENV", "FIRST_ADMIN_FILE", "DATABASE_MIGRATION_CREDENTIAL_FILE"}}
    env.update(PYTHON_DOTENV_DISABLED="1", AGENT_AUTH_MODE="development", DATABASE_TYPE="sqlite")
    env.update(settings)
    if os.name == "nt":
        command = ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", "./service.ps1"]
    else:
        command = ["bash", "service.sh"]
    result = subprocess.run([*command, *args, "-json" if os.name == "nt" else "--json"],
                            cwd=ROOT, env=env, capture_output=True, timeout=120)
    assert PRIVATE.encode() not in result.stdout + result.stderr
    assert b"Traceback" not in result.stderr
    return result.returncode, json.loads(result.stdout) if result.returncode != 2 else None


def test_prepare_lowercase_json():
    status, report = invoke("prepare", "local")
    assert status == 0 and report["phase"] == "prepare" and report["status"] == "ok"


def test_check_service():
    status, report = invoke("check", "local", OPENAI_API_KEY=PRIVATE)
    assert status == 0 and report["status"] == "ok"
    assert report["protocol"] == 1 and report["service"] == "agent"
    assert report["phase"] == "check" and report["databaseState"] == "not_applicable"
    assert report["missing"] == []
    assert invoke("check", "staging")[0] == 2


@pytest.mark.parametrize(("key", "value"), [
    ("DATABASE_MIGRATION_MODE", "unexpected"),
    ("FIRST_ADMIN_FILE", PRIVATE),
    ("DATABASE_MIGRATION_CREDENTIAL_FILE", PRIVATE),
    ("POSTGRESQL_DATABASE_URL", PRIVATE),
    ("AGENT_BRIDGE_ENABLED", "true"),
])
def test_invalid_inputs(key, value):
    status, report = invoke("check", "local", **{key: value})
    assert status == 1 and report["status"] == "blocked"
    assert report["code"] == "config" and report["missing"]


@pytest.mark.parametrize("line", ["FIRST_ADMIN_FILE=foo", "DATABASE_MIGRATION_CREDENTIAL_FILE=file",
                                  "APP_ENV=local", "BAD=\x00foo", "BAD=1\nBAD=2"])
def test_private_environment_rejects_unsafe_values(tmp_path, line):
    (tmp_path / ".env.local").write_text(line)
    with pytest.raises(ValueError):
        load_environment(tmp_path, {})


def test_local_storage_defaults_and_explicit_overrides(tmp_path):
    local = {}
    load_environment(tmp_path, local)
    assert local["DATABASE_TYPE"] == "postgresql" and local["AGENT_AUTH_MODE"] == "development"
    for name in ("test", "production"):
        selected = {"APP_ENV": name}
        load_environment(tmp_path, selected)
        assert selected["DATABASE_TYPE"] == "postgresql"
    (tmp_path / ".env.local").write_text("DATABASE_TYPE=postgresql\n")
    selected = {}
    load_environment(tmp_path, selected)
    assert selected["DATABASE_TYPE"] == "postgresql" and not selected.get("DATABASE_PASSWORD")
    selected = {"DATABASE_TYPE": "sqlite"}
    load_environment(tmp_path, selected)
    assert selected["DATABASE_TYPE"] == "sqlite"


def test_startup_manifest():
    manifest = json.loads((ROOT / "startup.json").read_text("utf-8"))
    assert manifest["template"] == manifest["profile"] == "agent"
    assert manifest["schema_version"] == 2 and manifest["business_inputs"] == [] and "check" in manifest["actions"]
    inputs = {item["key"]: item for item in manifest["inputs"]}
    assert len(inputs) == len(manifest["inputs"])
    example = read_example(ROOT)
    for key in ("DATABASE_TARGET_FILE", "DATABASE_MIGRATION_MODE", "PROJECT_ID", "APP_NAME", "DATABASE_TYPE"):
        assert key in inputs and key in example and key in CONFIG_KEYS
    for key, scope in (("FIRST_ADMIN_FILE", "first_admin"),):
        assert inputs[key]["scope"] == scope and inputs[key]["sensitive"]
        assert key not in CONFIG_KEYS and key not in example
    light = manifest["upgrade"]["light_managed"]
    assert len(light) == 20 and "app/business/light/db/versions/0004_xinjing_jti_and_session_cleanup.py" in light
    structures = json.loads((ROOT / "app/framework/db/protocol_v2/structure.json").read_text("utf-8"))
    assert {(item["domain"], item["from"], item["to"]) for item in manifest["database"]["revisions"]} == {
        (name, start, list(structures[name])[-1]) for name in ("agentscope", "agent_app", "light_app")
        for start in ["empty", *list(structures[name])[:-1]]
    }


def test_offline_check_opens_no_sockets_or_output_files():
    script = """
from app.startup import main, offline_guard
import os
import sys

def deny_io(event, args):
    if event == 'open' and args[2] & (os.O_CREAT | os.O_WRONLY | os.O_RDWR | os.O_TRUNC):
        raise SystemExit('unexpected file write')
    if event in ('socket.connect', 'socket.bind', 'socket.getaddrinfo', 'os.mkdir', 'os.remove', 'subprocess.Popen'):
        raise SystemExit('unexpected effect: ' + event)

sys.addaudithook(offline_guard)
sys.addaudithook(deny_io)
sys.exit(main(['check', 'local', '--json']))
"""
    env = {key: value for key, value in os.environ.items() if key not in CONFIG_KEYS | {"APP_ENV"}}
    env.update(PYTHON_DOTENV_DISABLED="1", AGENT_AUTH_MODE="development", DATABASE_TYPE="sqlite")
    result = subprocess.run([sys.executable, "-B", "-X", "utf8", "-c", script], cwd=ROOT,
                            env=env, capture_output=True, timeout=120)
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)["status"] == "ok"


@pytest.mark.parametrize("mode", ["allow", "invalid", "verify-full", "verify-ca"])
def test_check_requires_supported_tls_and_trust(mode):
    status, report = invoke("check", "local", DATABASE_TYPE="postgresql", DATABASE_USERNAME="runner",
                            DATABASE_PASSWORD=PRIVATE, DATABASE_SSL_MODE=mode)
    assert status == 1 and report["missing"][0]["key"] in {"DATABASE_SSL_MODE", "DATABASE_SSL_ROOT_CERT"}


def test_url_round_trip():

    from app.framework.db.connection import database_url

    text = "用户 :/%@#"
    url = database_url(dict(DATABASE_HOST="::1", DATABASE_PORT="5432", DATABASE_USERNAME=text,
                            DATABASE_PASSWORD=text, DATABASE_NAME=text, DATABASE_SSL_MODE="require"))
    assert (url.username, url.password, url.host, url.database) == (text, text, "::1", text)


def test_postgres_pool_checks_stale_connections_before_reuse(monkeypatch):
    from unittest.mock import Mock
    from app.framework.db import connection

    create = Mock()
    monkeypatch.setattr(connection, "create_async_engine", create)
    connection.create_engine("postgresql+asyncpg://db.invalid/test")
    assert create.call_args.kwargs["pool_pre_ping"] is True
    assert create.call_args.kwargs["pool_recycle"] == 1800


def test_light_check_needs_no_live_target():
    light = dict(AGENT_LIGHT_ENABLED="true", AGENT_ID="fixture-agent", PROJECT_ID="fixture",
                 AGENT_API_PREFIX="/api/agent", AGENT_AUTH_MODE="required", AUTH_LOGIN_MODE="local",
                 AUTH_WEB_ORIGINS="http://localhost:5173", DATABASE_TARGET_FILE=".startup/test.json",
                 DATABASE_TYPE="postgresql", DATABASE_HOST="db.invalid", DATABASE_PORT="5432",
                 DATABASE_USERNAME="runner", DATABASE_PASSWORD=PRIVATE, DATABASE_NAME="fixture",
                 DATABASE_SSL_MODE="require", AUTH_COOKIE_PATH="/api")
    status, report = invoke("check", "test", **light)
    assert status == 0 and report["databaseState"] == "unverified"
    assert report["adminState"] == "unknown" and report["next"] == "prepare"
    status, report = invoke("check", "test", **{**light, "AUTH_LOGIN_MODE": "xinjing"})
    assert status == 1 and report["missing"][0]["key"] == "XJ_ENTRY_ENABLED"


def test_first_admin_input_requires_light():
    status, report = invoke("prepare", "local", FIRST_ADMIN_FILE=PRIVATE)
    assert status == 1 and report["missing"][0]["key"] == "FIRST_ADMIN_FILE"


@pytest.fixture
def terminal(monkeypatch):
    class Terminal(io.StringIO):
        def isatty(self):
            return True

    monkeypatch.delenv("FIRST_ADMIN_FILE", raising=False)
    monkeypatch.setattr(sys, "stdin", Terminal("yes\n"))
    monkeypatch.setattr(sys, "__stderr__", Terminal())
    return sys.__stderr__


@pytest.mark.parametrize("password", ["密" * 24, " abcdef "])
def test_first_admin_retries_only_password(terminal, monkeypatch, password):
    from app.startup import collect_admin

    fields = dict(username="owner", display_name="管理员甲", xinjing_subject=PRIVATE)
    invalid = ["        ", "short", "密" * 25, "Change_Me", "REPLACE_WITH_fixture", "secret\0a", "secret-\ud800"]
    read = Mock(side_effect=[*fields.values(), *invalid, password])
    monkeypatch.setattr("getpass.getpass", read)
    assert collect_admin(True) == dict(fields, password=password)
    prompts = [call.args[0] for call in read.call_args_list]
    assert all(call.kwargs["stream"] is terminal for call in read.call_args_list)
    assert all(word in prompts[3] for word in ("8 个字符", "UTF-8", "72 字节", "空白", "占位", "NUL"))
    assert all("不回显" in prompt for prompt in prompts[3:])
    for reason, prompt in zip(("空白", "太短", "太长", "占位", "占位", "NUL", "编码"), prompts[4:], strict=True):
        assert reason in prompt and "重新输入密码" in prompt
    output = "".join(prompts) + terminal.getvalue()
    assert all(value not in output for value in (*fields.values(), *invalid, password))


@pytest.mark.parametrize("stop", [EOFError, KeyboardInterrupt])
def test_first_admin_cancel_after_invalid_password(terminal, monkeypatch, stop):
    from app.startup import Blocked, collect_admin

    read = Mock(side_effect=["owner", "管理员甲", "short", stop])
    monkeypatch.setattr("getpass.getpass", read)
    with pytest.raises(Blocked) as caught:
        collect_admin(False)
    assert caught.value.code == "admin" and "取消" in caught.value.item["reason"]
    assert "short" not in str(caught.value.item) + terminal.getvalue()
    assert read.call_count == 4


@pytest.fixture
def inspected_database(monkeypatch):
    from app import bootstrap, startup
    from app.framework.db import startup as database, target
    from app.framework.db.inspection import Inspection

    route = dict(host="db.invalid", port=5442, server_addr="172.18.0.2", server_port=5432, database_oid=123)
    server = SimpleNamespace(**route, database_name="fixture", login=PRIVATE)
    result = Inspection(server, route, "bound", {}, "validated")

    @asynccontextmanager
    async def inspected(*args):
        yield None, result

    monkeypatch.setenv("PROJECT_ID", "sample")
    monkeypatch.setenv("APP_ENV", "local")
    monkeypatch.setattr(startup, "installation", lambda: None)
    monkeypatch.setattr(startup, "configuration", lambda *_: (True, True, False))
    monkeypatch.setattr(bootstrap, "check_application", lambda **kw: bootstrap.application)
    monkeypatch.setattr(bootstrap, "sdk_schema", lambda: None)
    monkeypatch.setattr(database, "managed_database", inspected)
    monkeypatch.setattr(target, "read_target", lambda _: {"database_id": result.database_id})
    return result


def test_admin_file_and_machine_never_prompt(inspected_database, terminal, monkeypatch, tmp_path, capsys):
    from unittest.mock import AsyncMock
    from app import startup
    from app.framework.db import startup as database

    monkeypatch.setattr(database, "administrator_transaction", AsyncMock(return_value="pending"))
    monkeypatch.setattr("app.business.light.load_settings", lambda _: SimpleNamespace(xinjing=None))
    monkeypatch.setattr("getpass.getpass", lambda *a, **kw: pytest.fail("unexpected prompt"))
    args = ["admin-init", "local"]
    assert startup.main([*args, "--json"]) == 1
    assert json.loads(capsys.readouterr().out)["adminState"] == "pending"
    with monkeypatch.context() as no_tty:
        no_tty.setattr(sys, "stdin", io.StringIO())
        assert startup.main(args) == 1
        assert "admin-init" in capsys.readouterr().err
    path = tmp_path / "one-time.json"
    path.write_text(json.dumps(dict(username="owner", display_name=PRIVATE, password="short")), "utf-8")
    path.chmod(0o600)
    monkeypatch.setenv("FIRST_ADMIN_FILE", str(path))
    assert startup.main(args) == 1
    human = capsys.readouterr().err
    assert "太短" in human and "admin-init" in human
    assert startup.main([*args, "--json"]) == 1
    machine = capsys.readouterr()
    report = json.loads(machine.out)
    assert report["code"] == "admin" and report["adminState"] == "blocked"
    assert not machine.err and not terminal.getvalue()
    assert all(value not in human + machine.out for value in (PRIVATE, "short", path.name))


def test_bound_db_inspect_shows_effective_route_only_in_human_output(inspected_database, terminal, capsys):
    from app.startup import main

    assert main(["db-inspect", "local", "--json"]) == 0
    machine = capsys.readouterr()
    assert json.loads(machine.out)["databaseState"] == "validated"
    assert not machine.err and not terminal.getvalue() and "db.invalid" not in machine.out
    assert main(["db-inspect", "local"]) == 0
    assert "连接入口 db.invalid:5442，PostgreSQL 服务端 172.18.0.2:5432" in terminal.getvalue()
    assert PRIVATE not in terminal.getvalue()


@pytest.mark.parametrize(("host", "port", "server", "expected"), [
    ("127.0.0.1", 5442, "127.0.0.1", "连接入口 127.0.0.1:5442，PostgreSQL 服务端 127.0.0.1:5432"),
    ("::1", 5432, "::1", "连接入口 [::1]:5432"),
    ("gateway.invalid", 5432, "2001:db8::1", "连接入口 gateway.invalid:5432，PostgreSQL 服务端 [2001:db8::1]:5432"),
])
def test_confirm_target_shows_both_ends_without_changing_binding(terminal, monkeypatch, host, port, server, expected):
    from app.framework.db.target import confirm_target

    monkeypatch.setenv("PROJECT_ID", "sample")
    monkeypatch.setenv("APP_ENV", "local")
    route = dict(host=host, port=port, server_addr=server, server_port=5432, database_oid=123)
    row = SimpleNamespace(**route, database_name="fixture", login=PRIVATE)
    binding = confirm_target(SimpleNamespace(server=row, route=route.copy(), instance_id=None), ["agent_app"])
    lines = terminal.getvalue().splitlines()
    assert expected in lines and all(word in terminal.getvalue() for word in ("sample", "local", "fixture", "123", "yes"))
    assert PRIVATE not in terminal.getvalue()
    assert binding["approved_routes"] == [route] and binding["instance_id"] == f"{server}:5432"


@pytest.mark.parametrize("action", ["db-inspect", "db-validate", "db-prepare", "db-migrate", "admin-init"])
def test_invalid_short_action_is_offline(action, tmp_path, monkeypatch, capsys):
    from app import startup
    from app.framework.config.settings import bind_environment

    monkeypatch.setattr(startup, "installation", lambda: None)
    monkeypatch.setattr(startup, "database_action", lambda *_: pytest.fail("reached database"))
    base = dict(AGENT_LIGHT_ENABLED="true", AGENT_AUTH_MODE="required", AGENT_API_PREFIX="/api/agent",
                AGENT_ID="assistant", AUTH_WEB_ORIGINS="https://example.invalid", PROJECT_ID="sample",
                DATABASE_TARGET_FILE=str(tmp_path / "target.json"),
                DATABASE_TYPE="postgresql", DATABASE_HOST="db.invalid", DATABASE_PORT="5432",
                DATABASE_USERNAME="app", DATABASE_PASSWORD=PRIVATE, DATABASE_NAME="db", DATABASE_SSL_MODE="prefer")
    for environment, invalid, key in [
        ("local", dict(AGENT_LIGHT_ENABLED="1"), "AGENT_LIGHT_ENABLED"),
        ("local", dict(AGENT_BRIDGE_ENABLED="no"), "AGENT_BRIDGE_ENABLED"),
        ("local", dict(AGENT_AUTH_MODE="development"), "AGENT_AUTH_MODE"),
        ("test", dict(AGENT_LIGHT_ENABLED="false", AGENT_AUTH_MODE="development"), "AGENT_AUTH_MODE"),
        ("production", dict(AGENT_AUTH_MODE="development"), "AGENT_AUTH_MODE"),
        ("local", dict(AUTH_WEB_ORIGINS="invalid"), "AUTH_WEB_ORIGINS"),
        ("local", dict(AUTH_LOGIN_MODE="xinjing", XJ_ENTRY_ENABLED="true", XJ_FIRST_VISIT="pending"), "XJ_KID"),
    ]:
        # Apply overrides after selection, even when they equal another environment's defaults.
        with patch.dict(os.environ, APP_ENV=environment, PYTHON_DOTENV_DISABLED="1", clear=True):
            bind_environment(action=action)
            os.environ.update(base | invalid)
            assert startup.main([action, environment, "--json"]) == 1
            report = json.loads(capsys.readouterr().out)
            assert report["code"] == "config" and report["missing"][0]["key"] == key
            assert not list(tmp_path.iterdir())


def test_offline_check_rejects_wrong_project(tmp_path):
    target = tmp_path / "target.json"
    route = dict(host="db.invalid", port=5432, server_addr="127.0.0.1", server_port=5432, database_oid=123)
    target.write_text(json.dumps(dict(format=1, project_id="other", environment="local", instance_id="sample",
                                      database_name="db", dedicated=True, approved_routes=[route],
                                      domains=["agentscope", "agent_app"])))
    code, result = invoke("check", "local", PROJECT_ID="sample", DATABASE_TARGET_FILE=str(target),
                          DATABASE_TYPE="postgresql", DATABASE_HOST="db.invalid", DATABASE_PORT="5432",
                DATABASE_USERNAME="app", DATABASE_PASSWORD=PRIVATE, DATABASE_NAME="db", DATABASE_SSL_MODE="prefer")
    assert code == 1 and result["code"] == "target"


def test_redacted_stage_and_pending(monkeypatch, capsys):
    from app import startup
    from app.framework.db.errors import DatabaseStartupError, database_stage

    def fail(*_):
        with database_stage("reports from reports_01 to reports_02"):
            problem = RuntimeError(PRIVATE)
            problem.sqlstate = "42501"
            raise problem

    with pytest.raises(DatabaseStartupError) as caught:
        fail()
    assert PRIVATE not in str(caught.value)
    assert caught.value.code == "permission"
    assert "reports_01" in caught.value.diagnostic and "reports_02" in caught.value.diagnostic

    with pytest.raises(DatabaseStartupError) as wrapped:
        with database_stage("migration and runtime validation"), database_stage("reports from one to two"):
            raise DatabaseStartupError(PRIVATE)
    assert wrapped.value.diagnostic == "reports from one to two"

    def pending(action, env, report, interactive):
        report.update(status="pending", next="admin-init")

    monkeypatch.setattr(startup, "execute", pending)
    assert startup.main(["db-validate", "local"]) == 0
    capture = capsys.readouterr()
    assert not capture.err and "admin-init" in capture.out


@pytest.mark.parametrize("action", ["db-inspect", "db-prepare"])
@pytest.mark.parametrize("wrapped", [False, True])
def test_certificate_failure_blocks_target_without_migration(action, wrapped, tmp_path, monkeypatch, capsys):
    from unittest.mock import AsyncMock, MagicMock

    from certifi import where
    from sqlalchemy.exc import DBAPIError

    from app import startup
    from app.framework.db import startup as database

    for key, value in dict(APP_ENV="local", DATABASE_TYPE="postgresql", DATABASE_MIGRATION_MODE="validate",
                           DATABASE_TARGET_FILE=str(tmp_path / "target.json"), PROJECT_ID="sample",
                           DATABASE_HOST="db.invalid", DATABASE_PORT="5432", DATABASE_USERNAME="runner",
                           DATABASE_PASSWORD=PRIVATE, DATABASE_NAME="fixture", DATABASE_SSL_MODE="verify-full",
                           DATABASE_SSL_ROOT_CERT=where()).items():
        monkeypatch.setenv(key, value)
    monkeypatch.setattr(startup, "installation", lambda: None)
    engine = MagicMock(dispose=AsyncMock())
    failure = ssl.SSLCertVerificationError(1, f"{PRIVATE}/ca.pem")
    engine.connect.side_effect = DBAPIError(None, None, failure) if wrapped else failure
    monkeypatch.setattr(database, "create_engine", lambda url: engine)
    assert startup.main([action, "local", "--json"]) == 1
    capture = capsys.readouterr()
    assert not capture.err and PRIVATE not in capture.out
    report = json.loads(capture.out)
    assert report["protocol"] == 1 and report["code"] == "target" and report["status"] == "blocked"
    assert report["databaseState"] == "blocked" and report["next"] == ""
    item, = report["missing"]
    assert item["key"] == "database" and "read-only database inspection" in item["reason"]
    assert all(token in item["remedy"] for token in ("证书", "主机名", "DATABASE_SSL_ROOT_CERT"))
    assert "db-migrate" not in capture.out and not list(tmp_path.iterdir())
    engine.dispose.assert_awaited_once()


@pytest.mark.parametrize(("error", "code"), [
    (ConnectionRefusedError(PRIVATE), "target"),
    (PermissionError(PRIVATE), "permission"),
    (ssl.SSLError(PRIVATE), "history"),
    (RuntimeError("SSLCertVerificationError " + PRIVATE), "history"),
])
def test_database_stage_preserves_other_error_classes(error, code):
    from app.framework.db.errors import DatabaseStartupError, database_stage

    with pytest.raises(DatabaseStartupError) as caught:
        with database_stage("migration and runtime validation"):
            raise error
    assert caught.value.code == code and PRIVATE not in str(caught.value)


def test_installation_preserves_dependency_key(monkeypatch, capsys):
    from app import startup

    def missing_revision():
        raise startup.Blocked("agentscope", code="dependency")

    monkeypatch.setattr(startup, "installation", missing_revision)
    assert startup.main(["db-migrate", "local", "--json"]) == 1
    result = json.loads(capsys.readouterr().out)
    assert result["code"] == "dependency" and result["missing"][0]["key"] == "agentscope"


def test_incompatible_template_reports_protocol_error(tmp_path):
    import shutil
    for name in ("app/startup.py", "app/framework/config/startup.py", "app/framework/config/environment.py",
                 "app/framework/config/startup_contract.py", "app/framework/config/startup.schema.json",
                 "app/framework/config/paths.py"):
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / name, path)
    (tmp_path / "startup.json").write_text(json.dumps({"schema_version": 1, "private": PRIVATE}))
    result = subprocess.run([sys.executable, "-E", "-B", "-m", "app.startup", "check", "local", "--json"],
                            cwd=tmp_path, capture_output=True, timeout=20)
    assert result.returncode == 2 and not result.stderr
    assert json.loads(result.stdout)["code"] == "protocol" and PRIVATE.encode() not in result.stdout


def formal_environment(tmp_path):
    env = {k: v for k, v in os.environ.items() if k.upper() in {"PATH", "SYSTEMROOT", "TEMP", "TMP"}}
    values = dict(AGENT_WORKSPACE_DIR=str(tmp_path), PROJECT_ID="sample", AGENT_LIGHT_ENABLED="true",
                  AGENT_AUTH_MODE="required", AGENT_API_PREFIX="/api/agent", AGENT_ID="sample-agent",
                  AUTH_LOGIN_MODE="local", AUTH_WEB_ORIGINS="https://fixture.invalid", AUTH_COOKIE_PATH="/tools/api",
                  DATABASE_TYPE="postgresql", DATABASE_HOST="db.invalid", DATABASE_PORT="5432",
                  DATABASE_USERNAME="example", DATABASE_PASSWORD=PRIVATE, DATABASE_NAME="fixture",
                  DATABASE_SSL_MODE="require", DATABASE_TARGET_FILE=str(tmp_path / "production.json"),
                  OPENAI_BASE_URL="https://model.invalid", OPENAI_MODEL="fixture", OPENAI_API_KEY=PRIVATE)
    return env, values


def test_production_process_or_external_file_offline(tmp_path):
    from app.framework.config.startup_contract import assignment

    env, values = formal_environment(tmp_path)
    private = tmp_path / "provided.env"
    private.write_text("\n".join(assignment(k, v) for k, v in values.items()), "utf-8")
    for extra, expected in [(values, 0), (dict(APP_ENV_FILE=str(private)), 0),
                            (dict(APP_ENV_FILE=str(tmp_path / "missing")), 1)]:
        run = subprocess.run([sys.executable, "-E", "-B", "-m", "app.startup", "check", "production", "--json"],
                             env=env | extra, cwd=ROOT, capture_output=True, timeout=90)
        assert PRIVATE.encode() not in run.stdout + run.stderr
        result = json.loads(run.stdout)
        assert run.returncode == expected, result
        assert result["databaseState"] == "unverified"
        if expected:
            assert result["missing"][0]["key"] == "APP_ENV_FILE"
    assert list(tmp_path.iterdir()) == [private]


@pytest.mark.parametrize("invalid", ["actions", "PUBLIC_PATH", "TOKEN_SECRET", "derive", "generate"])
def test_reject_incompatible_declared_inputs(tmp_path, invalid):
    data = json.loads((ROOT / "startup.json").read_bytes())
    fields = {item["key"]: item for item in data["inputs"]}
    if invalid == "actions":
        data["actions"].remove("stop")
    elif invalid == "derive":
        del fields["PROJECT_ID"]["derive"]
    elif invalid == "generate":
        del fields["AGENT_BRIDGE_TOKEN"]["generate"]
    else:
        field = dict(fields["AGENT_BRIDGE_TOKEN"], key=invalid)
        del field["generate"]
        data["business_inputs"].append(field)
    (tmp_path / "startup.json").write_text(json.dumps(data))
    (tmp_path / ".env.example").write_bytes((ROOT / ".env.example").read_bytes())
    with pytest.raises(ValueError, match="startup.json"):
        read_example(tmp_path)


@pytest.mark.parametrize("key", ["AUTH_LOGIN_MODE", "AUTH_COOKIE_PATH", "AGENT_WORKSPACE_DIR",
                                 "OPENAI_BASE_URL", "DATABASE_PORT", "APP_ENV_FILE"])
def test_cold_production_preflight_reports_only_declared_keys(tmp_path, key):
    env, values = formal_environment(tmp_path)
    if key in {"DATABASE_PORT", "OPENAI_BASE_URL", "APP_ENV_FILE"}:
        values[key] = PRIVATE
    else:
        del values[key]
    for module, *args in (("app.startup", "check", "production", "--json"), ("app.serve", "--check")):
        run = subprocess.run([sys.executable, "-E", "-B", "-X", "utf8", "-m", module, *args],
                             env=env | values | {"APP_ENV": "production"}, cwd=ROOT, capture_output=True, timeout=90)
        assert PRIVATE.encode() not in run.stdout + run.stderr
        assert run.returncode != 0
        if module == "app.startup":
            assert json.loads(run.stdout)["missing"][0]["key"] == key
        else:
            assert key.encode() in run.stderr and b"Traceback" not in run.stderr


@pytest.mark.parametrize("key", ["AUTH_LOGIN_MODE", "AUTH_COOKIE_PATH"])
def test_test_environment_requires_explicit_light_login(tmp_path, key):
    env, values = formal_environment(tmp_path)
    del values[key]
    for model_key in ("OPENAI_MODEL", "OPENAI_API_KEY", "OPENAI_BASE_URL"):
        values.pop(model_key)
    run = subprocess.run([sys.executable, "-E", "-B", "-m", "app.startup", "check", "test", "--json"],
                         env=env | values, cwd=ROOT, capture_output=True, timeout=90)
    assert run.returncode == 1 and json.loads(run.stdout)["missing"][0]["key"] == key


@pytest.mark.parametrize("value", ["0.25", "0", "-1", "abc"])
def test_check_validates_recheck_seconds(value):
    status, report = invoke("check", "local", AGENT_ACCESS_RECHECK_SECONDS=value)
    if value == "0.25":
        assert status == 0 and report["status"] == "ok"
    else:
        assert status == 1 and report["missing"][0]["key"] == "AGENT_ACCESS_RECHECK_SECONDS"
        assert all(value not in text for text in report["missing"][0].values())


def test_bridge_prefix_is_rejected_across_entry_points(monkeypatch):
    from app import bootstrap

    values = dict(AGENT_AUTH_MODE="required", AGENT_BRIDGE_ENABLED="true", AGENT_API_PREFIX="/custom")
    status, report = invoke("check", "local", **values)
    assert status == 1 and report["missing"][0]["key"] == "AGENT_API_PREFIX"
    for key, value in values.items():
        monkeypatch.setenv(key, value)
    for entry in (bootstrap.check_application, bootstrap.create_app):
        with pytest.raises(ValueError, match="AGENT_API_PREFIX"):
            entry()
    listener = subprocess.run([sys.executable, "-B", "-S", "-m", "scripts.listener"], capture_output=True)
    assert listener.returncode and b"AGENT_API_PREFIX" in listener.stderr and b"/custom" not in listener.stderr


def test_short_actions_keep_their_scope_during_web_composition(monkeypatch, capsys):
    from app import bootstrap, startup
    from app.framework.config.environment import INPUTS

    monkeypatch.setattr(startup, "installation", lambda: None)
    monkeypatch.setenv("APP_ENV", "local")
    monkeypatch.setenv("DATABASE_TYPE", "sqlite")
    for action, key in (("start", "START_ONLY"), ("db-migrate", "MIGRATION_ONLY")):
        monkeypatch.setitem(INPUTS, key, dict(INPUTS["PROJECT_ID"], key=key, business=True, defaults={},
                                             when={"action": [action]}))
    for action in ("check", "db-inspect"):
        assert startup.main([action, "local", "--json"]) == 0
        assert json.loads(capsys.readouterr().out)["status"] == "ok"
    assert startup.main(["db-migrate", "local", "--json"]) == 1
    assert json.loads(capsys.readouterr().out)["missing"][0]["key"] == "MIGRATION_ONLY"
    with pytest.raises(ValueError, match="START_ONLY"):
        bootstrap.create_app()
