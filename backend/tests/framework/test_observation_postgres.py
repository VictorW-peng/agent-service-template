"""Run explicitly against the selected PostgreSQL test service."""
import asyncio
import os
import unittest
from dataclasses import replace
from datetime import UTC, datetime
from uuid import uuid4

import sqlalchemy as sa
from alembic import command

from app.framework.db.connection import create_engine
from app.framework.db.migrations import migration_config
from app.framework.db.schema import observations, steps
from app.framework.db.store import Store
from app.framework.runtime.contracts import ObservationSnapshot, ObservationStep, Owner
from app.framework.runtime.errors import Missing, StorageError


@unittest.skipUnless(os.getenv("STORE_TEST_POSTGRESQL_URL"), "requires a dedicated PostgreSQL test database")
class ObservationMigrationTests(unittest.IsolatedAsyncioTestCase):
    async def test_concurrent_snapshots_and_delete_are_scoped_to_owner(self):
        engine = create_engine(os.environ["STORE_TEST_POSTGRESQL_URL"])
        self.addAsyncCleanup(engine.dispose)
        app_id = "observation-" + uuid4().hex
        app = Store(engine, app_id)
        alice = app.for_owner(Owner(app_id=app_id, kind="user", user_id="alice"))
        bob = app.for_owner(Owner(app_id=app_id, kind="user", user_id="bob"))
        ids = await alice.accept("test")
        sid = ids["session_id"]

        async def cleanup():
            await app.recover()
            if sid in await alice.visible_sessions():
                await alice.delete(sid)
            await app.purge(sid)

        self.addAsyncCleanup(cleanup)
        now = datetime.now(UTC)
        first = ObservationSnapshot(**ids, app_name="test", app_version=None, template_version="test",
                                    agent_id=app_id, started_at=now, revision=1)
        second = replace(first, revision=2, usage_state="partial", input_tokens=1, model_calls=1)
        step = ObservationStep(step_id="first", kind="model", seq=1, revision=1, started_at=now, status="running")
        await asyncio.gather(alice.save_observation(first, step), alice.save_observation(
            second, replace(step, step_id="second", kind="discovery", seq=2, revision=2)))
        with self.assertRaises(Missing):
            await bob.save_observation(replace(first, revision=3))
        # An invalid detail must also roll back its summary update.
        with self.assertRaises(StorageError):
            await alice.save_observation(replace(first, revision=4), replace(step, seq=-1, revision=4))
        async with engine.connect() as conn:
            row = (await conn.execute(sa.select(observations).where(observations.c.created_by == app_id))).one()
            self.assertEqual((row.input_tokens, row.revision), (1, 2))
            self.assertEqual(set(await conn.scalars(sa.select(steps.c.step_id).where(steps.c.run_id == row.run_id))),
                             {"first", "second"})
        await alice.finish(ids["run_id"], "interrupted")
        await alice.delete(sid)
        with self.assertRaises(Missing):
            await alice.save_observation(second)

    async def test_application_upgrade_paths(self):
        engine = create_engine(os.environ["STORE_TEST_POSTGRESQL_URL"])
        self.addAsyncCleanup(engine.dispose)
        for start in (None, "0005_session_access", "0005_context_fragments", "0006_context_fragments"):
            with self.subTest(start=start):
                async with engine.connect() as conn:
                    # Each migration uses its own throwaway schema. Closing rolls back all DDL.
                    name = "test_obs_" + uuid4().hex
                    await conn.exec_driver_sql(f"CREATE SCHEMA {name}")
                    await conn.run_sync(self.upgrade_path, name, start)

    def upgrade_path(self, conn, name, start):
        config = migration_config("agent_app", None)
        config.attributes.update(connection=conn, schema=name)

        @sa.event.listens_for(conn, "before_cursor_execute", retval=True)
        def isolate_schema(connection, cursor, statement, parameters, context, executemany):
            # The published revisions include both DDL and literal qualified SQL.
            return statement.replace("agent_app.", name + "."), parameters

        if start:
            command.upgrade(config, start)
            self.assertEqual(conn.exec_driver_sql(f"SELECT version_num FROM {name}.alembic_version").all(),
                             [(start,)])
        command.upgrade(config, "head")
        self.assertEqual(conn.exec_driver_sql(f"SELECT version_num FROM {name}.alembic_version").all(),
                         [("0007_run_observation",)])
        inspector = sa.inspect(conn)
        self.assertEqual(set(inspector.get_table_names(schema=name)), {
            "t_session", "t_run", "log_session_event", "t_context_fragment", "t_run_observation",
            "log_run_step", "log_tool_audit", "alembic_version",
        })
        self.assertIn("internal_reason", {c["name"] for c in inspector.get_columns("t_run", schema=name)})
