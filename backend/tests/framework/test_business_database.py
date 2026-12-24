import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from sqlalchemy import Column, Integer, MetaData, Table

from support.store_fixture import development_store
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
    def setUp(self):
        from app.framework.config.paths import APP

        # ImportPolicy scans both trees while another worker may be writing revisions.
        root = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.assertFalse(root.is_relative_to(APP) or root.is_relative_to(APP.parent / "tests"), root)
        self.enterContext(patch("app.framework.db.declarations.BUSINESS_ROOT", root))
        self.versions = root / "versions"
        self.versions.mkdir()

    @unittest.skipUnless(os.getenv("STORE_TEST_POSTGRESQL_URL"), "requires PostgreSQL")
    async def test_business_migration_preserves_agent_history(self):
        from uuid import uuid4
        from sqlalchemy import text
        from app.framework.db.connection import create_engine
        from app.framework.db.startup import runtime_database
        from app.framework.db.store import Store

        url = os.environ["STORE_TEST_POSTGRESQL_URL"]
        self.enterContext(patch.dict(os.environ, POSTGRESQL_DATABASE_URL=url))
        schema = "reports_" + uuid4().hex
        (self.versions / "daily.py").write_text(f"""
from alembic import op
revision = "daily"
down_revision = None

def upgrade():
    op.execute("CREATE TABLE {schema}.daily (number integer PRIMARY KEY)")
""")
        metadata = MetaData(schema=schema)
        daily = Table("daily", metadata, Column("number", Integer, primary_key=True))
        business = BusinessSchema(schema, metadata, self.versions, {"daily": TableGrant(("SELECT", "INSERT"))})
        engine = create_engine(url)
        self.addAsyncCleanup(engine.dispose)
        async with engine.begin() as conn:
            await conn.exec_driver_sql(f"CREATE SCHEMA {schema}")

        async def cleanup():
            async with engine.begin() as conn:
                await conn.exec_driver_sql(f"DROP SCHEMA {schema} CASCADE")

        self.addAsyncCleanup(cleanup)
        app_store = Store(engine, schema)
        store = development_store(app_store)
        ids = await store.accept("initial")
        sid = ids["session_id"]
        self.addAsyncCleanup(app_store.purge, sid)
        self.addAsyncCleanup(store.delete, sid)
        await store.finish(ids["run_id"], "completed", state={})
        async with runtime_database(sdk_schema(), business) as (runtime, _):
            self.assertIn(sid, await development_store(Store(runtime, schema)).visible_sessions())
            async with runtime.begin() as conn:
                self.assertEqual(await conn.scalar(text(f"SELECT version_num FROM {schema}.alembic_version")), "daily")
                await conn.execute(daily.insert().values(number=42))
            async with runtime.connect() as conn:
                self.assertEqual(await conn.scalar(daily.select()), 42)

    async def test_missing_business_table_or_sequence_permission_blocks_startup(self):
        from unittest.mock import AsyncMock, MagicMock
        from sqlalchemy.dialects import postgresql
        from app.framework.db.errors import DatabaseStartupError
        from app.framework.db.permissions import verify_runtime_privileges

        metadata = MetaData(schema="reports")
        Table("daily", metadata, Column("number", Integer, primary_key=True))
        business = BusinessSchema("reports", metadata, self.versions, {"daily": TableGrant(("INSERT",), ("number",))})
        conn = AsyncMock()
        conn.dialect = postgresql.dialect()

        def missing_privileges(statement, params):
            rows = MagicMock()
            denied = params["table"] == "reports.daily" and "INSERT" in params["privileges"]
            rows.all.return_value = ["INSERT"] if denied else []
            return rows

        conn.scalars.side_effect = missing_privileges
        with self.assertRaisesRegex(DatabaseStartupError, r"reports\.daily requires INSERT"):
            await verify_runtime_privileges(conn, business)

        conn.scalars.side_effect = None
        conn.scalars.return_value = MagicMock()
        conn.scalars.return_value.all.return_value = []
        conn.scalar.side_effect = lambda statement, params: params["table"] != "reports.daily"
        with self.assertRaisesRegex(DatabaseStartupError, r"reports\.daily\.number sequence"):
            await verify_runtime_privileges(conn, business)

    async def test_multiple_heads_abort_before_schema_creation(self):
        from types import SimpleNamespace
        from unittest.mock import MagicMock
        from app.framework.db.migrations import upgrade

        for name in ("first", "second"):
            (self.versions / f"{name}.py").write_text(f"revision = '{name}'\ndown_revision = None\n")
        domain = BusinessSchema("reports", MetaData(), self.versions, {})
        engine = MagicMock()
        conn = engine.begin.return_value.__aenter__.return_value
        conn.execute.return_value = MagicMock()
        conn.execute.return_value.one.return_value = SimpleNamespace(version=150000, encoding="UTF8")
        with self.assertRaisesRegex(RuntimeError, "reports.*head"):
            await upgrade(engine, sdk_schema(), business=domain)
        conn.run_sync.assert_not_awaited()


class ReadonlyTransactionTests(unittest.IsolatedAsyncioTestCase):
    @unittest.skipUnless(os.getenv("STORE_TEST_POSTGRESQL_URL"), "requires PostgreSQL")
    async def test_postgres_rejects_write_in_readonly_transaction(self):
        from sqlalchemy.exc import DBAPIError
        from app.framework.agentscope.transactions import readonly_connection
        from app.framework.db.connection import create_engine

        engine = create_engine(os.environ["STORE_TEST_POSTGRESQL_URL"])
        self.addAsyncCleanup(engine.dispose)
        # Closing a plain connection rolls back even if an unexpected write succeeds.
        async with engine.connect() as conn, readonly_connection(conn):
            self.assertEqual((await conn.exec_driver_sql("SHOW transaction_read_only")).scalar_one(), "on")
            with self.assertRaises(DBAPIError) as failure:
                await conn.exec_driver_sql("CREATE TABLE agent_app.readonly_probe (id integer)")
            self.assertEqual(failure.exception.orig.sqlstate, "25006")

    async def test_postgres_sets_transaction_readonly_before_first_query(self):
        from unittest.mock import AsyncMock, call
        from sqlalchemy.dialects import postgresql
        from app.framework.agentscope.transactions import readonly_connection

        conn = AsyncMock()
        conn.dialect = postgresql.dialect()
        async with readonly_connection(conn):
            await conn.exec_driver_sql("SELECT 1")
        self.assertEqual(conn.exec_driver_sql.await_args_list,
                         [call("SET TRANSACTION READ ONLY"), call("SELECT 1")])

    async def test_connection_is_discarded_when_restoring_query_mode_fails(self):
        from sqlalchemy import event
        from sqlalchemy.ext.asyncio import create_async_engine
        from app.framework.agentscope.transactions import readonly_connection

        engine = create_async_engine("sqlite+aiosqlite://")
        self.addAsyncCleanup(engine.dispose)
        with self.assertRaisesRegex(RuntimeError, "restore failed"):
            async with engine.begin() as conn, readonly_connection(conn):
                @event.listens_for(conn.sync_connection, "before_cursor_execute", once=True)
                def fail_restore(*args):
                    raise RuntimeError("restore failed")

        async with engine.begin() as conn:
            await conn.exec_driver_sql("CREATE TABLE reports(body TEXT)")

    async def test_preexisting_readonly_mode_is_preserved_on_success(self):
        from sqlalchemy.ext.asyncio import create_async_engine
        from app.framework.agentscope.transactions import readonly_connection

        engine = create_async_engine("sqlite+aiosqlite://")
        self.addAsyncCleanup(engine.dispose)
        async with engine.begin() as conn:
            await conn.exec_driver_sql("PRAGMA query_only=ON")
            async with readonly_connection(conn):
                await conn.exec_driver_sql("SELECT 1")
            self.assertEqual((await conn.exec_driver_sql("PRAGMA query_only")).scalar_one(), 1)

    async def test_database_blocks_writes_and_returns_clean_connection_after_error(self):
        from sqlalchemy.exc import OperationalError
        from sqlalchemy.ext.asyncio import create_async_engine
        from app.framework.agentscope.transactions import readonly_connection

        engine = create_async_engine("sqlite+aiosqlite://")
        self.addAsyncCleanup(engine.dispose)
        async with engine.begin() as conn:
            await conn.exec_driver_sql("CREATE TABLE reports(body TEXT)")
            await conn.exec_driver_sql("INSERT INTO reports VALUES ('saved')")
        with self.assertRaisesRegex(OperationalError, "readonly"):
            async with engine.begin() as conn, readonly_connection(conn):
                row = await conn.exec_driver_sql("SELECT body FROM reports")
                self.assertEqual(row.scalar_one(), "saved")
                await conn.exec_driver_sql("DELETE FROM reports")
        async with engine.begin() as conn:
            count = await conn.exec_driver_sql("DELETE FROM reports")
            self.assertEqual(count.rowcount, 1)


class TransactionTests(unittest.TestCase):
    def test_lost_commit_response_blocks_new_writes_without_repeating_archive(self):
        from contextlib import asynccontextmanager
        from dataclasses import replace
        from app.bootstrap import application
        from app.extensions import OperationNotExecuted, RunHooks
        from support.runs import model_stream, wait_run, with_model

        observed = []

        def bind(run):
            async def archive(answer):
                try:
                    async with run.transaction() as conn:
                        await conn.exec_driver_sql("CREATE TABLE reports(body TEXT)")
                        await conn.exec_driver_sql("INSERT INTO reports VALUES ('saved')")
                except OSError:
                    observed.append("unconfirmed")
                try:
                    async with run.transaction():
                        observed.append("second write")
                except OperationNotExecuted as exc:
                    observed.append(exc.kind)
                async with run.transaction(readonly=True) as conn:
                    observed.append((await conn.exec_driver_sql("SELECT body FROM reports")).scalar_one())

            return RunHooks(after_saved=archive)

        app = replace(application, bind=bind)
        with with_model(lambda _: model_stream({"content": "ok"}, "stop"), business=app) as client:
            begin = client.app.state.business_transaction

            @asynccontextmanager
            async def lose_first_response():
                async with begin() as conn:
                    yield conn
                if not observed:
                    raise OSError("commit response lost")

            client.app.state.runs.service.transaction = lose_first_response
            rid = client.post("/api/runs", json={"input": "archive"}).json()["run_id"]
            self.assertEqual(wait_run(client, rid)["status"], "completed")
            self.assertEqual(observed, ["unconfirmed", "write_blocked", "saved"])

    def test_stop_prevents_commit_even_when_archive_swallows_cancellation(self):
        import asyncio
        from dataclasses import replace
        from threading import Event
        from sqlalchemy import event
        from app.bootstrap import application
        from app.extensions import RunHooks
        from support.runs import model_stream, wait_run, with_model

        entered, observed = Event(), []

        def bind(run):
            async def archive(answer):
                async with run.transaction() as conn:
                    # Do not take SQLite's write lock, which the concurrent stop needs.
                    await conn.exec_driver_sql("SELECT 1")
                    event.listen(conn.sync_connection, "commit", lambda _: observed.append("commit"))
                    event.listen(conn.sync_connection, "rollback", lambda _: observed.append("rollback"))
                    entered.set()
                    try:
                        await asyncio.Event().wait()
                    except asyncio.CancelledError:
                        observed.append("cancelled")

            return RunHooks(after_saved=archive)

        app = replace(application, bind=bind)
        with with_model(lambda _: model_stream({"content": "ok"}, "stop"), business=app) as client:
            rid = client.post("/api/runs", json={"input": "archive"}).json()["run_id"]
            self.assertTrue(entered.wait(5))
            self.assertEqual(client.post(f"/api/runs/{rid}/stop").status_code, 202)
            self.assertEqual(wait_run(client, rid)["status"], "stopped")
            self.assertEqual(observed, ["cancelled", "rollback"])

    def test_run_readonly_transaction_guards_writes_and_nested_transactions(self):
        from dataclasses import replace
        from sqlalchemy.exc import OperationalError
        from app.bootstrap import application
        from app.extensions import OperationNotExecuted, RunHooks
        from support.runs import model_stream, wait_run, with_model

        attempts = []

        def bind(run):
            async def archive(answer):
                async with run.transaction() as conn:
                    await conn.exec_driver_sql("CREATE TABLE reports(body TEXT)")
                async with run.transaction(readonly=True) as conn:
                    with self.assertRaises(OperationNotExecuted) as error:
                        async with run.transaction():
                            self.fail("nested write started")
                    attempts.append(error.exception.kind)
                    with self.assertRaisesRegex(OperationalError, "readonly"):
                        await conn.exec_driver_sql("DELETE FROM reports")

            return RunHooks(after_saved=archive)

        app = replace(application, bind=bind)
        with with_model(lambda _: model_stream({"content": "ok"}, "stop"), business=app) as client:
            rid = client.post("/api/runs", json={"input": "archive"}).json()["run_id"]
            self.assertEqual(wait_run(client, rid)["status"], "completed")
            self.assertEqual(attempts, ["nested"])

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
