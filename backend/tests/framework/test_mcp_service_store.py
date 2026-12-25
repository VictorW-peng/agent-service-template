"""Tests for Alembic 0010 migration, permissions, and DBMCPStore persistence."""
from __future__ import annotations

import asyncio
import tempfile
import unittest
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path

import sqlalchemy as sa
from alembic import command
from sqlalchemy.ext.asyncio import create_async_engine

from app.framework.agentscope.schema import sdk_schema
from app.framework.db.migrations import migration_config
from app.framework.db.schema import audits, mcp_confirmation_jtis, writes
from app.framework.db.sqlite import sqlite_database
from app.framework.mcp_service.store import InboundAuditRecord, MCPStore
from app.framework.runtime.errors import StorageError
from support.migrations import capture_ddl, history_for


class Alembic0010MigrationTests(unittest.TestCase):
    def _setup_0009_sqlite(self):
        engine = sa.create_engine("sqlite://")
        self.addCleanup(engine.dispose)
        conn = engine.connect()
        self.addCleanup(conn.close)
        conn.exec_driver_sql("ATTACH DATABASE ':memory:' AS agent_app")
        history_for("agent_app").get_revision("0001_runs").module.metadata.create_all(conn)
        conn.exec_driver_sql("CREATE TABLE agent_app.alembic_version (version_num TEXT PRIMARY KEY)")
        conn.exec_driver_sql("INSERT INTO agent_app.alembic_version VALUES ('0002_audit_defaults')")
        conn.commit()
        config = migration_config("agent_app", sdk_schema())
        config.attributes["connection"] = conn
        command.upgrade(config, "0009_tool_confirmation")
        conn.commit()
        return conn, config

    def test_0010_upgrade_and_data_preserving_downgrade_on_sqlite(self):
        conn, config = self._setup_0009_sqlite()

        # Before 0010: service owner_kind is rejected by log_tool_audit check constraint.
        with self.assertRaises(sa.exc.IntegrityError):
            conn.execute(sa.text("""
                INSERT INTO agent_app.log_tool_audit (
                    created_by, updated_by, app_name, agent_id, run_no, invocation_id,
                    owner_kind, owner_id, initiator, source, authorization, dispatch, outcome
                ) VALUES (
                    'app1', 'app1', 'demo', 'app1', '-', 'inv-pre',
                    'service', 'svc-a', 'mcp_caller', 'mcp_inbound', 'allowed', 'not_sent', 'not_executed'
                )
            """))
        conn.rollback()

        # Upgrade to 0010.
        command.upgrade(config, "head")
        conn.commit()
        self.assertEqual(
            conn.exec_driver_sql("SELECT version_num FROM agent_app.alembic_version").scalar_one(),
            "0010_embedded_mcp_service",
        )
        inspector = sa.inspect(conn)
        self.assertIn("t_mcp_confirmation_jti", inspector.get_table_names(schema="agent_app"))
        pk = inspector.get_pk_constraint("t_mcp_confirmation_jti", schema="agent_app")
        self.assertEqual(pk["constrained_columns"], ["created_by", "issuer", "audience", "jti"])
        indexes = {idx["name"]: idx["column_names"] for idx in inspector.get_indexes("t_mcp_confirmation_jti", schema="agent_app")}
        self.assertEqual(indexes.get("idx_t_mcp_confirmation_jti_expires"), ["created_by", "expires_at"])

        # Empty downgrade back to 0009 succeeds cleanly.
        command.downgrade(config, "0009_tool_confirmation")
        conn.commit()
        inspector = sa.inspect(conn)
        self.assertNotIn("t_mcp_confirmation_jti", inspector.get_table_names(schema="agent_app"))

        # Re-upgrade to 0010 and insert JTI row -> downgrade must refuse to lose data.
        command.upgrade(config, "head")
        conn.commit()
        conn.execute(sa.text("""
            INSERT INTO agent_app.t_mcp_confirmation_jti (created_by, issuer, audience, jti, expires_at)
            VALUES ('app1', 'iss', 'aud', 'jti-1', '2026-12-25 12:00:00')
        """))
        conn.commit()
        with self.assertRaisesRegex(RuntimeError, "jti|MCP"):
            command.downgrade(config, "0009_tool_confirmation")
        conn.rollback()
        self.assertEqual(
            conn.exec_driver_sql("SELECT count(*) FROM agent_app.t_mcp_confirmation_jti").scalar_one(),
            1,
        )

        # Clear JTI row, insert owner_kind='service' audit row -> downgrade must also refuse.
        conn.execute(sa.text("DELETE FROM agent_app.t_mcp_confirmation_jti"))
        conn.execute(sa.text("""
            INSERT INTO agent_app.log_tool_audit (
                created_by, updated_by, app_name, agent_id, run_no, invocation_id,
                owner_kind, owner_id, initiator, source, authorization, dispatch, outcome
            ) VALUES (
                'app1', 'app1', 'demo', 'app1', '-', 'inv-svc',
                'service', 'svc-a', 'mcp_caller', 'mcp_inbound', 'allowed', 'dispatched', 'success'
            )
        """))
        conn.commit()
        with self.assertRaisesRegex(RuntimeError, "service|MCP"):
            command.downgrade(config, "0009_tool_confirmation")
        conn.rollback()
        self.assertEqual(
            conn.exec_driver_sql("SELECT owner_kind FROM agent_app.log_tool_audit WHERE invocation_id='inv-svc'").scalar_one(),
            "service",
        )

        # Remove service audit row -> downgrade succeeds and rejects 'service' again.
        conn.execute(sa.text("DELETE FROM agent_app.log_tool_audit WHERE owner_kind = 'service'"))
        conn.commit()
        command.downgrade(config, "0009_tool_confirmation")
        conn.commit()
        with self.assertRaises(sa.exc.IntegrityError):
            conn.execute(sa.text("""
                INSERT INTO agent_app.log_tool_audit (
                    created_by, updated_by, app_name, agent_id, run_no, invocation_id,
                    owner_kind, owner_id, initiator, source, authorization, dispatch, outcome
                ) VALUES (
                    'app1', 'app1', 'demo', 'app1', '-', 'inv-post',
                    'service', 'svc-a', 'mcp_caller', 'mcp_inbound', 'allowed', 'not_sent', 'not_executed'
                )
            """))
        conn.rollback()

    def test_0010_postgres_offline_ddl_upgrade_and_downgrade(self):
        revision = history_for("agent_app").get_revision("0010_embedded_mcp_service")
        self.assertEqual(revision.down_revision, "0009_tool_confirmation")
        with capture_ddl() as up_out:
            revision.module.upgrade()
        up_ddl = up_out.getvalue()
        self.assertIn("CREATE TABLE agent_app.t_mcp_confirmation_jti", up_ddl)
        self.assertIn("PRIMARY KEY (created_by, issuer, audience, jti)", up_ddl)
        self.assertIn("idx_t_mcp_confirmation_jti_expires", up_ddl)
        self.assertIn("owner_kind IN ('user','development','service')", up_ddl)

        with capture_ddl() as down_out:
            revision.module.downgrade()
        down_ddl = down_out.getvalue()
        self.assertIn("LOCK TABLE agent_app.t_mcp_confirmation_jti", down_ddl)
        self.assertIn("LOCK TABLE agent_app.log_tool_audit", down_ddl)
        self.assertIn("RAISE EXCEPTION", down_ddl)
        self.assertIn("DROP TABLE", down_ddl)
        self.assertIn("owner_kind IN ('user','development')", down_ddl)


class DBMCPStoreTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db_path = Path(self.tmp.name) / "agent.sqlite3"
        self.sdk = sdk_schema().metadata

    async def test_jti_atomic_replay_concurrent_dual_instance_and_expired_cleanup(self):
        from app.framework.db.mcp_store import DBMCPStore

        async with sqlite_database(self.sdk, self.db_path) as (engine_a, url):
            engine_b = create_async_engine(
                url,
                connect_args={"timeout": 5},
                execution_options={"schema_translate_map": {"agent_app": None}},
            )
            self.addAsyncCleanup(engine_b.dispose)

            store_a = DBMCPStore(engine_a, "app-shared")
            store_b = DBMCPStore(engine_b, "app-shared")
            store_other_app = DBMCPStore(engine_a, "app-other")
            self.assertIsInstance(store_a, MCPStore)

            t0 = datetime(2026, 12, 25, 12, 0, tzinfo=UTC)
            exp_short = t0 + timedelta(seconds=30)
            exp_long = t0 + timedelta(seconds=300)

            # First consume succeeds on instance A; replay on instance A and instance B both return False.
            self.assertTrue(
                await store_a.consume_confirmation_jti(
                    issuer="iss-1", audience="aud-1", jti="jti-once", expires_at=exp_short, now=t0
                )
            )
            self.assertFalse(
                await store_a.consume_confirmation_jti(
                    issuer="iss-1", audience="aud-1", jti="jti-once", expires_at=exp_short, now=t0 + timedelta(seconds=1)
                )
            )
            self.assertFalse(
                await store_b.consume_confirmation_jti(
                    issuer="iss-1", audience="aud-1", jti="jti-once", expires_at=exp_short, now=t0 + timedelta(seconds=2)
                )
            )

            # Different app_id / issuer / audience are isolated.
            self.assertTrue(
                await store_other_app.consume_confirmation_jti(
                    issuer="iss-1", audience="aud-1", jti="jti-once", expires_at=exp_long, now=t0
                )
            )
            self.assertTrue(
                await store_a.consume_confirmation_jti(
                    issuer="iss-2", audience="aud-1", jti="jti-once", expires_at=exp_long, now=t0
                )
            )
            self.assertTrue(
                await store_a.consume_confirmation_jti(
                    issuer="iss-1", audience="aud-2", jti="jti-once", expires_at=exp_long, now=t0
                )
            )

            # Concurrent race across two engines sharing the same DB: exactly 1 succeeds.
            results = await asyncio.gather(
                store_a.consume_confirmation_jti(
                    issuer="iss-1", audience="aud-1", jti="jti-race", expires_at=exp_long, now=t0
                ),
                store_b.consume_confirmation_jti(
                    issuer="iss-1", audience="aud-1", jti="jti-race", expires_at=exp_long, now=t0
                ),
                store_a.consume_confirmation_jti(
                    issuer="iss-1", audience="aud-1", jti="jti-race", expires_at=exp_long, now=t0
                ),
                store_b.consume_confirmation_jti(
                    issuer="iss-1", audience="aud-1", jti="jti-race", expires_at=exp_long, now=t0
                ),
            )
            self.assertEqual(results.count(True), 1)
            self.assertEqual(results.count(False), 3)

            # Offset timezone is normalized to UTC and expired rows (expires_at <= now) are purged on next consume.
            t_later = datetime(2026, 12, 25, 20, 1, tzinfo=timezone(timedelta(hours=8)))  # 12:01 UTC (> exp_short)
            self.assertTrue(
                await store_b.consume_confirmation_jti(
                    issuer="iss-1",
                    audience="aud-1",
                    jti="jti-fresh",
                    expires_at=t_later + timedelta(seconds=60),
                    now=t_later,
                )
            )
            async with engine_a.connect() as conn:
                rows = (
                    await conn.execute(
                        sa.select(mcp_confirmation_jtis.c.issuer, mcp_confirmation_jtis.c.audience, mcp_confirmation_jtis.c.jti)
                        .where(mcp_confirmation_jtis.c.created_by == "app-shared")
                    )
                ).all()
            self.assertNotIn(("iss-1", "aud-1", "jti-once"), rows)
            self.assertIn(("iss-1", "aud-1", "jti-race"), rows)
            self.assertIn(("iss-1", "aud-1", "jti-fresh"), rows)

    async def test_record_inbound_audit_persists_without_run_and_never_touches_write_operation(self):
        from app.framework.db.mcp_store import DBMCPStore

        async with sqlite_database(self.sdk, self.db_path) as (engine, _):
            store = DBMCPStore(engine, "app-mcp")
            user_record = InboundAuditRecord(
                app_name="sample-agent",
                app_version="1.0.0",
                run_no="caller-run-1",
                invocation_id="mcp:001",
                related_invocation_id="caller-call-1",
                owner_kind="user",
                owner_id="emp-42",
                service_name="caller-app",
                service_version="1.2.0",
                tool_name="ack_alarm",
                effect="write",
                confirmation_mode="confirm",
                operation_id="op-999",
                request_id="req-abc",
                authorization="allowed",
                basis="access_policy",
                dispatch="dispatched",
                outcome="success",
                reason=None,
                duration_ms=25,
                upstream_state="completed",
            )
            service_record = InboundAuditRecord(
                app_name="sample-agent",
                app_version="1.0.0",
                run_no="-",
                invocation_id="mcp:002",
                related_invocation_id=None,
                owner_kind="service",
                owner_id="unauthenticated",
                service_name=None,
                service_version="1.2.0",
                tool_name="list_alarms",
                effect="read",
                confirmation_mode="direct",
                operation_id=None,
                request_id="req-def",
                authorization="denied",
                basis="delegation",
                dispatch="not_sent",
                outcome="not_executed",
                reason="mcp_unauthenticated",
                duration_ms=2,
                upstream_state="not_sent",
            )
            await store.record_inbound_audit(user_record)
            await store.record_inbound_audit(service_record)

            # Duplicate invocation_id fails cleanly with StorageError.
            with self.assertRaises(StorageError):
                await store.record_inbound_audit(user_record)

            async with engine.connect() as conn:
                rows = (
                    await conn.execute(
                        sa.select(
                            audits.c.created_by,
                            audits.c.agent_id,
                            audits.c.run_no,
                            audits.c.invocation_id,
                            audits.c.related_invocation_id,
                            audits.c.owner_kind,
                            audits.c.owner_id,
                            audits.c.initiator,
                            audits.c.source,
                            audits.c.service_name,
                            audits.c.service_version,
                            audits.c.tool_name,
                            audits.c.effect,
                            audits.c.confirmation_mode,
                            audits.c.operation_id,
                            audits.c.request_id,
                            audits.c.authorization,
                            audits.c.dispatch,
                            audits.c.outcome,
                            audits.c.reason,
                            audits.c.upstream_state,
                        ).order_by(audits.c.id)
                    )
                ).mappings().all()
                write_count = (await conn.execute(sa.select(sa.func.count()).select_from(writes))).scalar_one()

            self.assertEqual(write_count, 0)
            self.assertEqual(len(rows), 2)
            self.assertEqual(rows[0]["source"], "mcp_inbound")
            self.assertEqual(rows[0]["initiator"], "mcp_caller")
            self.assertEqual(rows[0]["owner_kind"], "user")
            self.assertEqual(rows[0]["owner_id"], "emp-42")
            self.assertEqual(rows[0]["invocation_id"], "mcp:001")
            self.assertEqual(rows[0]["related_invocation_id"], "caller-call-1")
            self.assertEqual(rows[0]["operation_id"], "op-999")
            self.assertEqual(rows[0]["request_id"], "req-abc")
            self.assertEqual(rows[1]["owner_kind"], "service")
            self.assertEqual(rows[1]["owner_id"], "unauthenticated")
            self.assertEqual(rows[1]["reason"], "mcp_unauthenticated")
