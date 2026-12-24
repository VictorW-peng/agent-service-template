"""Store-level confirmation recovery. Set STORE_TEST_POSTGRESQL_URL only for a migrated test DB."""
import asyncio
import os
import tempfile
import unittest
from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

import sqlalchemy as sa

from app.framework.db.connection import create_engine
from app.framework.db.schema import audits, confirmation_audits, confirmations, events, runs, sessions, writes
from app.framework.db.sqlite import sqlite_database
from app.framework.db.store import Store
from app.framework.runtime.contracts import AuditRecord, ConfirmationResult, Owner
from app.framework.runtime.errors import Missing, StorageError


@asynccontextmanager
async def database(path):
    if url := os.getenv("STORE_TEST_POSTGRESQL_URL"):
        engine = create_engine(url)
        try:
            yield engine
        finally:
            await engine.dispose()
    else:
        async with sqlite_database(sa.MetaData(), path) as (engine, _):
            yield engine


async def cleanup(app):
    async with app.engine.begin() as conn:
        for table in (confirmation_audits, audits, confirmations, writes, events, runs, sessions):
            await conn.execute(table.delete().where(table.c.created_by == app.app_id))


def owner(app, user="alice"):
    return app.for_owner(Owner(app_id=app.app_id, kind="user", user_id=user))


async def prepare(app):
    store = owner(app)
    ids = await store.accept("report")
    await store.append(ids["run_id"], "run.started", {})
    audit = AuditRecord(**ids, app_name="test", app_version=None, agent_id=app.app_id,
                        invocation_id=uuid4().hex, initiator="business", source="local",
                        effect="write", confirmation_mode="confirm", authorization="allowed", basis="ok",
                        dispatch="uncertain", outcome="pending")
    await store.prepare_audit(audit)
    write = await store.reserve_write(audit.run_id, audit.invocation_id, key_digest="alarm",
                                      source_ref="local", rule_ref="report")
    return audit, write["operation_id"]


async def request(store, audit, operation):
    cid = uuid4().hex
    await store.open_confirmation(
        audit.run_id, cid, invocation_id=audit.invocation_id, binding_digest="digest",
        operation_id=operation, expires_at=datetime.now(UTC) + timedelta(minutes=10),
        preview=dict(action="report", target="alarm", parameters={}, impact="ticket"),
    )
    return cid


async def arm(store, audit, operation, cid):
    await store.arm_dispatch(audit.run_id, audit.invocation_id, operation_id=operation,
                             confirmation_id=cid, binding_digest="digest", bound_digest="content")


async def restricted(app, table, audit):
    async with app.engine.connect() as conn:
        return (await conn.execute(sa.select(table).where(
            table.c.created_by == app.app_id, table.c.invocation_id == audit.invocation_id))).one()


class OperationRecoveryTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.path = Path(self.enterContext(tempfile.TemporaryDirectory())) / "app.db"
        engine = await self.enterAsyncContext(database(self.path))
        self.app = Store(engine, "recover-" + uuid4().hex)
        self.addAsyncCleanup(cleanup, self.app)
        self.store = owner(self.app)
        self.audit, self.op = await prepare(self.app)
        self.rid = self.audit.run_id

    async def test_restart_closes_unsent_audit_without_guessing_legacy_dispatch(self):
        legacy = replace(self.audit, invocation_id="legacy", effect=None, confirmation_mode=None)
        direct = replace(self.audit, invocation_id="read", effect="read", confirmation_mode="direct")
        await self.store.prepare_audit(legacy)
        await self.store.prepare_audit(direct)
        await self.store.finish(self.rid, "failed")
        await Store(self.app.engine, "another-" + uuid4().hex).recover()
        self.assertEqual((await restricted(self.app, audits, self.audit)).outcome, "pending")
        await self.app.recover()
        row = await restricted(self.app, audits, self.audit)
        self.assertEqual((row.dispatch, row.outcome), ("not_sent", "not_executed"))
        for untouched in (legacy, direct):
            row = await restricted(self.app, audits, untouched)
            self.assertEqual((row.dispatch, row.outcome), ("uncertain", "pending"))

    async def test_armed_write_on_terminal_run_requires_verification_after_restart(self):
        cid = await request(self.store, self.audit, self.op)
        await self.store.resolve_confirmation(self.rid, cid, "approve")
        await arm(self.store, self.audit, self.op, cid)
        await self.store.finish(self.rid, "failed")
        events_before = await self.store.events(self.audit.session_id, 0)
        await self.app.recover()
        run, _ = await self.store.run_snapshot(self.rid)
        self.assertEqual(run["confirmations"][0]["execution"], "unknown")
        row = await restricted(self.app, audits, self.audit)
        self.assertEqual((row.dispatch, row.outcome), ("uncertain", "unknown"))
        self.assertIsNone(row.upstream_state)
        self.assertEqual(events_before, await self.store.events(self.audit.session_id, 0))
        retry = (await self.store.retry(self.rid))["run_id"]
        await self.store.append(retry, "run.started", {})
        await self.store.prepare_audit(replace(self.audit, run_id=retry, invocation_id="retry"))
        found = await self.store.reserve_write(retry, "retry", key_digest="alarm", source_ref="local", rule_ref="report")
        self.assertEqual((found["operation_id"], found["state"]), (self.op, "unknown"))
        with self.assertRaises(StorageError):
            await self.store.arm_dispatch(retry, "retry", operation_id=self.op, bound_digest="content")

    async def test_late_settlement_updates_unknown_history_once(self):
        cid = await request(self.store, self.audit, self.op)
        await self.store.resolve_confirmation(self.rid, cid, "approve")
        await arm(self.store, self.audit, self.op, cid)
        await self.store.finish(self.rid, "stopped")
        before, _ = await self.store.run_snapshot(self.rid)
        self.assertEqual(before["confirmations"][0]["execution"], "unknown")

        final = replace(self.audit, dispatch="dispatched", outcome="success", upstream_state="completed")
        accepted = ConfirmationResult(executed_at=datetime(2026, 1, 2, 8, 30, tzinfo=UTC), result_summary="已提交，待审批")
        await self.store.finish_audit(final, confirmation=accepted)
        await self.store.finish_audit(final, confirmation=replace(accepted, result_summary="duplicate"))
        run, _ = await self.store.run_snapshot(self.rid)
        item, = run["confirmations"]
        self.assertEqual((run["status"], item["execution"]), ("stopped", "completed"))
        self.assertEqual(item["executed_at"], "2026-01-02T08:30:00+00:00")
        self.assertEqual(item["result_summary"], "已提交，待审批")

    async def test_read_approval_only_becomes_unknown_after_consumption(self):
        for invocation in ("consumed", "unused"):
            audit = replace(self.audit, invocation_id=invocation, effect="read")
            await self.store.prepare_audit(audit)
            cid = await request(self.store, audit, None)
            await self.store.resolve_confirmation(self.rid, cid, "approve")
            if invocation == "consumed":
                await arm(self.store, audit, None, cid)
        await self.store.finish(self.rid, "failed")
        run, _ = await self.store.run_snapshot(self.rid)
        self.assertEqual([item["execution"] for item in run["confirmations"]], ["unknown", "not_sent"])
        final = replace(self.audit, invocation_id="consumed", effect="read", dispatch="dispatched", outcome="success")
        await self.store.finish_audit(final)
        await self.store.finish_audit(replace(final, outcome="failed"))
        for _ in range(2):
            await self.app.recover()
            run, _ = await self.store.run_snapshot(self.rid)
            self.assertEqual([item["execution"] for item in run["confirmations"]], ["completed", "not_sent"])
            self.assertEqual([item["resolution"] for item in run["confirmations"]], ["approved", "approved"])

    async def test_concurrent_matching_decisions_consume_one_permit(self):
        await self.race("approve")

    async def test_concurrent_opposite_decisions_preserve_the_winner(self):
        await self.race("reject")

    async def race(self, other):
        cid = await request(self.store, self.audit, self.op)
        entries = [self.store, owner(self.app)]
        with self.assertRaises(Missing):
            await owner(self.app, "bob").resolve_confirmation(self.rid, cid, "approve")
        writes_received = []

        async def decide(store, decision):
            result = await store.resolve_confirmation(self.rid, cid, decision)
            try:
                await arm(store, self.audit, self.op, cid)
            except StorageError:
                return result
            writes_received.append(self.op)
            await store.finish_audit(replace(self.audit, dispatch="dispatched", outcome="success",
                                             upstream_state="completed"))
            return result

        first, second = await asyncio.gather(decide(entries[0], "approve"), decide(entries[1], other))
        winner = first["resolution"]
        self.assertEqual(second["resolution"], winner)
        self.assertIn(winner, ("approved", "rejected") if other == "reject" else ("approved",))
        run, history = await self.store.run_snapshot(self.rid)
        self.assertEqual([item["resolution"] for item in run["confirmations"]], [winner])
        self.assertEqual([event.event_type for event in history].count("confirmation.resolved"), 1)
        row = await restricted(self.app, confirmation_audits, self.audit)
        self.assertEqual((row.resolution, row.decider_id), (winner, "alice"))
        self.assertEqual(row.consumed_at is not None, winner == "approved")
        self.assertEqual(writes_received, [self.op] if winner == "approved" else [])

    async def test_restart_after_purge_closes_rolled_back_settlement(self):
        cid = await request(self.store, self.audit, self.op)
        await self.store.resolve_confirmation(self.rid, cid, "approve")
        await arm(self.store, self.audit, self.op, cid)
        final = replace(self.audit, dispatch="dispatched", outcome="success", upstream_state="completed")
        with patch("app.framework.db.operations.settle", side_effect=StorageError()), self.assertRaises(StorageError):
            await self.store.finish_audit(final)
        await self.store.finish(self.rid, "failed")
        await self.store.delete(self.audit.session_id)
        await self.app.purge(self.audit.session_id)
        before = await restricted(self.app, audits, self.audit)
        self.assertEqual((before.dispatch, before.outcome), ("uncertain", "pending"))
        decision = await restricted(self.app, confirmation_audits, self.audit)
        self.assertEqual((decision.confirmation_id, decision.decider_id, decision.resolution), (cid, "alice", "approved"))
        self.assertIsNotNone(decision.consumed_at)
        for _ in range(2):
            async with database(self.path) as engine:
                app = Store(engine, self.app.app_id)
                await app.recover()
                row = await restricted(app, audits, self.audit)
                self.assertEqual((row.dispatch, row.outcome, row.upstream_state), ("uncertain", "unknown", None))
                self.assertEqual((row.owner_id, row.run_no, row.operation_id), ("alice", self.rid, self.op))
                self.assertEqual(row.dispatch_reserved_at, before.dispatch_reserved_at)
                self.assertEqual(await restricted(app, confirmation_audits, self.audit), decision)
                with self.assertRaises(Missing):
                    await owner(app).snapshot(self.audit.session_id)

    async def test_purge_racing_late_receipt_preserves_only_matching_audits(self):
        cid = await request(self.store, self.audit, self.op)
        await self.store.resolve_confirmation(self.rid, cid, "approve")
        await arm(self.store, self.audit, self.op, cid)
        await self.store.finish(self.rid, "failed")
        sid = self.audit.session_id
        await self.store.delete(sid)
        with self.assertRaises(Missing):
            await self.store.snapshot(sid)
        final = replace(self.audit, dispatch="dispatched", outcome="success", upstream_state="completed")
        with self.assertRaises(Missing):
            await owner(self.app, "bob").finish_audit(final)
        with self.assertRaises(Missing):
            await self.store.finish_audit(replace(final, run_id="different"))
        await asyncio.gather(self.app.purge(sid), self.store.finish_audit(final))
        await self.app.recover()
        await self.store.finish_audit(replace(final, outcome="failed"))
        with self.assertRaises(Missing):
            await self.store.retry(self.rid)
        async with self.app.engine.connect() as conn:
            for table in (confirmations, writes, runs, sessions):
                self.assertIsNone(await conn.scalar(sa.select(table.c.id).where(
                    table.c.created_by == self.app.app_id)))
        row = await restricted(self.app, audits, self.audit)
        self.assertEqual((row.operation_id, row.outcome, row.upstream_state), (self.op, "success", "completed"))
        log = await restricted(self.app, confirmation_audits, self.audit)
        self.assertEqual((log.confirmation_id, log.decider_id, log.resolution), (cid, "alice", "approved"))
        self.assertIsNotNone(log.consumed_at)
