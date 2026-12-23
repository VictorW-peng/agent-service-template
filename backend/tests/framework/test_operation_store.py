import asyncio
import unittest
from dataclasses import replace
from datetime import UTC, datetime, timedelta

from app.framework.db.store import Store
from app.framework.runtime.contracts import AuditRecord, Owner
from app.framework.runtime.errors import Missing
from support.store_fixture import make_store_engine


class OperationStoreTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        engine = await make_store_engine()
        self.addAsyncCleanup(engine.dispose)
        self.app = Store(engine, "app")
        self.owner = Owner(app_id="app", kind="user", user_id="alice")
        self.store = self.app.for_owner(self.owner)
        ids = await self.store.accept("report")
        self.rid = ids["run_id"]
        self.sid = ids["session_id"]
        await self.store.append(self.rid, "run.started", {})
        self.audit = AuditRecord(
            **ids, app_name="app", app_version=None, agent_id="app", invocation_id="inv",
            initiator="business", source="local", authorization="allowed", basis="ok",
            dispatch="uncertain", outcome="pending",
        )
        await self.store.prepare_audit(self.audit)

    async def request(self):
        await self.store.open_confirmation(
            self.rid, "cid", invocation_id="inv", binding_digest="digest",
            preview=dict(action="report", target="device", parameters={}, impact="create ticket"),
            expires_at=datetime.now(UTC) + timedelta(seconds=60),
        )

    async def test_owned_decision_is_atomic_and_repeatable(self):
        await self.request()
        snapshot, _ = await self.store.snapshot(self.sid)
        self.assertEqual(snapshot["runs"][0]["pending_confirmation"]["confirmation_id"], "cid")
        other = self.app.for_owner(replace(self.owner, user_id="bob"))
        with self.assertRaises(Missing):
            await other.resolve_confirmation(self.rid, "cid", "approve")
        results = await asyncio.gather(*(self.store.resolve_confirmation(self.rid, "cid", decision)
                                         for decision in ("approve", "reject", "approve")))
        self.assertEqual(results[0], results[2])
        self.assertEqual(results[0]["resolution"], "approved")
        self.assertEqual(results[0], results[1])
        run, events = await self.store.run_snapshot(self.rid)
        self.assertIsNone(run["pending_confirmation"])
        self.assertEqual(run["confirmations"], [results[0]])
        self.assertEqual([e.event_type for e in events][-2:], ["confirmation.requested", "confirmation.resolved"])

    async def test_stop_invalidates_before_stopping(self):
        await self.request()
        await self.store.stop(self.rid)
        run, events = await self.store.run_snapshot(self.rid)
        self.assertEqual(run["confirmations"][0]["reason"], "stopped")
        self.assertEqual([e.event_type for e in events][-2:], ["confirmation.resolved", "run.stopping"])
        self.assertEqual([e.seq for e in events], list(range(1, len(events) + 1)))

    async def test_only_approved_binding_can_arm_once_and_settlement_survives_retry(self):
        from app.framework.runtime.errors import StorageError

        store = self.store
        write = await store.reserve_write(self.rid, "inv", key_digest="alarm", source_ref="local", rule_ref="report")
        operation_id = write["operation_id"]
        await store.open_confirmation(
            self.rid, "cid", invocation_id="inv", binding_digest="digest", operation_id=operation_id,
            preview=dict(action="report", target="device", parameters={}, impact="create ticket"),
            expires_at=datetime.now(UTC) + timedelta(seconds=60),
        )

        async def arm(digest):
            await store.arm_dispatch(self.rid, "inv", confirmation_id="cid", binding_digest=digest,
                                     operation_id=operation_id, bound_digest="content")
        with self.assertRaises(StorageError):
            await arm("digest")
        await store.resolve_confirmation(self.rid, "cid", "approve")
        with self.assertRaises(StorageError):
            await arm("wrong")
        await arm("digest")
        with self.assertRaises(StorageError):
            await arm("digest")
        await store.finish_audit(replace(self.audit, dispatch="dispatched", outcome="success", upstream_state="completed"))
        self.assertEqual((await store.run_snapshot(self.rid))[0]["confirmations"][0]["execution"], "completed")
        await store.finish(self.rid, "failed")
        retry = (await store.retry(self.rid))["run_id"]
        await store.append(retry, "run.started", {})
        await store.prepare_audit(replace(self.audit, run_id=retry, invocation_id="again"))
        found = await store.reserve_write(retry, "again", key_digest="alarm", source_ref="local", rule_ref="report")
        self.assertEqual((found["operation_id"], found["state"]), (operation_id, "completed"))
