from pathlib import Path
import unittest

from sqlalchemy import Column, Integer, MetaData, Table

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
    async def test_multiple_heads_abort_before_schema_creation(self):
        from tempfile import TemporaryDirectory
        from types import SimpleNamespace
        from unittest.mock import MagicMock
        from app.db.business import BUSINESS_ROOT
        from app.db.migrations import upgrade

        with TemporaryDirectory(dir=BUSINESS_ROOT) as revisions:
            for name in ("first", "second"):
                (Path(revisions) / f"{name}.py").write_text(f"revision = '{name}'\ndown_revision = None\n")
            domain = BusinessSchema("reports", MetaData(), Path(revisions), {})
            engine = MagicMock()
            conn = engine.begin.return_value.__aenter__.return_value
            conn.execute.return_value = MagicMock()
            conn.execute.return_value.one.return_value = SimpleNamespace(version=150000, encoding="UTF8")
            with self.assertRaisesRegex(RuntimeError, "reports.*head"):
                await upgrade(engine, business=domain)
            conn.run_sync.assert_not_awaited()

    async def test_migration_grants_new_sequence_on_existing_table_without_restoring_table_access(self):
        from tempfile import TemporaryDirectory
        from unittest.mock import AsyncMock, MagicMock
        from sqlalchemy.dialects import postgresql
        from app.db.business import BUSINESS_ROOT
        from app.db.permissions import apply_runtime_grants, MANAGED_GRANTS

        with TemporaryDirectory(dir=BUSINESS_ROOT) as revisions:
            metadata = MetaData(schema="reports")
            Table("daily", metadata, Column("number", Integer, primary_key=True))
            domain = BusinessSchema("reports", metadata, Path(revisions),
                                    {"daily": TableGrant(("SELECT", "INSERT"), ("number",))})
            conn = AsyncMock()
            conn.dialect = postgresql.dialect()
            conn.scalars.return_value = MagicMock()
            conn.scalars.return_value.all.return_value = []
            conn.scalar.side_effect = lambda _, params: (
                "reports.daily_number_seq" if params["table"] == "reports.daily" else None
            )
            existing = {*MANAGED_GRANTS, "reports.daily", "reports.alembic_version"}
            await apply_runtime_grants(conn, "runtime", existing, domain)
            conn.exec_driver_sql.assert_awaited_once_with(
                'GRANT USAGE ON SEQUENCE reports.daily_number_seq TO "runtime"'
            )


class TransactionTests(unittest.TestCase):
    def test_route_can_read_committed_work_but_cannot_reuse_a_finished_run(self):
        from contextlib import aclosing
        from dataclasses import replace
        from fastapi import APIRouter, Request
        from sqlalchemy import text
        from app.bootstrap import application
        from app.extensions import RunHooks, business_transaction
        from agentscope.middleware import MiddlewareBase
        from test_runs import with_model, wait_run, model_stream

        router = APIRouter()
        attempts = []

        def bind(run):
            attempts.append(run)

            class Archive(MiddlewareBase):
                async def on_reply(self, agent, input_kwargs, next_handler):
                    async with run.transaction() as conn:
                        await conn.execute(text("CREATE TABLE reports(body TEXT)"))
                        await conn.execute(text("INSERT INTO reports VALUES ('saved')"))
                    async with aclosing(next_handler(**input_kwargs)) as stream:
                        async for event in stream:
                            yield event

            return RunHooks(middlewares=(Archive(),))

        @router.get("/reports")
        async def reports(request: Request):
            with self.assertRaises(RuntimeError):
                async with attempts[0].transaction():
                    self.fail("finished attempt opened another transaction")
            async with business_transaction(request) as conn:
                return await conn.scalar(text("SELECT body FROM reports"))

        app = replace(application, bind=bind, router=router)
        with with_model(lambda _: model_stream({"content": "ok"}, "stop"), business=app) as client:
            rid = client.post("/api/runs", json={"input": "archive"}).json()["run_id"]
            self.assertEqual(wait_run(client, rid)["status"], "completed")
            self.assertEqual(client.get("/api/business/reports").json(), "saved")
