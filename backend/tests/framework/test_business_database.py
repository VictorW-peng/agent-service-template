import os
from pathlib import Path
import unittest

from sqlalchemy import Column, Integer, MetaData, Table

from app.framework.agentscope.schema import sdk_schema
from app.extensions import BusinessSchema, TableGrant


class DeclarationTests(unittest.TestCase):
    def test_invalid_identifiers_ownership_and_grants_fail_before_connecting(self):
        metadata = MetaData(schema="reports")
        Table("daily", metadata, Column("number", Integer, primary_key=True))
        for name, grants, reason in (
            ("agent_app", {}, "agent_app"),
            ("agentscope", {}, "agentscope"),
            ("select", {}, "select"),
            ("pg_hidden", {}, "pg_hidden"),
            ("reports; DROP", {}, "schema"),
            ("other", {}, "daily"),
            ("reports", {"missing": TableGrant(("SELECT",))}, "missing"),
            ("reports", {"daily": TableGrant(("TRUNCATE",))}, "privilege"),
            ("reports", {"daily": TableGrant(("INSERT",), ("missing",))}, "missing"),
            ("reports", {"daily": TableGrant(("SELECT",))}, "versions"),
        ):
            with self.subTest(name=name, reason=reason), self.assertRaisesRegex(ValueError, reason):
                BusinessSchema(name, metadata, Path(__file__).parent, grants)


class MigrationTests(unittest.IsolatedAsyncioTestCase):
    @unittest.skipUnless(os.getenv("STORE_TEST_POSTGRESQL_URL"), "requires PostgreSQL")
    async def test_renamed_table_and_sequence_stay_revoked(self):
        from types import SimpleNamespace
        from uuid import uuid4
        from sqlalchemy import text
        from app.framework.db.connection import create_engine
        from app.framework.db.permissions import existing_relation_oids, grant_if_new

        engine = create_engine(os.environ["STORE_TEST_POSTGRESQL_URL"])
        self.addAsyncCleanup(engine.dispose)
        schema = "acl_" + uuid4().hex
        async with engine.connect() as conn:  # Roll back all DDL and grants on exit.
            sql = conn.exec_driver_sql
            role = conn.dialect.identifier_preparer.quote_identifier(await conn.scalar(text("SELECT current_user")))
            await sql(f"CREATE SCHEMA {schema}")
            await sql(f"CREATE TABLE {schema}.daily (id serial PRIMARY KEY)")
            await sql(f"REVOKE INSERT ON {schema}.daily FROM {role}")
            await sql(f"REVOKE USAGE ON SEQUENCE {schema}.daily_id_seq FROM {role}")
            existing = await existing_relation_oids(conn, SimpleNamespace(name=schema))
            await sql(f"ALTER TABLE {schema}.daily RENAME TO archived")
            await sql(f"ALTER SEQUENCE {schema}.daily_id_seq RENAME TO archived_id_seq")
            await sql(f"CREATE TABLE {schema}.daily (id serial PRIMARY KEY)")
            await sql(f"REVOKE INSERT ON {schema}.daily FROM {role}")
            await sql(f"REVOKE USAGE ON SEQUENCE {schema}.daily_id_seq FROM {role}")
            for table, new in (("archived", False), ("daily", True)):
                for kind, privilege, name in (("table", "INSERT", table), ("sequence", "USAGE", table + "_id_seq")):
                    relation = f"{schema}.{name}"
                    await grant_if_new(conn, existing, kind, relation, privilege, role)
                    # Inspect the ACL directly: a superuser running CI bypasses privilege checks.
                    check = text("""
                        SELECT EXISTS (
                            SELECT FROM pg_class c,
                                aclexplode(coalesce(c.relacl, acldefault(
                                    CASE WHEN c.relkind = 'S' THEN 's' ELSE 'r' END::"char", c.relowner
                                ))) acl
                            WHERE c.oid = to_regclass(:relation) AND acl.grantee = c.relowner
                              AND acl.privilege_type = :privilege
                        )
                    """)
                    granted = await conn.scalar(check, {"relation": relation, "privilege": privilege})
                    self.assertEqual(granted, new, relation)

    @unittest.skipUnless(os.getenv("STORE_TEST_POSTGRESQL_URL"), "requires PostgreSQL")
    async def test_business_migration_preserves_agent_history(self):
        from tempfile import TemporaryDirectory
        from unittest.mock import patch
        from uuid import uuid4
        from sqlalchemy import text
        from app.framework.config.paths import BUSINESS_ROOT
        from app.framework.db.connection import create_engine
        from app.framework.db.startup import runtime_database
        from app.framework.db.store import Store

        url = os.environ["STORE_TEST_POSTGRESQL_URL"]
        self.enterContext(patch.dict(os.environ, POSTGRESQL_DATABASE_URL=url, POSTGRESQL_MIGRATION_URL=""))
        schema = "reports_" + uuid4().hex
        versions = Path(self.enterContext(TemporaryDirectory(dir=BUSINESS_ROOT)))
        (versions / "daily.py").write_text(f"""
from alembic import op
revision = "daily"
down_revision = None

def upgrade():
    op.execute("CREATE TABLE {schema}.daily (number integer PRIMARY KEY)")
""")
        metadata = MetaData(schema=schema)
        daily = Table("daily", metadata, Column("number", Integer, primary_key=True))
        business = BusinessSchema(schema, metadata, versions, {"daily": TableGrant(("SELECT", "INSERT"))})
        engine = create_engine(url)
        self.addAsyncCleanup(engine.dispose)
        async with engine.begin() as conn:
            await conn.exec_driver_sql(f"CREATE SCHEMA {schema}")

        async def cleanup():
            async with engine.begin() as conn:
                await conn.exec_driver_sql(f"DROP SCHEMA {schema} CASCADE")

        self.addAsyncCleanup(cleanup)
        store = Store(engine, schema)
        ids = await store.accept("initial")
        sid = ids["session_id"]
        self.addAsyncCleanup(store.purge, sid)
        self.addAsyncCleanup(store.delete, sid)
        await store.finish(ids["run_id"], "completed", state={})
        async with runtime_database(sdk_schema(), business) as (runtime, _):
            self.assertIn(sid, await Store(runtime, schema).visible_sessions())
            async with runtime.begin() as conn:
                self.assertEqual(await conn.scalar(text(f"SELECT version_num FROM {schema}.alembic_version")), "daily")
                await conn.execute(daily.insert().values(number=42))
            async with runtime.connect() as conn:
                self.assertEqual(await conn.scalar(daily.select()), 42)

    async def test_multiple_heads_abort_before_schema_creation(self):
        from tempfile import TemporaryDirectory
        from types import SimpleNamespace
        from unittest.mock import MagicMock
        from app.framework.config.paths import BUSINESS_ROOT
        from app.framework.db.migrations import upgrade

        with TemporaryDirectory(dir=BUSINESS_ROOT) as revisions:
            for name in ("first", "second"):
                (Path(revisions) / f"{name}.py").write_text(f"revision = '{name}'\ndown_revision = None\n")
            domain = BusinessSchema("reports", MetaData(), Path(revisions), {})
            engine = MagicMock()
            conn = engine.begin.return_value.__aenter__.return_value
            conn.execute.return_value = MagicMock()
            conn.execute.return_value.one.return_value = SimpleNamespace(version=150000, encoding="UTF8")
            with self.assertRaisesRegex(RuntimeError, "reports.*head"):
                await upgrade(engine, sdk_schema(), business=domain)
            conn.run_sync.assert_not_awaited()

    async def test_migration_grants_new_sequence_on_existing_table_without_restoring_table_access(self):
        from tempfile import TemporaryDirectory
        from unittest.mock import AsyncMock, MagicMock
        from sqlalchemy.dialects import postgresql
        from app.framework.config.paths import BUSINESS_ROOT
        from app.framework.db.permissions import apply_runtime_grants

        with TemporaryDirectory(dir=BUSINESS_ROOT) as revisions:
            metadata = MetaData(schema="reports")
            Table("daily", metadata, Column("number", Integer, primary_key=True))
            domain = BusinessSchema("reports", metadata, Path(revisions),
                                    {"daily": TableGrant(("SELECT", "INSERT"), ("number",))})
            conn = AsyncMock()
            conn.dialect = postgresql.dialect()
            conn.scalars.return_value = MagicMock()
            conn.scalars.return_value.all.return_value = []

            def lookup(_, params):
                if "name" in params:
                    return 2 if params["name"] == "reports.daily_number_seq" else 1
                return "reports.daily_number_seq" if params["table"] == "reports.daily" else None

            conn.scalar.side_effect = lookup
            existing = {1}
            await apply_runtime_grants(conn, "runtime", existing, sdk_schema().metadata, domain)
            conn.exec_driver_sql.assert_awaited_once_with(
                'GRANT USAGE ON SEQUENCE reports.daily_number_seq TO "runtime"'
            )


class TransactionTests(unittest.TestCase):
    def test_route_can_open_an_injected_transaction_without_run_storage(self):
        import asyncio
        from contextlib import nullcontext
        from types import SimpleNamespace
        from app.extensions import business_transaction

        async def route():
            state = SimpleNamespace(business_transaction=lambda: nullcontext("connection"))
            request = SimpleNamespace(app=SimpleNamespace(state=state))
            async with business_transaction(request) as conn:
                self.assertEqual(conn, "connection")

        asyncio.run(route())

    def test_route_can_read_committed_work_but_cannot_reuse_a_finished_run(self):
        from contextlib import aclosing
        from dataclasses import replace
        from fastapi import APIRouter, Request
        from sqlalchemy import text
        from app.bootstrap import application
        from app.extensions import RunHooks, business_transaction
        from agentscope.middleware import MiddlewareBase
        from support.runs import with_model, wait_run, model_stream

        router = APIRouter()
        case = self
        attempts = []

        def bind(run):
            attempts.append(run)

            class Archive(MiddlewareBase):
                async def on_reply(self, agent, input_kwargs, next_handler):
                    async with run.transaction() as conn:
                        await conn.execute(text("CREATE TABLE reports(body TEXT)"))
                        await conn.execute(text("INSERT INTO reports VALUES ('saved')"))
                    with case.assertRaises(ValueError):
                        async with run.transaction() as conn:
                            await conn.execute(text("UPDATE reports SET body = 'rolled back'"))
                            raise ValueError
                    async with aclosing(next_handler(**input_kwargs)) as stream:
                        async for event in stream:
                            yield event

            return RunHooks(middlewares=(Archive(),))

        @router.post("/reports")
        async def update(request: Request):
            async with business_transaction(request) as conn:
                await conn.execute(text("UPDATE reports SET body = 'updated'"))

        @router.get("/reports")
        async def reports(request: Request):
            with self.assertRaises(RuntimeError):
                async with attempts[0].transaction():
                    self.fail("finished attempt opened another transaction")
            with self.assertRaises(ValueError):
                async with business_transaction(request) as conn:
                    await conn.execute(text("UPDATE reports SET body = 'not committed'"))
                    raise ValueError
            async with business_transaction(request) as conn:
                return await conn.scalar(text("SELECT body FROM reports"))

        app = replace(application, bind=bind, router=router)
        with with_model(lambda _: model_stream({"content": "ok"}, "stop"), business=app) as client:
            rid = client.post("/api/runs", json={"input": "archive"}).json()["run_id"]
            self.assertEqual(wait_run(client, rid)["status"], "completed")
            self.assertEqual(client.get("/api/business/reports").json(), "saved")
            self.assertEqual(client.post("/api/business/reports").status_code, 200)
            self.assertEqual(client.get("/api/business/reports").json(), "updated")
