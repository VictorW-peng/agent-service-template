"""Opt-in disposable PostgreSQL fixtures. Never use the application's own connection."""
import asyncio
import json
import os
from pathlib import Path

import pytest
from sqlalchemy.engine import URL
from sqlalchemy import text

from app.framework.db.connection import create_engine

pytestmark = pytest.mark.skipif(not os.getenv("AGENT_STARTUP_TEST_DB"), reason="needs isolated startup fixture")


def url_for(record):
    return URL.create("postgresql+asyncpg", record["username"], record["password"],
                      record["host"], int(record["port"]), record["database"], query={"ssl": record["ssl_mode"]})


@pytest.fixture
def fixture_db(monkeypatch, tmp_path):
    record = json.loads(Path(os.environ["AGENT_STARTUP_TEST_DB"]).read_text("utf-8"))
    if record["host"] != "127.0.0.1" or not Path(os.environ["AGENT_STARTUP_TEST_DB"]).stem.startswith("agt_"):
        pytest.fail("Use a dedicated disposable agent fixture")
    if Path(os.environ["AGENT_STARTUP_TEST_DB"]).stem != record["database"]:
        pytest.fail("Wrong fixture")
    for key in ("username", "password", "host", "port", "ssl_mode"):
        monkeypatch.setenv("DATABASE_" + key.upper(), str(record[key]))
    monkeypatch.setenv("DATABASE_NAME", record["database"])
    monkeypatch.setenv("DATABASE_TYPE", "postgresql")
    monkeypatch.setenv("DATABASE_MIGRATION_MODE", "auto")
    monkeypatch.setenv("PROJECT_ID", "agent-fixture")
    monkeypatch.setenv("DATABASE_TARGET_FILE", str(tmp_path / "target.json"))
    monkeypatch.setenv("APP_ENV", "local")
    monkeypatch.setenv("AGENT_AUTH_MODE", "development")
    return record


def command(capsys, phase, environment="local"):
    from app.startup import main
    code = main([phase, environment, "--json"])
    captured = capsys.readouterr()
    assert not captured.err
    report = json.loads(captured.out)
    assert report["phase"] == phase
    return code, report


def test_empty_database_is_never_claimed_by_inspection(fixture_db, capsys):
    code, report = command(capsys, "db-inspect")
    assert code == 0 and report["databaseState"] == "empty" and report["status"] == "pending", report
    assert command(capsys, "db-validate")[0] == 1
    assert not Path(os.environ["DATABASE_TARGET_FILE"]).exists()

    async def confirm():
        engine = create_engine(url_for(fixture_db))
        try:
            async with engine.connect() as conn:
                assert not await conn.scalar(text("select to_regnamespace('project_meta')"))
        finally:
            await engine.dispose()

    asyncio.run(confirm())


def test_no_adoption_of_unregistered_objects(fixture_db):
    from app.framework.agentscope.schema import sdk_schema
    from app.framework.db.errors import DatabaseStartupError
    from app.framework.db.inspection import inspect_database, plans

    async def confirm():
        engine = create_engine(url_for(fixture_db))
        selected = {p.schema: p for p in plans(sdk_schema(), ())}
        try:
            async with engine.connect() as conn:
                for statement in ["CREATE TABLE public.legacy(id integer)", "CREATE VIEW public.untracked AS SELECT 1 AS n",
                                  "CREATE SCHEMA foreign_service", "CREATE TYPE public.extra AS ENUM ('old')",
                                  "CREATE SEQUENCE public.orphan", "CREATE SCHEMA agent_app"]:
                    tx = await conn.begin()
                    await conn.execute(text(statement))
                    if statement.endswith("agent_app"):
                        await conn.execute(text("CREATE TABLE agent_app.alembic_version(version_num varchar(32))"))
                    with pytest.raises(DatabaseStartupError, match="Unregistered"):
                        await inspect_database(conn, None, selected, ())
                    assert not await conn.scalar(text("select to_regnamespace('project_meta')"))
                    await tx.rollback()
        finally:
            await engine.dispose()

    asyncio.run(confirm())


def approve(record, environment="local", *, light=True):
    target = dict(format=1, project_id="agent-fixture", environment=environment, instance_id="loopback-test",
                  database_name=record["database"], dedicated=True,
                  domains=["agentscope", "agent_app"] + (["light_app"] if light else []),
                  approved_routes=[dict(host=record["host"], port=record["port"], server_addr=record["server_addr"],
                                        server_port=record["server_port"], database_oid=record["database_oid"])])
    path = Path(os.environ["DATABASE_TARGET_FILE"])
    path.write_text(json.dumps(target), "utf-8")
    return path


def light_env(monkeypatch):
    for key, value in dict(AGENT_LIGHT_ENABLED="true", AGENT_ID="fixture-agent", AGENT_AUTH_MODE="required",
                          AGENT_API_PREFIX="/api/agent", AUTH_WEB_ORIGINS="https://fixture.invalid",
                          AUTH_LOGIN_MODE="local", AUTH_COOKIE_PATH="/api").items():
        monkeypatch.setenv(key, value)


def test_migration_and_readonly_revalidation(fixture_db, monkeypatch, capsys):
    light_env(monkeypatch)
    target = approve(fixture_db)
    code, report = command(capsys, "db-migrate")
    assert code == 0 and report["databaseState"] == "migrated", report
    bound = json.loads(target.read_text())
    assert bound["database_id"]
    assert command(capsys, "db-migrate")[1]["databaseState"] == "validated"
    assert command(capsys, "db-validate")[1]["databaseState"] == "validated"
    assert json.loads(target.read_text()) == bound
    monkeypatch.setenv("DATABASE_MIGRATION_MODE", "disabled")
    code, external = command(capsys, "db-prepare")
    assert code == 0 and external["databaseState"] == "external" and "database" not in external["verified"]

    async def validate():
        engine = create_engine(url_for(fixture_db))
        try:
            async with engine.connect() as conn:
                assert await conn.scalar(text("select count(*) from light_app.member")) == 0
                assert await conn.scalar(text("select last_value from light_app.member_id_seq")) == 2
                assert await conn.scalar(text("select count(*) from project_meta.revision_stream")) == 3
        finally:
            await engine.dispose()
    asyncio.run(validate())


def migration_input(monkeypatch, record):
    from app.framework.db import target

    # Resolve the already provisioned fixture in memory. Never serialise either password.
    read = target.read_private
    def controlled(path, **options):
        if path == "fixture-control":
            return {**record["migration"], "driver": "postgresql+asyncpg", "host": record["host"],
                    "port": record["port"], "database": record["database"], "ssl": "disable"}
        return read(path, **options)
    monkeypatch.setattr(target, "read_private", controlled)
    monkeypatch.setenv("DATABASE_MIGRATION_CREDENTIAL_FILE", "fixture-control")


@pytest.mark.parametrize("origin", ["empty", "0009_tool_confirmation", "0010_embedded_mcp_service"])
def test_thinking_startup_paths(fixture_db, monkeypatch, capsys, tmp_path, origin):
    from dataclasses import replace
    from fastapi.testclient import TestClient
    from app.bootstrap import create_app
    from app.framework.agentscope.schema import sdk_schema
    from app.framework.db.inspection import plans
    from app.framework.db.store import Store
    from app.framework.db.upgrade import migrate
    from app.framework.runtime.sessions import Sessions
    from support.store_fixture import development_store

    target = approve(fixture_db, light=False)
    url = url_for(fixture_db, "runtime")
    monkeypatch.setenv("POSTGRESQL_DATABASE_URL", url.render_as_string(hide_password=False))
    monkeypatch.setenv("AGENT_WORKSPACE_DIR", str(tmp_path))
    monkeypatch.setenv("DATABASE_MIGRATION_MODE", "validate")

    async def establish():
        sdk = sdk_schema()
        selected = {p.schema: p for p in plans(sdk, None)}
        plan = selected["agent_app"]
        selected["agent_app"] = replace(plan, head=origin, structure=plan.at(origin))
        engine = create_engine(url)
        try:
            await migrate(engine, sdk, None, selected, json.loads(target.read_text()))
            owner = development_store(Store(engine, "upgrade-history"))
            ids = await owner.accept("preserved question")
            await owner.finish(ids["run_id"], "interrupted")
            return ids["run_id"]
        finally:
            await engine.dispose()

    with monkeypatch.context() as control:
        migration_input(control, fixture_db)
        rid = asyncio.run(establish()) if origin != "empty" else None
        code, result = command(capsys, "db-migrate")
        assert code == 0 and result["databaseState"] == "migrated", result
        assert command(capsys, "db-migrate")[1]["databaseState"] == "validated"
    assert command(capsys, "db-validate")[1]["databaseState"] == "validated"
    for _ in range(2):
        with TestClient(create_app()) as client:
            assert client.get("/api/health").json()["status"] == "ok"
            if rid:
                store = development_store(Store(client.app.state.runs.store.engine, "upgrade-history"))
                assert client.portal.call(Sessions(store).run, rid)["input"] == "preserved question"


def test_production_separate_roles(fixture_db, monkeypatch, capsys):
    light_env(monkeypatch)
    record = fixture_db
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.setenv("POSTGRESQL_DATABASE_URL", url_for(record, "runtime").render_as_string(hide_password=False))
    target = approve(record, "production")
    assert command(capsys, "db-validate", "production")[0] == 1
    assert command(capsys, "db-migrate", "production")[0] == 1
    with monkeypatch.context() as control:
        migration_input(control, record)
        code, result = command(capsys, "db-migrate", "production")
        assert code == 0 and result["databaseState"] == "migrated", result
    assert json.loads(target.read_text())["database_id"]
    assert command(capsys, "db-validate", "production")[1]["databaseState"] == "validated"

    async def verify_privileges():
        from sqlalchemy.exc import DBAPIError
        engine = create_engine(url_for(record, "runtime"))
        try:
            async with engine.connect() as conn:
                for sql in ("CREATE TABLE agent_app.fake(x int)", "UPDATE project_meta.revision_stream SET state='ready'",
                            "DELETE FROM agent_app.alembic_version", "DELETE FROM light_app.application_audit",
                            "SELECT * FROM light_app.application_audit", "ALTER TABLE agent_app.t_run ADD COLUMN fake int",
                            "SELECT setval('light_app.member_id_seq', 3)"):
                    with pytest.raises(DBAPIError) as failure:
                        await conn.execute(text(sql))
                    assert failure.value.orig.sqlstate == "42501"
                    await conn.rollback()
                assert await conn.scalar(text("SELECT count(*) FROM light_app.member")) == 0
        finally:
            await engine.dispose()
    asyncio.run(verify_privileges())

    async def change_grant(statement):
        engine = create_engine(url_for(record, "migration"))
        try:
            role = engine.dialect.identifier_preparer.quote_identifier(record["runtime"]["username"])
            async with engine.begin() as conn:
                await conn.exec_driver_sql(f"{statement} {role}")
        finally:
            await engine.dispose()

    for remove, restore in [
        ("REVOKE USAGE ON SEQUENCE agent_app.t_thinking_part_id_seq FROM",
         "GRANT USAGE ON SEQUENCE agent_app.t_thinking_part_id_seq TO"),
        ("GRANT UPDATE ON agent_app.t_thinking_part TO", "REVOKE UPDATE ON agent_app.t_thinking_part FROM"),
    ]:
        asyncio.run(change_grant(remove))
        try:
            assert command(capsys, "db-validate", "production")[0] == 1
        finally:
            asyncio.run(change_grant(restore))
        assert command(capsys, "db-validate", "production")[0] == 0


@pytest.mark.parametrize("with_peer", [False, True], ids=["alias", "same-name-peer"])
def test_route_proof_with_peer_and_loopback_alias(fixture_db, with_peer):
    from app.framework.db.errors import DatabaseStartupError
    from app.framework.db.locks import same_database
    from app.framework.db.target import endpoint

    records = [fixture_db]
    if with_peer:
        source = Path(os.environ["AGENT_STARTUP_TEST_DB"])
        peer_path = source.parent / "peer" / source.name
        if not peer_path.is_file():
            pytest.skip("Requires a separately approved same-name peer")
        peer = json.loads(peer_path.read_text())
        assert peer["host"] == "127.0.0.1" and peer["database"] == fixture_db["database"]
        assert peer["port"] != fixture_db["port"]
        records.append(peer)

    async def exercise():
        async def relay(reader, writer):
            try:
                while data := await reader.read(65536):
                    writer.write(data)
                    await writer.drain()
            finally:
                writer.close()
                await writer.wait_closed()

        async def forward(client, response):
            remote, request = await asyncio.open_connection(fixture_db["host"], fixture_db["port"])
            await asyncio.gather(relay(client, request), relay(remote, response))

        async with await asyncio.start_server(forward, "127.0.0.1", 0) as proxy:
            alias = dict(fixture_db, port=proxy.sockets[0].getsockname()[1])
            engines = [create_engine(url_for(record)) for record in [*records, alias]]
            try:
                async with engines[0].connect() as writer, engines[-1].connect() as reader:
                    primary, route = await endpoint(writer, None)
                    same, alias_route = await endpoint(reader, None)
                    assert alias_route != route
                    if with_peer:
                        async with engines[1].connect() as other:
                            secondary, _ = await endpoint(other, None)
                            with pytest.raises(DatabaseStartupError):
                                await same_database(writer, other, primary, secondary)
                            assert not await other.scalar(text(
                                "SELECT EXISTS(SELECT FROM pg_locks WHERE locktype='advisory' AND pid=pg_backend_pid())"))
                    await same_database(writer, reader, primary, same)
                    for connection in (writer, reader):
                        assert not await connection.scalar(text("""
                            SELECT EXISTS(SELECT FROM pg_locks WHERE locktype='advisory' AND pid=pg_backend_pid())
                        """))
            finally:
                for engine in engines:
                    await engine.dispose()

    asyncio.run(exercise())


def test_incremental_concurrent_recovery(fixture_db, monkeypatch, tmp_path):
    from dataclasses import replace
    from unittest.mock import patch

    from app.business.light import schema
    from app.framework.agentscope.schema import sdk_schema
    from app.framework.db.errors import DatabaseStartupError
    from app.framework.db.inspection import plans, inspect_database
    from app.framework.db.upgrade import migrate

    path = approve(fixture_db)
    target = json.loads(path.read_text())
    sdk = sdk_schema()
    selected = {p.schema: p for p in plans(sdk, schema)}
    previous = {"agentscope": "0004_sops", "agent_app": "0009_tool_confirmation", "light_app": "light_0002"}
    old = {name: replace(plan, head=previous[name], structure=plan.at(previous[name]))
           for name, plan in selected.items()}

    async def exercise():
        engine = create_engine(url_for(fixture_db))
        try:
            with patch("app.framework.db.upgrade._apply", side_effect=RuntimeError("interrupted")):
                with pytest.raises(DatabaseStartupError):
                    await migrate(engine, sdk, schema, old, target)
            async with engine.connect() as conn:
                assert not await conn.scalar(text("select to_regnamespace('project_meta')"))
            with patch("app.framework.db.upgrade.save_binding", side_effect=OSError("interrupted")):
                with pytest.raises(DatabaseStartupError):
                    await migrate(engine, sdk, schema, old, target)
            assert json.loads(path.read_text()) == target
            result = await migrate(engine, sdk, schema, old, target)
            assert result.state == "validated"
            bound = json.loads(path.read_text())
            assert result.database_id == bound["database_id"]
            async with engine.begin() as conn:
                await conn.execute(text("ALTER SEQUENCE light_app.member_id_seq RESTART WITH 40"))
            results = await asyncio.gather(*(migrate(engine, sdk, schema, selected, bound) for _ in range(2)))
            assert sorted(item.state for item in results) == ["migrated", "validated"]
            assert {item.database_id for item in results} == {result.database_id}
            async with engine.connect() as conn:
                assert await conn.scalar(text("SELECT last_value FROM light_app.member_id_seq")) == 40
                await conn.rollback()
                for statement in [
                    "DROP TABLE light_app.alembic_version",
                    "INSERT INTO light_app.alembic_version VALUES ('future')",
                    "UPDATE light_app.alembic_version SET version_num='unknown'",
                    "UPDATE project_meta.revision_stream SET requires_framework='[]'",
                    "UPDATE project_meta.managed_domain SET application_role='unexpected'",
                    "DELETE FROM project_meta.managed_object WHERE kind='index'",
                    "ALTER TABLE agent_app.t_run ADD COLUMN unexpected integer",
                    "CREATE VIEW public.foreign_view AS SELECT 1 AS a",
                    "ALTER TABLE project_meta.database_owner DROP CONSTRAINT database_owner_singleton_check",
                ]:
                    tx = await conn.begin()
                    await conn.execute(text(statement))
                    with pytest.raises(DatabaseStartupError):
                        await inspect_database(conn, bound, selected, schema)
                    await tx.rollback()
                with pytest.raises(DatabaseStartupError):
                    await inspect_database(conn, dict(bound, database_id="different"), selected, schema)
        finally:
            await engine.dispose()

    asyncio.run(exercise())


def reports_fixture(tmp_path, monkeypatch):
    from sqlalchemy import Column, Integer, MetaData, Table
    from app.framework.db.declarations import BusinessSchema, TableGrant

    monkeypatch.setattr("app.framework.db.declarations.BUSINESS_ROOT", tmp_path)
    versions = tmp_path / "versions"
    versions.mkdir()
    (versions / "reports.py").write_text("""
from alembic import op
revision = "reports_01"
down_revision = None

def upgrade():
    op.execute("CREATE TABLE reports.daily (quantity integer NOT NULL)")
""")
    metadata = MetaData(schema="reports")
    Table("daily", metadata, Column("quantity", Integer, nullable=False))
    reports = BusinessSchema("reports", metadata, versions, {"daily": TableGrant(("SELECT", "INSERT"))},
                             ("0011_native_thinking",))
    history = [
        ["constraint", "alembic_version", "alembic_version_pkc", ["PRIMARY KEY (version_num)", True]],
        ["index", "", "alembic_version_pkc", [
            "CREATE UNIQUE INDEX alembic_version_pkc ON reports.alembic_version USING btree (version_num)", True, True]],
        ["table", "", "alembic_version", ["r", "p", False, False, [
            ["version_num", "character varying(32)", True, "", "", None, '"default"']]]],
        ["table", "", "daily", ["r", "p", False, False, [["quantity", "integer", True, "", "", None, "-"]]]],
    ]
    (tmp_path / "structure.json").write_text(json.dumps({"reports": {"reports_01": history}}))
    return reports


def test_first_claim_and_extension(fixture_db, tmp_path, monkeypatch):
    from app.business.light import schema
    from app.framework.agentscope.schema import sdk_schema
    from app.framework.db.inspection import plans
    from app.framework.db.upgrade import migrate

    path = approve(fixture_db)
    target = json.loads(path.read_text())
    sdk = sdk_schema()
    selected = {p.schema: p for p in plans(sdk, schema)}
    reports = reports_fixture(tmp_path, monkeypatch)

    async def exercise():
        engine = create_engine(url_for(fixture_db))
        try:
            results = await asyncio.gather(*(migrate(engine, sdk, schema, selected, target) for _ in range(2)))
            assert len({r.database_id for r in results}) == 1
            assert sorted(r.state for r in results) == ["migrated", "validated"]
            approved = json.loads(path.read_text())
            approved["domains"].append("reports")
            path.write_text(json.dumps(approved))
            combined = (schema, reports)
            actual = {p.schema: p for p in plans(sdk, combined)}
            result = await migrate(engine, sdk, combined, actual, approved)
            assert result.current["reports"] == "reports_01"
            assert results[0].current.items() <= result.current.items()
            async with engine.connect() as conn:
                await conn.execute(text("INSERT INTO reports.daily VALUES (42)"))
                assert await conn.scalar(text("SELECT quantity FROM reports.daily")) == 42
        finally:
            await engine.dispose()

    asyncio.run(exercise())


def test_light_prepare_and_recovery(fixture_db, monkeypatch, capsys, tmp_path):
    import secrets

    light_env(monkeypatch)
    target = approve(fixture_db)
    code, result = command(capsys, "prepare")
    assert code == 1 and result["code"] == "admin" and result["adminState"] == "pending", result
    assert json.loads(target.read_text())["database_id"]
    assert command(capsys, "db-validate")[1]["adminState"] == "pending"
    file = tmp_path / "one-time.json"
    credentials = {"username": "founder", "display_name": "项目首管", "password": secrets.token_urlsafe(24)}
    file.write_text(json.dumps(credentials), encoding="utf-8")
    file.chmod(0o600)
    monkeypatch.setenv("FIRST_ADMIN_FILE", str(file))
    code, result = command(capsys, "admin-init")
    assert code == 0 and result["adminState"] == "ready", result
    file.unlink()
    assert command(capsys, "admin-init")[1]["adminState"] == "ready"
    monkeypatch.delenv("FIRST_ADMIN_FILE")
    assert command(capsys, "prepare")[0] == 0

    async def verify():
        engine = create_engine(url_for(fixture_db))
        try:
            async with engine.connect() as conn:
                assert await conn.scalar(text("SELECT count(*) FROM light_app.member")) == 1
                assert await conn.scalar(text("SELECT member_id FROM light_app.member_role WHERE role_id=1")) == 1
                assert await conn.scalar(text("SELECT count(*) FROM light_app.application_audit")) == 1
        finally:
            await engine.dispose()
    asyncio.run(verify())


def test_actual_login_and_history_without_model(fixture_db, monkeypatch, tmp_path, capsys):
    import secrets
    from fastapi.testclient import TestClient
    from app.main import create_app

    light_env(monkeypatch)
    approve(fixture_db)
    monkeypatch.setenv("AGENT_WORKSPACE_DIR", str(tmp_path))
    password = secrets.token_urlsafe(16)
    with monkeypatch.context() as control:
        control.setattr("app.startup.collect_admin", lambda _, *, interactive: {
            "username": "owner", "display_name": "管理员", "password": password})
        assert command(capsys, "prepare")[0] == 0
    with TestClient(create_app(), base_url="https://fixture.invalid") as client:
        response = client.post("/api/auth/login", json={"username": "owner", "password": password})
        assert response.status_code == 200
        headers = {"Authorization": "Bearer " + response.json()["access_token"]}
        assert client.get("/api/admin/members", headers=headers).status_code == 200
        assert client.get("/api/business/example", headers=headers).status_code == 200
        assert client.get("/api/agent/app", headers=headers).json()["model_configured"] is False
        denied = client.post("/api/agent/runs", json={"input": "question"}, headers=headers)
        assert denied.status_code == 503 and denied.json()["code"] == "model_not_configured"
        assert client.get("/api/agent/sessions", headers=headers).json() == []


def test_xinjing_only_admin_concurrency(fixture_db, monkeypatch, capsys, tmp_path):
    import secrets
    from unittest.mock import patch
    from cryptography.hazmat.primitives.asymmetric import rsa
    from fastapi.testclient import TestClient
    from business.test_xinjing_composition import write_public
    from business.test_xinjing_light import ticket
    from app.bootstrap import prepare_administrator, create_app
    from app.business.light import schema

    light_env(monkeypatch)
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    for name, value in dict(APP_ENV="test", AUTH_LOGIN_MODE="xinjing", XJ_ENTRY_ENABLED="true", XJ_FIRST_VISIT="pending",
                            XJ_KID="workshop", XJ_AUDIENCE="workshop", XJ_RESOURCE_CODE="line",
                            XJ_PUBLIC_KEY_FILE=write_public(tmp_path / "entry.pem", key.public_key()),
                            AGENT_WORKSPACE_DIR=str(tmp_path)).items():
        monkeypatch.setenv(name, value)
    approve(fixture_db, "test")
    assert command(capsys, "db-migrate", "test")[0] == 0
    with pytest.raises(RuntimeError), TestClient(create_app()):
        pytest.fail("traffic before account")
    profile = dict(username="founder", display_name="管理员", password=secrets.token_urlsafe(18),
                   xinjing_subject="fixture-subject")

    async def exercise():
        engine = create_engine(url_for(fixture_db))
        try:
            async def open_one():
                return await prepare_administrator(engine, schema, write=True, collect=lambda _: profile)
            with patch("app.business.light.bootstrap_admin.service.Access.record", side_effect=RuntimeError("abort")):
                with pytest.raises(RuntimeError, match="abort"):
                    await open_one()
            assert await asyncio.gather(open_one(), open_one()) == ["ready", "ready"]
            async with engine.connect() as conn:
                assert await conn.scalar(text("SELECT count(*) FROM light_app.member")) == 1
                assert await conn.scalar(text("SELECT count(*) FROM light_app.xinjing_identity")) == 1
                assert await conn.scalar(text("SELECT count(*) FROM light_app.application_audit")) == 1
        finally:
            await engine.dispose()

    asyncio.run(exercise())
    with TestClient(create_app(), base_url="https://fixture.invalid", follow_redirects=False) as client:
        response = client.post("/api/auth/login", json={k: profile[k] for k in ("username", "password")})
        assert response.status_code == 401
        result = client.get("/api/xinjing/entry", params={"xj_token": ticket(key, "fixture-subject")})
        assert result.status_code == 303 and result.headers["location"].endswith("app#xj-entered")
        assert client.get("/api/admin/members").status_code == 200


def test_interactive_approval(fixture_db, monkeypatch, capsys):
    import io
    import sys

    class Terminal(io.StringIO):
        def isatty(self):
            return True

    target = Path(os.environ["DATABASE_TARGET_FILE"])
    monkeypatch.setattr(sys, "__stderr__", Terminal())
    monkeypatch.setattr(sys, "stdin", Terminal("no\nyes\n"))
    assert command(capsys, "prepare")[0] == 1
    assert not target.exists()
    code, report = command(capsys, "prepare")
    assert code == 0 and report["status"] == "ok", report
    bound = json.loads(target.read_text("utf-8"))
    assert bound["database_id"]
    assert bound["instance_id"] == f'{fixture_db["host"]}:{fixture_db["port"]}'
    monkeypatch.setattr(sys, "stdin", io.StringIO())
    assert command(capsys, "prepare")[0] == 0
    assert json.loads(target.read_text("utf-8")) == bound


def test_production_runtime_admission(fixture_db, monkeypatch, capsys):
    import secrets

    from app.framework.agentscope.schema import sdk_schema
    from app.framework.db.startup import managed_database

    light_env(monkeypatch)
    monkeypatch.setenv("APP_ENV", "production")
    approve(fixture_db, "production")
    monkeypatch.delenv("DATABASE_MIGRATION_MODE")
    assert command(capsys, "db-validate", "production")[0] == 1
    assert command(capsys, "db-inspect", "production")[1]["databaseState"] == "empty"
    assert command(capsys, "db-migrate", "production")[0] == 0
    assert command(capsys, "db-validate", "production")[1]["adminState"] == "pending"
    with monkeypatch.context() as control:
        control.setattr("app.startup.collect_admin", lambda _, *, interactive: {
            "username": "owner", "display_name": "项目首管", "password": secrets.token_urlsafe(24)})
        code, state = command(capsys, "admin-init", "production")
        assert code == 0 and state["adminState"] == "ready", state
    from app.bootstrap import application, database_domains

    async def admission():
        async with managed_database(sdk_schema(), database_domains(application), "start") as (_, result):
            assert result.state == "validated"

    asyncio.run(admission())
    monkeypatch.setenv("DATABASE_MIGRATION_MODE", "auto")
    asyncio.run(admission())
    monkeypatch.setenv("DATABASE_MIGRATION_MODE", "disabled")
    assert command(capsys, "db-inspect", "production")[1]["databaseState"] == "external"
    assert command(capsys, "db-validate", "production")[1]["databaseState"] == "validated"
    assert command(capsys, "db-migrate", "production")[0] == 1


def test_disconnected_migration_then_two_prepares(fixture_db, monkeypatch, capsys, tmp_path):
    import secrets
    import subprocess
    import sys

    from app.framework.db import upgrade

    light_env(monkeypatch)
    target = approve(fixture_db)
    initial = target.read_bytes()
    apply = upgrade._apply_plan
    reached = False

    async def disconnect(writer, *args):
        nonlocal reached
        await apply(writer, *args)
        raw = await writer.get_raw_connection()
        reached = True
        raw.driver_connection.terminate()

    with monkeypatch.context() as control:
        control.setattr(upgrade, "_apply_plan", disconnect)
        assert command(capsys, "db-migrate")[0] == 1
        assert reached and target.read_bytes() == initial

    async def verify(empty):
        engine = create_engine(url_for(fixture_db))
        try:
            async with engine.connect() as conn:
                if empty:
                    assert not await conn.scalar(text("SELECT to_regnamespace('project_meta')"))
                    return
                assert await conn.scalar(text("SELECT count(*) FROM light_app.member")) == 1
                assert await conn.scalar(text("SELECT count(*) FROM light_app.application_audit")) == 1
                assert await conn.scalar(text("SELECT count(*) FROM project_meta.revision_stream")) == 3
                identity = await conn.scalar(text("SELECT database_id FROM project_meta.database_owner"))
                assert str(identity) == json.loads(target.read_text())["database_id"]
        finally:
            await engine.dispose()

    asyncio.run(verify(True))
    private = tmp_path / "admin.json"
    private.write_text(json.dumps(dict(username="owner", display_name="首管", password=secrets.token_urlsafe(20))))
    private.chmod(0o600)
    # Each child resolves its own dedicated fixture in memory. Do not pass a URL through the command or parent env.
    script = """
from pathlib import Path
from sqlalchemy.engine import URL
import json, os, sys
from app.startup import main
record = json.loads(Path(os.environ["AGENT_STARTUP_TEST_DB"]).read_text("utf-8"))
os.environ.update({"DATABASE_" + k.upper(): str(record[k]) for k in ("username","password","port","host","ssl_mode")})
os.environ.update(DATABASE_NAME=record["database"], DATABASE_TYPE="postgresql")
sys.exit(main(["prepare","local","--json"]))
"""
    keys = {"SYSTEMROOT", "PATH", "TMP", "TEMP", "APP_ENV", "AGENT_STARTUP_TEST_DB", "PYTHON_DOTENV_DISABLED",
            "PROJECT_ID", "DATABASE_TARGET_FILE", "AGENT_LIGHT_ENABLED", "AGENT_ID", "AGENT_AUTH_MODE",
            "AGENT_API_PREFIX", "AUTH_WEB_ORIGINS"}
    env = {k: v for k, v in os.environ.items() if k.upper() in keys}
    env["FIRST_ADMIN_FILE"] = str(private)
    children = []
    try:
        for _ in range(2):
            children.append(subprocess.Popen([sys.executable, "-B", "-X", "utf8", "-c", script],
                                             env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                             stderr=subprocess.DEVNULL))
        states = []
        for child in children:
            out, _ = child.communicate(timeout=180)
            assert child.returncode == 0
            result = json.loads(out)
            assert result["status"] == "ok" and result["adminState"] == "ready"
            states.append(result["databaseState"])
        assert sorted(states) == ["migrated", "validated"]
    finally:
        for child in children:
            if child.poll() is None:
                child.kill()
                child.wait()
        private.unlink()
    asyncio.run(verify(False))


def test_java_public_append(fixture_db, capsys):
    from app.framework.db.catalog import META, PROTOCOL, definitions
    from app.framework.db.errors import DatabaseStartupError
    from app.framework.db.inspection import inspect_database, plans
    from app.framework.agentscope.schema import sdk_schema

    target = approve(fixture_db, light=False)
    selected = {p.schema: p for p in plans(sdk_schema(), ())}

    async def existing():
        engine = create_engine(url_for(fixture_db))
        try:
            async with engine.begin() as conn:
                await conn.execute(text("CREATE TABLE public.approved_business (id int)"))
                proposal = json.loads(target.read_text())
                with pytest.raises(DatabaseStartupError):
                    await inspect_database(conn, proposal, selected, ())
                raw = await conn.get_raw_connection()
                # All protocol copies use LF.
                sql = (PROTOCOL / "project-meta.sql").read_text("utf-8")
                await raw.driver_connection.execute(sql)
                bodies = dict((await conn.execute(text("""
                    SELECT proname, prosrc FROM pg_proc WHERE pronamespace='project_meta'::regnamespace
                """))).all())
                assert bodies == {name: definition[0]
                                  for (kind, _, name), definition in definitions(META, "2").items()
                                  if kind == "function"}
                await conn.execute(text("""
                    INSERT INTO project_meta.database_owner(project_id,environment,instance_id,database_name,database_id)
                    VALUES ('agent-fixture','local','loopback-test',current_database(),gen_random_uuid())
                """))
                await conn.execute(text("""SELECT project_meta.approve_domain(
                    'public','java-backend','application','flyway')"""))
                await conn.execute(text("CREATE SCHEMA java_framework_history"))
                await conn.execute(text("CREATE TABLE java_framework_history.flyway_schema_history (installed_rank int CONSTRAINT flyway_schema_history_pk PRIMARY KEY, version text, success boolean)"))
                await conn.execute(text("CREATE INDEX flyway_schema_history_s_idx ON java_framework_history.flyway_schema_history (success)"))
                await conn.execute(text("INSERT INTO java_framework_history.flyway_schema_history VALUES (1,'1',true)"))
                await conn.execute(text("""SELECT project_meta.begin_stream(
                    'public','framework','java_framework_history','flyway_schema_history','1',NULL,'1',NULL,
                    jsonb_build_array(jsonb_build_object('kind','table','object_name','approved_business')))"""))
                await conn.execute(text("SELECT project_meta.finish_stream('public','framework','1')"))
                assert (await inspect_database(conn, proposal, selected, ())).state == "upgrade_required"
                async with conn.begin_nested() as nested:
                    await conn.execute(text("GRANT EXECUTE ON FUNCTION project_meta.approve_domain TO PUBLIC"))
                    with pytest.raises(DatabaseStartupError) as caught:
                        await inspect_database(conn, proposal, selected, ())
                    assert caught.value.code == "permission"
                    await nested.rollback()
                for extra in ("CREATE VIEW public.stray AS SELECT 1 AS id",
                              "CREATE TABLE java_framework_history.stray (id int)"):
                    async with conn.begin_nested() as nested:
                        await conn.execute(text(extra))
                        with pytest.raises(DatabaseStartupError):
                            await inspect_database(conn, proposal, selected, ())
                        await nested.rollback()
        finally:
            await engine.dispose()

    asyncio.run(existing())
    assert command(capsys, "db-inspect")[1]["status"] == "pending"
    assert command(capsys, "prepare")[0] == 0
    assert command(capsys, "db-validate")[1]["databaseState"] == "validated"
    binding = json.loads(target.read_text())
    target.unlink()
    code, report = command(capsys, "db-inspect")
    assert code == 0 and report["status"] == "pending" and "database" not in report["verified"]
    target.write_text(json.dumps(dict(binding, instance_id="another")))
    code, report = command(capsys, "db-inspect")
    assert code == 1 and report["code"] == "target"


def test_precreated_empty_production_schemas(fixture_db, monkeypatch, capsys):
    from app.framework.db.errors import DatabaseStartupError
    from app.framework.db.inspection import inspect_database, plans
    from app.framework.agentscope.schema import sdk_schema
    from app.business.light import schema

    light_env(monkeypatch)
    monkeypatch.setenv("APP_ENV", "production")
    path = approve(fixture_db, "production")
    selected = {p.schema: p for p in plans(sdk_schema(), schema)}

    async def existing():
        engine = create_engine(url_for(fixture_db))
        try:
            async with engine.begin() as conn:
                for name in selected:
                    await conn.exec_driver_sql(f'CREATE SCHEMA IF NOT EXISTS "{name}"')
                proposal = json.loads(path.read_text())
                result = await inspect_database(conn, proposal, selected, schema)
                assert result.state == "empty"
        finally:
            await engine.dispose()

    asyncio.run(existing())
    code, result = command(capsys, "db-inspect", "production")
    assert code == 0 and result["status"] == "pending" and result["databaseState"] == "empty"
    code, result = command(capsys, "db-migrate", "production")
    assert code == 0 and result["databaseState"] == "migrated", result
    assert command(capsys, "db-validate", "production")[1]["databaseState"] == "validated"


def test_extension_compatibility_revision(fixture_db, tmp_path, monkeypatch, capsys):
    from dataclasses import replace
    from app import bootstrap
    from app.framework.agentscope.schema import sdk_schema
    from app.framework.db.errors import DatabaseStartupError
    from app.framework.db.inspection import plans, inspect_database
    from app.framework.db.upgrade import migrate

    path = approve(fixture_db, light=False)
    reports = reports_fixture(tmp_path, monkeypatch)
    old_head = "0009_tool_confirmation"
    sdk = sdk_schema()
    previous = {p.schema: p for p in plans(sdk, reports)}
    previous["agent_app"] = replace(previous["agent_app"], head=old_head,
                                    structure=previous["agent_app"].at(old_head))
    previous["reports"] = replace(previous["reports"], requires=[
        dict(schema_name="agent_app", stream_id="agent_app", revisions=[old_head])])

    async def establish():
        engine = create_engine(url_for(fixture_db))
        try:
            base = {key: value for key, value in previous.items() if key != "reports"}
            await migrate(engine, sdk, (), base, json.loads(path.read_text()))
            bound = json.loads(path.read_text())
            bound["domains"].append("reports")
            path.write_text(json.dumps(bound))
            async with engine.begin() as conn:
                await conn.execute(text("CREATE SCHEMA reports"))
                assert (await inspect_database(conn, bound, previous, reports)).state == "upgrade_required"
                async with conn.begin_nested() as nested:
                    await conn.execute(text("CREATE TABLE reports.stray(id int)"))
                    with pytest.raises(DatabaseStartupError):
                        await inspect_database(conn, bound, previous, reports)
                    await nested.rollback()
            await migrate(engine, sdk, reports, previous, bound)
            async with engine.begin() as conn:
                await conn.execute(text("INSERT INTO reports.daily VALUES (42)"))
        finally:
            await engine.dispose()

    asyncio.run(establish())
    monkeypatch.setattr(bootstrap, "application", replace(bootstrap.application, database=reports))
    code, diagnosis = command(capsys, "db-migrate")
    assert code == 1 and diagnosis["code"] == "history" and "new business revision" in diagnosis["missing"][0]["reason"]
    (reports.versions / "compat.py").write_text("""
revision = "reports_02"
down_revision = "reports_01"

def upgrade():
    pass
""")
    structure = tmp_path / "structure.json"
    data = json.loads(structure.read_text())
    data["reports"]["reports_02"] = "reports_01"
    structure.write_text(json.dumps(data))
    code, info = command(capsys, "db-inspect")
    assert code == 0 and info["status"] == "pending" and info["databaseState"] == "upgrade_required", info
    code, result = command(capsys, "db-migrate")
    assert code == 0 and result["databaseState"] == "migrated", result
    assert command(capsys, "db-validate")[1]["databaseState"] == "validated"

    async def verify():
        engine = create_engine(url_for(fixture_db))
        try:
            async with engine.connect() as conn:
                assert await conn.scalar(text("SELECT quantity FROM reports.daily")) == 42
                assert await conn.scalar(text("SELECT version_num FROM reports.alembic_version")) == "reports_02"
                assert await conn.scalar(text("SELECT version_num FROM agent_app.alembic_version")) == "0011_native_thinking"
        finally:
            await engine.dispose()

    asyncio.run(verify())


def test_command_diagnostics(fixture_db, monkeypatch, capsys):
    import io
    import sys

    from app.startup import main

    class Terminal(io.StringIO):
        def isatty(self):
            return True

    light_env(monkeypatch)
    record = fixture_db
    monkeypatch.setenv("APP_ENV", "production")
    console = Terminal()
    monkeypatch.setattr(sys, "__stderr__", console)
    assert main(["db-inspect", "production"]) == 0
    assert "prepare" in capsys.readouterr().out
    assert all(field in console.getvalue() for field in ("实例", "数据库", "agent-fixture", "production"))
    assert not any(value in console.getvalue() for value in (record["username"], record["password"]))
    approve(record, "production")
    assert command(capsys, "db-migrate", "production")[0] == 0
    assert main(["db-validate", "production"]) == 0
    output = capsys.readouterr()
    assert "admin-init" in output.out and not output.err

    async def change(statement):
        engine = create_engine(url_for(record))
        try:
            async with engine.begin() as conn:
                role = conn.dialect.identifier_preparer.quote_identifier(record["username"])
                await conn.exec_driver_sql(statement.format(role=role))
        finally:
            await engine.dispose()

    for alteration, restore, expected in (
        ("REVOKE SELECT ON light_app.member FROM {role}", "GRANT SELECT ON light_app.member TO {role}", "permission"),
        ("UPDATE light_app.alembic_version SET version_num='future'",
         "UPDATE light_app.alembic_version SET version_num='light_0003'", "history"),
    ):
        asyncio.run(change(alteration))
        try:
            code, report = command(capsys, "db-validate", "production")
            assert code == 1 and report["code"] == expected
            assert not any(value in json.dumps(report) for value in (record["username"], record["password"]))
        finally:
            asyncio.run(change(restore))
    assert command(capsys, "db-validate", "production")[1]["databaseState"] == "validated"

def test_reserved_domain_and_owner_before_migration(fixture_db, capsys):
    target = approve(fixture_db, light=False)
    proposal = json.loads(target.read_text())
    from app.framework.agentscope.schema import sdk_schema
    from app.framework.db.errors import DatabaseStartupError
    from app.framework.db.inspection import inspect_database, plans
    selected = {p.schema: p for p in plans(sdk_schema(), ())}

    async def exercise():
        engine = create_engine(url_for(fixture_db))
        try:
            async with engine.connect() as conn:
                await conn.execute(text("CREATE SCHEMA app"))
                with pytest.raises(DatabaseStartupError):
                    await inspect_database(conn, proposal, selected, ())
                reserved = dict(proposal, approved_empty_schemas=["app"])
                assert (await inspect_database(conn, reserved, selected, ())).state == "empty"
                await conn.execute(text("CREATE TABLE app.stray(id int)"))
                with pytest.raises(DatabaseStartupError):
                    await inspect_database(conn, reserved, selected, ())
        finally:
            await engine.dispose()

    asyncio.run(exercise())
    assert command(capsys, "db-inspect")[1]["databaseState"] == "empty"


def test_before_ddl_binding_and_read_only_restart(fixture_db, monkeypatch, capsys):
    import tempfile
    path = approve(fixture_db, light=False)
    with monkeypatch.context() as control:
        def deny(*args, **kwargs):
            raise PermissionError("read only target")
        control.setattr(tempfile, "NamedTemporaryFile", deny)
        assert command(capsys, "db-migrate")[0] == 1
        assert command(capsys, "db-inspect")[1]["databaseState"] == "empty"
    code, report = command(capsys, "db-migrate")
    assert code == 0 and report["databaseState"] == "migrated", report
    binding = json.loads(path.read_bytes())
    with monkeypatch.context() as control:
        control.setattr(tempfile, "NamedTemporaryFile", deny)
        assert command(capsys, "db-prepare")[1]["databaseState"] == "validated"
        assert json.loads(path.read_bytes()) == binding


def test_external_checks_bound_identity_without_version(fixture_db, monkeypatch, capsys):
    # Use a previously migrated standalone fixture. All database actions are read-only.
    path = approve(fixture_db, light=False)
    target = json.loads(path.read_bytes())

    async def evidence():
        engine = create_engine(url_for(fixture_db))
        try:
            async with engine.connect() as conn:
                await conn.execute(text("SET TRANSACTION READ ONLY"))
                row = (await conn.execute(text("SELECT database_id, instance_id FROM project_meta.database_owner"))).one()
                return dict(target, database_id=str(row.database_id), instance_id=row.instance_id)
        finally:
            await engine.dispose()

    binding = asyncio.run(evidence())
    monkeypatch.setenv("DATABASE_MIGRATION_MODE", "disabled")
    path.write_text(json.dumps(binding))
    code, result = command(capsys, "db-prepare")
    assert code == 0 and result["databaseState"] == "external"
    for changed in (dict(instance_id="another"), dict(database_id="40000000-0000-4000-8000-000000000001")):
        path.write_text(json.dumps(binding | changed))
        assert command(capsys, "db-prepare")[0] == 1


def test_bound_auto_restart_and_existing_admin(fixture_db, monkeypatch, capsys, tmp_path):
    """After production_runtime_admission, use the same approved, isolated fixture."""
    import tempfile

    from app.bootstrap import application, database_domains, sdk_schema
    from app.framework.db.startup import managed_database

    light_env(monkeypatch)
    monkeypatch.setenv("APP_ENV", "production")
    path = approve(fixture_db, "production")
    proposal = json.loads(path.read_bytes())

    async def admission():
        engine = create_engine(url_for(fixture_db))
        try:
            async with engine.connect() as conn:
                await conn.execute(text("SET TRANSACTION READ ONLY"))
                identity = await conn.scalar(text("SELECT database_id FROM project_meta.database_owner"))
                assert await conn.scalar(text("SELECT count(*) FROM light_app.member")) == 1
                assert await conn.scalar(text("SELECT member_id FROM light_app.member_role WHERE role_id=1")) == 1
        finally:
            await engine.dispose()
        path.write_text(json.dumps(dict(proposal, database_id=str(identity))), "utf-8")
        initial = path.read_bytes()

        def deny(*args, **kwargs):
            raise PermissionError("read only target directory")

        monkeypatch.setattr(tempfile, "NamedTemporaryFile", deny)
        for mode in ("auto", "auto", None):
            if mode:
                monkeypatch.setenv("DATABASE_MIGRATION_MODE", mode)
            else:
                monkeypatch.delenv("DATABASE_MIGRATION_MODE", raising=False)
            async with managed_database(sdk_schema(), database_domains(application), "start") as (_, result):
                assert result.state == "validated"
            assert path.read_bytes() == initial

    asyncio.run(admission())
    monkeypatch.setenv("FIRST_ADMIN_FILE", str(tmp_path / "already-removed.json"))
    code, result = command(capsys, "admin-init", "production")
    assert code == 0 and result["adminState"] == "ready"


def test_registered_peer_grants_and_routine_drift(fixture_db):
    """Run after java_public_append. Each catalog mutation is rolled back."""
    from app.framework.agentscope.schema import sdk_schema
    from app.framework.db.errors import DatabaseStartupError
    from app.framework.db.inspection import inspect_database, plans

    target = json.loads(approve(fixture_db, light=False).read_bytes())
    selected = {p.schema: p for p in plans(sdk_schema(), ())}

    async def exercise():
        engine = create_engine(url_for(fixture_db))
        try:
            async with engine.connect() as conn:
                assert (await inspect_database(conn, target, selected, ())).state == "validated"
                for statement in (
                    "GRANT SELECT ON public.approved_business TO PUBLIC",
                    "GRANT UPDATE(success) ON java_framework_history.flyway_schema_history TO PUBLIC",
                    "ALTER FUNCTION project_meta.approve_domain STRICT",
                    "ALTER FUNCTION project_meta.begin_stream STABLE",
                    "ALTER FUNCTION project_meta.finish_stream SECURITY DEFINER",
                    "UPDATE java_framework_history.flyway_schema_history SET success=false",
                    "ALTER TABLE project_meta.database_owner DROP CONSTRAINT database_owner_format_version_check",
                ):
                    async with conn.begin_nested() as nested:
                        await conn.execute(text(statement))
                        with pytest.raises(DatabaseStartupError):
                            await inspect_database(conn, target, selected, ())
                        await nested.rollback()
        finally:
            await engine.dispose()

    asyncio.run(exercise())


def review_environment(monkeypatch, tmp_path, name):
    light_env(monkeypatch)
    monkeypatch.setenv("APP_ENV", name)
    monkeypatch.setenv("DATABASE_MIGRATION_MODE", "validate")
    monkeypatch.setenv("AGENT_WORKSPACE_DIR", str(tmp_path))
    if name == "production":
        monkeypatch.setenv("OPENAI_MODEL", "fixture")
        monkeypatch.setenv("OPENAI_API_KEY", "fixture")
        monkeypatch.setenv("OPENAI_BASE_URL", "https://fixture.invalid")


def test_validate_approved_empty_requires_migration(fixture_db, tmp_path, capsys, monkeypatch):
    import io
    import sys

    class Terminal(io.StringIO):
        def isatty(self):
            return True

    target = Path(os.environ["DATABASE_TARGET_FILE"])
    review_environment(monkeypatch, tmp_path, "test")
    monkeypatch.setattr(sys, "__stderr__", Terminal())
    monkeypatch.setattr(sys, "stdin", Terminal("yes\n"))
    code, report = command(capsys, "prepare", "test")
    assert target.is_file() and "database_id" not in json.loads(target.read_bytes())
    assert code == 1 and report["code"] == "history" and "db-migrate" in report["missing"][0]["remedy"]
    for name in ("test", "production"):
        review_environment(monkeypatch, tmp_path, name)
        original = approve(fixture_db, name).read_bytes()
        for action in ("db-validate", "db-prepare", "prepare"):
            code, result = command(capsys, action, name)
            assert code == 1 and result["code"] == "history" and "db-migrate" in result["missing"][0]["remedy"]
            assert target.read_bytes() == original
        assert command(capsys, "db-inspect", name)[1]["databaseState"] == "empty"


def test_validate_recovers_binding_without_migration(fixture_db, tmp_path, capsys, monkeypatch):
    review_environment(monkeypatch, tmp_path, "production")
    path = approve(fixture_db, "production")
    original = path.read_bytes()
    assert command(capsys, "db-migrate", "production")[0] == 0
    bound = json.loads(path.read_bytes())
    assert bound["database_id"]
    path.write_bytes(original)

    def forbidden(*args, **kwargs):
        pytest.fail("validate must not execute migrations")

    monkeypatch.setattr("app.framework.db.upgrade.migrate", forbidden)
    assert command(capsys, "db-validate", "production")[0] == 1
    assert path.read_bytes() == original
    code, report = command(capsys, "db-prepare", "production")
    assert code == 0 and report["databaseState"] == "validated" and report["adminState"] == "pending"
    assert json.loads(path.read_bytes()) == bound
    assert command(capsys, "db-validate", "production")[0] == 0
