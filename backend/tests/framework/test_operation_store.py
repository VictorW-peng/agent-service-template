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

    async def test_wait_serializes_writes_but_does_not_hold_database_or_block_reads(self):
        from types import SimpleNamespace
        from app.framework.runtime.operations import RunOperations
        from app.framework.runtime.contracts import BoundCall, OperationKey, Preview, Principal
        from app.framework.runtime.errors import OperationNotExecuted

        access = SimpleNamespace(owner=self.owner, principal=Principal(user_id="alice"),
                                 check_active=lambda: None, recheck=self.noop)
        requested = asyncio.Event()
        ops = RunOperations(self.store, access, self.rid, self.rid, None,
                            asyncio.get_running_loop().time() + 10, 5, 2, 1,
                            lambda: False, lambda: requested.set(),
                            lambda cid, **kw: self.store.open_confirmation(self.rid, cid, **kw))
        write = SimpleNamespace(kind="write", confirmation="confirm", recheck=None, receipt=None,
                                identify=lambda ctx: OperationKey("report", "A"),
                                describe=lambda ctx: Preview("report", "A", {}, "ticket"))
        call = BoundCall(invocation_id="inv", initiator="business", source=("local", "report"),
                         arguments={}, policy=write, authorize=self.noop, revalidate=self.noop, check_active=lambda: None)

        async def try_call(item):
            async with ops.execute(item):
                return "ready"

        first = asyncio.create_task(try_call(call))
        await asyncio.wait_for(requested.wait(), 2)
        cid = (await self.store.run_snapshot(self.rid))[0]["pending_confirmation"]["confirmation_id"]
        later = replace(call, invocation_id="another", policy=SimpleNamespace(kind="write", confirmation="direct"))
        second = asyncio.create_task(try_call(later))
        read = SimpleNamespace(kind="read", confirmation="direct", recheck=None)
        self.assertEqual(await try_call(replace(call, policy=read)), "ready")
        self.assertFalse(second.done())
        await self.store.resolve_confirmation(self.rid, cid, "reject")
        ops.wake(cid)
        outcomes = await asyncio.gather(first, second, return_exceptions=True)
        self.assertTrue(all(isinstance(exc, OperationNotExecuted) for exc in outcomes))
        self.assertEqual([exc.kind for exc in outcomes], ["rejected", "write_blocked"])

    async def noop(self):
        pass

    async def test_failed_resolution_rolls_back_and_lost_commit_ack_is_read_back(self):
        from sqlalchemy import event
        from app.framework.runtime.access import Access
        from app.framework.runtime.contracts import Login, Principal
        from app.framework.runtime.errors import DatabaseUnavailable, StorageError
        from app.framework.runtime.runs import Runs

        await self.request()
        engine = self.app.engine.sync_engine
        def fail_event(conn, cursor, statement, parameters, context, executemany):
            if "INSERT INTO" in statement and "log_session_event" in statement:
                raise StorageError()
        event.listen(engine, "before_cursor_execute", fail_event)
        try:
            with self.assertRaises(StorageError):
                await self.store.resolve_confirmation(self.rid, "cid", "approve")
        finally:
            event.remove(engine, "before_cursor_execute", fail_event)
        snapshot, _ = await self.store.snapshot(self.sid)
        self.assertEqual(snapshot["cursor"], 3)
        self.assertTrue(snapshot["runs"][0]["pending_confirmation"])
        manager = Runs(self.app, None, type("Reader", (), {"read_replies": None, "title": None})())
        access = Access(owner=self.owner, login=Login(principal=Principal(user_id="alice")), decide=None,
                        timeout=5, recheck_seconds=15)
        user = manager.for_access(access)
        resolve = user.store.resolve_confirmation

        async def lose_response(rid, cid, decision=None):
            view = await resolve(rid, cid, decision)
            if decision:
                raise DatabaseUnavailable()
            return view

        user.store.resolve_confirmation = lose_response
        answer = await user.decide(self.rid, "cid", "approve")
        self.assertEqual(answer["decision"], "approve")
        self.assertEqual((await self.store.snapshot(self.sid))[0]["cursor"], 4)
