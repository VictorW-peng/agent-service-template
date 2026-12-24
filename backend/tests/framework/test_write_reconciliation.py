import unittest
from dataclasses import replace
from time import monotonic
from types import SimpleNamespace
from uuid import uuid4

from app.framework.db.store import Store
from app.framework.runtime.contracts import (
    AuditRecord, BoundCall, OperationKey, Owner, Preview, Principal, WriteEvidence, operation_digest,
)
from app.framework.runtime.errors import OperationNotExecuted
from app.framework.runtime.operations import RunOperations
from support.store_fixture import make_store_engine


class WriteReconciliationTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        engine = await make_store_engine()
        self.addAsyncCleanup(engine.dispose)
        owner = Owner(app_id="app", kind="user", user_id="alice")
        self.app = Store(engine, "app")
        self.store = self.app.for_owner(owner)
        self.access = SimpleNamespace(owner=owner, principal=Principal(user_id="alice"), check_active=lambda: None)
        self.sent = []
        self.queries = []
        self.origins = []
        self.answer = None
        self.receipt = None
        await self.start()

    async def start(self, *, retry=False):
        if retry:
            await self.store.finish(self.rid, "failed")
            ids = await self.store.retry(self.rid)
        else:
            ids = await self.store.accept("report")
            self.original = ids["run_id"]
        self.rid = ids["run_id"]
        self.sid = ids["session_id"]
        await self.store.append(self.rid, "run.started", {})

        async def approve(cid, **kwargs):
            await self.store.open_confirmation(self.rid, cid, **kwargs)
            await self.store.resolve_confirmation(self.rid, cid, "approve")
            self.ops.wake(cid)

        self.ops = RunOperations(self.store, self.access, self.rid, self.original, None,
                                 monotonic() + 20, 5, 2, 1, lambda: False, lambda: None, approve)

    async def invoke(self, alarm, *, state="completed", reconcile=False, tool="report", confirm=False):
        audit = AuditRecord(
            run_id=self.rid, session_id=self.sid, app_name="app", app_version=None, agent_id="app",
            invocation_id=uuid4().hex, initiator="business", source="local", authorization="allowed",
            basis="ok", dispatch="uncertain", outcome="pending",
        )

        async def allowed():
            pass

        async def lookup(call, row, namespace):
            self.queries.append(row["operation_id"])
            self.origins.append((row["source_ref"], row["rule_ref"]))
            query = replace(audit, invocation_id=uuid4().hex, effect="read", operation_id=row["operation_id"],
                            related_invocation_id=row["last_invocation_id"])
            await self.store.prepare_audit(query)
            if callable(self.answer):
                self.answer = await self.answer()
            if isinstance(self.answer, Exception):
                await self.store.finish_audit(replace(query, dispatch="dispatched", outcome="failed"))
                raise self.answer
            await self.store.finish_audit(replace(query, dispatch="dispatched", outcome="success",
                                                  upstream_state=self.answer.state if self.answer else None))
            return self.answer

        policy = SimpleNamespace(kind="write", confirmation="confirm" if confirm else "direct",
                                 recheck=None, receipt=self.receipt,
                                 describe=lambda ctx: Preview("report", alarm, {}, "ticket"),
                                 identify=lambda ctx: OperationKey("report", ctx.arguments["alarm"]))
        call = BoundCall(invocation_id=audit.invocation_id, initiator="business", source=("local", tool),
                         arguments=dict(alarm=alarm), policy=policy, authorize=lambda: self.store.prepare_audit(audit),
                         revalidate=allowed, check_active=lambda: None, lookup=lookup)
        async with self.ops.execute(call) as permit:
            if permit.restored:
                await self.store.finish_audit(replace(audit, dispatch="not_sent", outcome="not_executed"))
                return permit.result
            await permit.arm()
            if state is None:
                await self.store.finish_audit(replace(audit, dispatch="not_sent", outcome="not_executed"))
                return permit.operation_id
            permit.claim(lambda: self.sent.append((alarm, permit.operation_id)))
            permit.evidence = WriteEvidence(state, "return")
            await self.store.finish_audit(replace(audit, dispatch="dispatched", outcome="success", upstream_state=state))
            if reconcile:
                await permit.reconcile()
                return permit.result
            return permit.operation_id

    async def legacy_attempt(self, *, dispatch="dispatched", outcome="unknown", upstream_state=None):
        audit = AuditRecord(
            run_id=self.rid, session_id=self.sid, app_name="app", app_version=None, agent_id="app",
            invocation_id=uuid4().hex, initiator="business", source="local", tool_name="report",
            authorization="allowed", basis="ok", dispatch="uncertain", outcome="pending",
        )
        await self.store.prepare_audit(audit)
        await self.store.finish_audit(replace(audit, dispatch=dispatch, outcome=outcome, upstream_state=upstream_state))
        await self.start(retry=True)

    async def test_legacy_handoff_blocks_retry_and_archive_but_not_reads_or_new_questions(self):
        await self.legacy_attempt()
        for _ in range(2):
            with self.assertRaises(OperationNotExecuted) as caught:
                await self.invoke("A")
            self.assertEqual(caught.exception.kind, "unknown")
            async with self.ops.transaction(readonly=True):
                pass
            with self.assertRaises(OperationNotExecuted) as archive:
                async with self.ops.transaction(readonly=False):
                    self.fail("unresolved legacy handoff")
            self.assertEqual(archive.exception.kind, "write_blocked")
            with self.assertRaises(OperationNotExecuted) as later:
                await self.invoke("B")
            self.assertEqual(later.exception.kind, "write_blocked")
            await self.start(retry=True)
        self.assertEqual((self.sent, self.queries), ([], []))
        await self.store.finish(self.rid, "failed")
        await self.start()
        await self.invoke("A")
        self.assertEqual(len(self.sent), 1)

    async def test_legacy_unsent_is_not_a_handoff(self):
        await self.legacy_attempt(dispatch="not_sent", outcome="not_executed")
        await self.legacy_attempt(outcome="failed", upstream_state="not_sent")
        await self.invoke("A")
        self.assertEqual(len(self.sent), 1)

    async def test_completed_writes_are_independent_of_call_order_and_question_text(self):
        first = await self.invoke("A")
        second = await self.invoke("B")
        self.assertNotEqual(first, second)
        await self.start(retry=True)
        for alarm in ("B", "A"):
            with self.assertRaises(OperationNotExecuted) as caught:
                await self.invoke(alarm)
            self.assertEqual(caught.exception.kind, "already_completed")
        self.assertEqual(self.sent, [("A", first), ("B", second)])
        await self.start()
        self.assertNotEqual(await self.invoke("A"), first)

    async def test_retry_restores_only_the_newly_authorized_receipt(self):
        operation = await self.invoke("A")
        await self.start(retry=True)
        self.receipt = SimpleNamespace(restore=lambda ctx, evidence: (ctx.operation_id, evidence.value))
        self.answer = WriteEvidence("completed", "receipt", value="safe")
        self.assertEqual(await self.invoke("A"), (operation, "safe"))
        self.assertEqual(self.queries, [operation])
        self.assertEqual(self.sent, [("A", operation)])

    async def test_lost_response_can_be_resolved_before_the_next_write(self):
        self.receipt = SimpleNamespace(restore=lambda ctx, evidence: evidence.value)
        self.answer = WriteEvidence("completed", "receipt", value="ticket")
        self.assertEqual(await self.invoke("A", state="unknown", reconcile=True), "ticket")
        self.assertEqual(self.queries, [self.sent[0][1]])
        await self.invoke("B")
        self.assertEqual([alarm for alarm, _ in self.sent], ["A", "B"])

    async def test_new_key_or_tool_cannot_bypass_an_unverified_previous_write(self):
        first = await self.invoke("A", state="unknown")
        await self.start(retry=True)
        with self.assertRaises(OperationNotExecuted) as caught:
            await self.invoke("B", tool="another")
        self.assertEqual(caught.exception.kind, "unknown")
        self.assertEqual(self.queries, [first])
        with self.assertRaises(OperationNotExecuted) as caught:
            await self.invoke("C")
        self.assertEqual(caught.exception.kind, "write_blocked")
        self.assertEqual(self.sent, [("A", first)])

    async def test_verified_not_sent_preserves_the_registered_content_for_retry(self):
        self.answer = WriteEvidence("not_sent", "receipt")
        with self.assertRaises(OperationNotExecuted) as caught:
            await self.invoke("A", state="unknown", reconcile=True)
        self.assertEqual(caught.exception.kind, "not_sent")
        await self.start(retry=True)
        with self.assertRaises(OperationNotExecuted) as caught:
            await self.invoke("A", tool="different")
        self.assertEqual(caught.exception.kind, "changed")
        self.assertEqual(await self.invoke("A"), self.sent[0][1])

    async def test_current_reconciliation_distinguishes_upstream_rejection_from_user_refusal(self):
        self.answer = WriteEvidence("rejected", "receipt")
        with self.assertRaises(OperationNotExecuted) as caught:
            await self.invoke("A", state="unknown", reconcile=True)
        self.assertEqual(caught.exception.kind, "upstream_rejected")
        await self.invoke("B")
        self.assertEqual([alarm for alarm, _ in self.sent], ["A", "B"])

    async def test_only_a_new_attempt_with_explicit_permission_can_retry_a_rejected_write(self):
        operation = await self.invoke("A", state="rejected")
        self.answer = WriteEvidence("rejected", "receipt", resubmission_allowed=True)
        with self.assertRaises(OperationNotExecuted) as caught:
            await self.invoke("A")
        self.assertEqual(caught.exception.kind, "upstream_rejected")
        await self.start(retry=True)
        self.answer = WriteEvidence("rejected", "receipt")
        with self.assertRaises(OperationNotExecuted) as caught:
            await self.invoke("A")
        self.assertEqual(caught.exception.kind, "upstream_rejected")
        await self.start(retry=True)
        self.answer = WriteEvidence("rejected", "receipt", resubmission_allowed=True)
        self.assertEqual(await self.invoke("A"), operation)
        self.assertEqual(self.sent, [("A", operation), ("A", operation)])

    async def test_a_new_attempt_cannot_archive_results_before_resolving_an_unknown_write(self):
        await self.invoke("A", state="unknown")
        await self.start(retry=True)
        async with self.ops.transaction(readonly=True):
            pass
        with self.assertRaises(OperationNotExecuted) as caught:
            async with self.ops.transaction(readonly=False):
                self.fail("a pending operation requires verification before archive")
        self.assertEqual(caught.exception.kind, "unknown")

    async def test_never_dispatched_content_can_be_rebound_to_a_new_receipt_source(self):
        first = await self.invoke("A", state=None)
        await self.start(retry=True)
        self.assertEqual(await self.invoke("A", tool="new"), first)
        await self.start(retry=True)
        with self.assertRaises(OperationNotExecuted) as caught:
            await self.invoke("A", tool="new")
        self.assertEqual(caught.exception.kind, "already_completed")
        source = ("local", "new")
        self.assertEqual(self.origins, [(operation_digest(source), operation_digest(source, None, "report"))])

    async def test_a_later_local_abort_cannot_erase_an_earlier_remote_binding(self):
        await self.invoke("A", state="not_sent")
        await self.start(retry=True)
        await self.invoke("A", state=None)
        await self.start(retry=True)
        with self.assertRaises(OperationNotExecuted) as caught:
            await self.invoke("A", tool="different")
        self.assertEqual(caught.exception.kind, "changed")

    async def test_a_receipt_from_another_owner_cannot_settle_an_unverified_operation(self):
        operation = await self.invoke("A", state="unknown")
        row, = await self.store.unverified_writes(self.rid)
        other = self.app.for_owner(replace(self.access.owner, user_id="bob"))
        ids = await other.accept("report")
        await other.append(ids["run_id"], "run.started", {})
        audit = AuditRecord(
            **ids, app_name="app", app_version=None, agent_id="app", invocation_id="other",
            initiator="business", source="local", authorization="allowed", basis="ok",
            dispatch="uncertain", outcome="pending", operation_id=operation, effect="read",
            related_invocation_id=row["last_invocation_id"],
        )
        await other.prepare_audit(audit)
        await other.finish_audit(replace(audit, dispatch="dispatched", outcome="success", upstream_state="completed"))
        self.assertEqual(await self.store.unverified_writes(self.rid), [row])

    async def test_retry_after_lookup_timeout_updates_only_the_original_confirmation_execution(self):
        self.answer = TimeoutError()
        with self.assertRaises(OperationNotExecuted) as caught:
            await self.invoke("A", state="unknown", reconcile=True, confirm=True)
        self.assertEqual(caught.exception.kind, "unknown")
        await self.start(retry=True)
        before, events = await self.store.run_snapshot(self.original)
        original, = before["confirmations"]
        self.assertEqual((original["resolution"], original["execution"]), ("approved", "unknown"))

        self.answer = WriteEvidence("completed", "receipt", value="private")
        with self.assertRaises(OperationNotExecuted) as caught:
            await self.invoke("A", confirm=True)
        self.assertEqual(caught.exception.kind, "already_completed")
        self.assertEqual(caught.exception.receipt, self.answer)
        self.assertEqual(len(self.sent), 1)
        self.assertEqual(self.queries, [self.sent[0][1]] * 2)
        after, replayed = await self.store.run_snapshot(self.original)
        self.assertEqual(after["confirmations"], [dict(original, execution="completed")])
        self.assertEqual(replayed, events)
        self.assertEqual((await self.store.run_snapshot(self.rid))[0]["confirmations"], [])

    async def test_receipt_lookup_cannot_reuse_the_original_write_permit(self):
        writes = []

        async def lookup():
            async with self.ops.transaction(readonly=False):
                writes.append("unexpected")
            return None

        self.answer = lookup
        with self.assertRaises(OperationNotExecuted) as caught:
            await self.invoke("A", state="unknown", reconcile=True)
        self.assertEqual(caught.exception.kind, "unknown")
        self.assertEqual(writes, [])
