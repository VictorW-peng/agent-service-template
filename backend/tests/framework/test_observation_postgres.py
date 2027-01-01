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
from app.framework.db.operations import OperationTransaction
from app.framework.db.schema import observations, steps
from app.framework.db.store import Store
from app.framework.runtime.contracts import ObservationSnapshot, ObservationStep, Owner
from app.framework.runtime.errors import Missing, OperationNotExecuted, StorageError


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

    async def test_knowledge_upgrade_and_guarded_downgrade(self):
        engine = create_engine(os.environ["STORE_TEST_POSTGRESQL_URL"])
        self.addAsyncCleanup(engine.dispose)
        name = "test_knowledge_" + uuid4().hex
        async with engine.connect() as conn:
            await conn.exec_driver_sql(f"CREATE SCHEMA {name}")
            await conn.run_sync(self.knowledge_path, name)
            await conn.rollback()
            self.assertIsNone(await conn.scalar(sa.text("SELECT to_regnamespace(:name)"), {"name": name}))

    async def test_upgrade_preserves_unverified_legacy_handoff(self):
        engine = create_engine(os.environ["STORE_TEST_POSTGRESQL_URL"])
        self.addAsyncCleanup(engine.dispose)
        name = "test_legacy_" + uuid4().hex
        async with engine.connect() as conn:
            await conn.exec_driver_sql(f"CREATE SCHEMA {name}")
            config = await conn.run_sync(self.isolated_config, name)
            await conn.run_sync(lambda _: command.upgrade(config, "0008_knowledge_delivery"))
            await conn.exec_driver_sql(f"""INSERT INTO {name}.t_run
                (session_id, run_no, input, input_msg_id, reply_ids, status, created_by, updated_by)
                VALUES (1, 'old', 'report', 'message', '[]', 5, 'test', 'test')""")
            await conn.exec_driver_sql(f"""INSERT INTO {name}.log_tool_audit
                (created_by, updated_by, app_name, agent_id, run_no, invocation_id, owner_kind, owner_id,
                 initiator, source, "authorization", dispatch, outcome)
                VALUES ('test','test','test','test','old','original','user','alice',
                        'business','local','allowed','dispatched','unknown')""")
            await conn.run_sync(lambda _: command.upgrade(config, "0009_tool_confirmation"))
            original = await conn.scalar(sa.text(f"SELECT id FROM {name}.t_run WHERE run_no='old'"))
            retry = OperationTransaction(conn, dict(id=1), dict(id=original + 1, original_run_id=original, status=2),
                                         dict(owner_kind="user", owner_id="alice"), dict(created_by="test"), None)
            with self.assertRaises(OperationNotExecuted) as caught:
                await retry.unverified()
            self.assertEqual(caught.exception.kind, "unknown")
            await conn.rollback()
            self.assertIsNone(await conn.scalar(sa.text("SELECT to_regnamespace(:name)"), {"name": name}))

    async def test_confirmation_downgrade_guard(self):
        engine = create_engine(os.environ["STORE_TEST_POSTGRESQL_URL"])
        self.addAsyncCleanup(engine.dispose)
        name = "test_confirmation_" + uuid4().hex
        async with engine.connect() as conn:
            await conn.exec_driver_sql(f"CREATE SCHEMA {name}")
            await conn.run_sync(self.confirmation_path, name)
            await conn.rollback()
            self.assertIsNone(await conn.scalar(sa.text("SELECT to_regnamespace(:name)"), {"name": name}))

    async def test_embedded_mcp_downgrade_guard(self):
        engine = create_engine(os.environ["STORE_TEST_POSTGRESQL_URL"])
        self.addAsyncCleanup(engine.dispose)
        name = "test_mcp_guard_" + uuid4().hex
        async with engine.connect() as conn:
            await conn.exec_driver_sql(f"CREATE SCHEMA {name}")
            await conn.run_sync(self.embedded_mcp_path, name)
            await conn.rollback()
            self.assertIsNone(await conn.scalar(sa.text("SELECT to_regnamespace(:name)"), {"name": name}))

    async def test_embedded_mcp_store_concurrent_jti_and_service_audit(self):
        from datetime import timedelta
        from app.framework.db.mcp_store import DBMCPStore
        from app.framework.db.schema import audits, mcp_confirmation_jtis
        from app.framework.mcp_service.store import InboundAuditRecord

        engine = create_engine(os.environ["STORE_TEST_POSTGRESQL_URL"])
        self.addAsyncCleanup(engine.dispose)
        app_id = "mcp-pg-" + uuid4().hex
        store = DBMCPStore(engine, app_id)

        async def cleanup():
            async with engine.begin() as conn:
                await conn.execute(mcp_confirmation_jtis.delete().where(mcp_confirmation_jtis.c.created_by == app_id))
                await conn.execute(audits.delete().where(audits.c.created_by == app_id))

        self.addAsyncCleanup(cleanup)

        now = datetime.now(UTC)
        jti_shared = "jti-" + uuid4().hex
        # 1. Concurrent replay defense across connections: exactly 1 succeeds, 5 rejected.
        results = await asyncio.gather(*(
            store.consume_confirmation_jti(
                issuer="peer-agent",
                audience="equip-mcp",
                jti=jti_shared,
                expires_at=now + timedelta(minutes=5),
                now=now,
            )
            for _ in range(6)
        ))
        self.assertEqual(results.count(True), 1)
        self.assertEqual(results.count(False), 5)

        # 2. Expired JTI cleanup when a new JTI is consumed.
        jti_expired = "jti-exp-" + uuid4().hex
        self.assertTrue(await store.consume_confirmation_jti(
            issuer="peer-agent",
            audience="equip-mcp",
            jti=jti_expired,
            expires_at=now - timedelta(seconds=5),
            now=now - timedelta(seconds=10),
        ))
        jti_fresh = "jti-fresh-" + uuid4().hex
        self.assertTrue(await store.consume_confirmation_jti(
            issuer="peer-agent",
            audience="equip-mcp",
            jti=jti_fresh,
            expires_at=now + timedelta(minutes=5),
            now=now,
        ))
        async with engine.connect() as conn:
            remaining = set(await conn.scalars(
                sa.select(mcp_confirmation_jtis.c.jti).where(mcp_confirmation_jtis.c.created_by == app_id)
            ))
        self.assertEqual(remaining, {jti_shared, jti_fresh})

        # 3. Inbound audit row with owner_kind='service' persists cleanly to log_tool_audit.
        inv_id = "inv-" + uuid4().hex
        req_id = "req-" + uuid4().hex
        await store.record_inbound_audit(InboundAuditRecord(
            app_name="equip-agent",
            app_version="1.0.0",
            run_no="peer-run-1",
            invocation_id=inv_id,
            related_invocation_id="peer-inv-1",
            owner_kind="service",
            owner_id="svc-scheduler",
            service_name="peer-agent",
            service_version="1.0.0",
            tool_name="get_equipment_status",
            effect="read",
            confirmation_mode="direct",
            operation_id=None,
            request_id=req_id,
            authorization="allowed",
            basis="public_only",
            dispatch="dispatched",
            outcome="success",
            reason=None,
            duration_ms=12,
            upstream_state="completed",
        ))
        async with engine.connect() as conn:
            row = (await conn.execute(
                sa.select(audits).where(audits.c.created_by == app_id, audits.c.invocation_id == inv_id)
            )).one()
        self.assertEqual(row.owner_kind, "service")
        self.assertEqual(row.source, "mcp_inbound")
        self.assertEqual(row.request_id, req_id)
        self.assertEqual(row.related_invocation_id, "peer-inv-1")

    def embedded_mcp_path(self, conn, name):
        config = self.isolated_config(conn, name)
        sql = conn.exec_driver_sql
        command.upgrade(config, "0009_tool_confirmation")
        command.upgrade(config, "0010_embedded_mcp_service")
        command.downgrade(config, "0009_tool_confirmation")
        command.upgrade(config, "0010_embedded_mcp_service")
        # 1. Populated t_mcp_confirmation_jti blocks downgrade.
        sql(f"""INSERT INTO {name}.t_mcp_confirmation_jti
                (created_by, issuer, audience, jti, expires_at)
                VALUES ('app','iss','aud','jti-1', CURRENT_TIMESTAMP + INTERVAL '5 minutes')""")
        with self.assertRaisesRegex(sa.exc.DBAPIError, "embedded MCP confirmation jti data"):
            with conn.begin_nested():
                command.downgrade(config, "0009_tool_confirmation")
        sql(f"DELETE FROM {name}.t_mcp_confirmation_jti")
        # 2. Populated owner_kind='service' audit row blocks downgrade.
        sql(f"""INSERT INTO {name}.log_tool_audit
                (created_by, updated_by, app_name, agent_id, run_no, invocation_id, owner_kind, owner_id,
                 initiator, source, "authorization", dispatch, outcome)
                VALUES ('app','app','app','app','r1','inv1','service','svc-1',
                        'mcp_caller','mcp_inbound','allowed','dispatched','success')""")
        with self.assertRaisesRegex(sa.exc.DBAPIError, "embedded MCP service audit data"):
            with conn.begin_nested():
                command.downgrade(config, "0009_tool_confirmation")
        self.assertEqual(sql(f"SELECT version_num FROM {name}.alembic_version").scalar_one(), "0010_embedded_mcp_service")

    def confirmation_path(self, conn, name):
        config = self.isolated_config(conn, name)
        command.upgrade(config, "0008_knowledge_delivery")
        command.upgrade(config, "head")
        command.downgrade(config, "0008_knowledge_delivery")
        command.upgrade(config, "head")
        sql = conn.exec_driver_sql
        sql(f"""INSERT INTO {name}.t_write_operation
                (created_by, updated_by, session_id, original_run_id, key_digest, operation_id,
                 source_ref, rule_ref, state)
                VALUES ('test','test',1,1,'key','op','local','test','unsent')""")
        with self.assertRaisesRegex(sa.exc.DBAPIError, "tool confirmation data"):
            with conn.begin_nested():
                command.downgrade(config, "0008_knowledge_delivery")
        self.assertEqual(sql(f"SELECT operation_id FROM {name}.t_write_operation").scalar_one(), "op")
        self.assertEqual(sql(f"SELECT version_num FROM {name}.alembic_version").scalar_one(), "0011_native_thinking")

    def knowledge_path(self, conn, name):
        config = self.isolated_config(conn, name)
        sql = conn.exec_driver_sql
        start = "0007_run_observation"
        command.upgrade(config, start)
        sql(f"""INSERT INTO {name}.t_run
                (session_id, run_no, input, input_msg_id, reply_ids, status, created_by, updated_by)
                VALUES (1, 'old', 'legacy', 'message', '[]', 4, 'test', 'test')""")
        command.upgrade(config, "head")
        self.assertEqual(sql(f"SELECT input, knowledge_delivery FROM {name}.t_run").all(), [("legacy", None)])
        command.downgrade(config, start)
        self.assertNotIn("knowledge_delivery", {c["name"] for c in sa.inspect(conn).get_columns("t_run", schema=name)})
        command.upgrade(config, "head")
        sql(f"""UPDATE {name}.t_run SET knowledge_delivery =
                '{{"answer":"verified","citations":[],"origins":{{}}}}'""")
        with self.assertRaisesRegex(sa.exc.DBAPIError, "knowledge delivery"):
            with conn.begin_nested():
                command.downgrade(config, start)
        self.assertEqual(sql(f"SELECT knowledge_delivery->>'answer' FROM {name}.t_run").scalar_one(), "verified")
        self.assertEqual(sql(f"SELECT version_num FROM {name}.alembic_version").scalar_one(), "0011_native_thinking")

    def isolated_config(self, conn, name):
        config = migration_config("agent_app", None)
        config.attributes.update(connection=conn, schema=name)

        @sa.event.listens_for(conn, "before_cursor_execute", retval=True)
        def isolate_schema(connection, cursor, statement, parameters, context, executemany):
            # The published revisions include both DDL and literal qualified SQL.
            return statement.replace("agent_app.", name + "."), parameters

        return config

    def upgrade_path(self, conn, name, start):
        config = self.isolated_config(conn, name)
        if start:
            command.upgrade(config, start)
            self.assertEqual(conn.exec_driver_sql(f"SELECT version_num FROM {name}.alembic_version").all(),
                             [(start,)])
        command.upgrade(config, "head")
        self.assertEqual(conn.exec_driver_sql(f"SELECT version_num FROM {name}.alembic_version").all(),
                         [("0011_native_thinking",)])
        inspector = sa.inspect(conn)
        self.assertEqual(set(inspector.get_table_names(schema=name)), {
            "t_session", "t_run", "log_session_event", "t_context_fragment", "t_run_observation",
            "log_run_step", "log_tool_audit", "t_write_operation", "t_tool_confirmation", "log_tool_confirmation",
            "t_mcp_confirmation_jti", "t_thinking_segment", "t_thinking_part", "alembic_version",
        })
        self.assertIn("internal_reason", {c["name"] for c in inspector.get_columns("t_run", schema=name)})
