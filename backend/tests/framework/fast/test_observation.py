import asyncio
import unittest

from app.framework.runtime.observation import RunObservation


class Recorder:
    def __init__(self):
        self.writes = []

    async def save_observation(self, snapshot, step=None):
        self.writes.append((snapshot, step))


def observe(store, **options):
    return RunObservation(store, app_name="factory", app_version="1.1", template_version="1.0",
                          agent_id="operator", session_id="session", run_id="run", **options)


class ObservationTests(unittest.IsolatedAsyncioTestCase):
    async def test_terminal_without_requests_is_not_zero_usage(self):
        store = Recorder()
        obs = observe(store)
        await obs.end("interrupted")
        await obs.end("completed")
        finished = [item for item, _ in store.writes if item.finished_at]
        self.assertEqual(len(finished), 1)
        snapshot = finished[0]
        self.assertEqual((snapshot.model_calls, snapshot.usage_state, snapshot.input_tokens,
                          snapshot.output_tokens), (0, "none", None, None))
        self.assertTrue(snapshot.details_complete)
        self.assertGreaterEqual(snapshot.duration_ms, 0)

    async def test_concurrent_requests_merge_only_known_values_once(self):
        from app.framework.runtime.errors import BudgetExceeded

        store = Recorder()
        obs = observe(store, token_limit=100)
        obs.configure(99)
        unsent = obs.model({})
        await unsent.close("cancelled")
        first, second = obs.model({"purpose": "inference"}), obs.model({"purpose": "summary"})
        first.sent()
        second.sent()
        second.sent()
        first.usage(80, None)
        second.usage(None, 19)
        second.usage(None, 19)
        with self.assertRaises(BudgetExceeded):
            unsent.check_budget()
        second.usage(None, 18)
        obs.check_budget()
        first.usage(None, 0)
        await second.close("failed")
        await first.close("success")
        await first.close("failed")
        await obs.end("failed")
        last = store.writes[-1][0]
        self.assertEqual((last.model_calls, last.input_tokens, last.output_tokens, last.usage_state),
                         (2, 80, 18, "partial"))
        steps = [s for _, s in store.writes if s and s.finished_at]
        self.assertEqual([(s.seq, s.status, s.output_tokens) for s in steps], [(2, "failed", 18), (1, "success", 0)])
        self.assertNotEqual(first.model_call_id, second.model_call_id)
        self.assertEqual([s.usage_state for s, _ in store.writes if s.model_calls == 1], ["unknown"])

    async def test_slow_details_are_reclaimed_without_blocking_usage_or_final_snapshot(self):
        class Slow(Recorder):
            released = False

            async def save_observation(self, snapshot, step=None):
                if step:
                    try:
                        await asyncio.Future()
                    finally:
                        self.released = True
                await super().save_observation(snapshot, step)

        store = Slow()
        obs = observe(store, write_timeout=0.2)
        call = obs.model({})
        call.sent()
        call.usage(0, 10)
        await call.close("success")
        await obs.end("completed")
        self.assertTrue(store.released)
        final = store.writes[-1][0]
        self.assertTrue(final.finished_at)
        self.assertFalse(final.details_complete)
        self.assertEqual((final.input_tokens, final.output_tokens, final.usage_state), (0, 10, "complete"))

    async def test_queued_step_carries_gap_even_when_final_snapshot_fails(self):
        attempts = []

        class Faulty(Recorder):
            async def save_observation(self, snapshot, step=None):
                attempts.append(snapshot.revision)
                if snapshot.revision in (4, 6):
                    raise OSError("write failed")
                await super().save_observation(snapshot, step)

        store = Faulty()
        obs = observe(store)
        call = obs.model({})
        call.sent()
        call.usage(4, 2)
        await call.close("success")
        await obs.start_step("discovery").close("success")
        self.assertEqual(attempts, [])
        await obs.end("completed")
        self.assertEqual(attempts, [1, 2, 3, 4, 5, 6])
        self.assertEqual([(s.revision, s.input_tokens, s.output_tokens, s.details_complete)
                          for s, _ in store.writes], [
            (1, None, None, True), (2, None, None, True), (3, 4, 2, True), (5, 4, 2, False)])
        self.assertEqual(store.writes[-1][1].revision, 5)

    async def test_tool_dispatch_requires_confirmed_audit_and_never_repeats(self):
        from app.framework.runtime.contracts import AuditFields, ToolOutcome, ToolRef
        from app.framework.runtime.errors import AuditUnavailable

        class Audits(Recorder):
            commits = []
            fail = True

            async def prepare_audit(self, record):
                self.commits.append(record)
                if self.fail:
                    raise ConnectionResetError

            async def finish_audit(self, record):
                self.commits.append(record)

        store = Audits()
        obs = observe(store)
        ref = ToolRef(invocation_id="first", initiator="business", source="local", tool_name="count")
        call = obs.tool(ref)
        with self.assertRaises(AuditUnavailable):
            await call.prepare("public")
        with self.assertRaises(AuditUnavailable):
            call.dispatched()
        store.fail = False
        call = obs.tool(ToolRef(invocation_id="second", initiator="model", source="direct"))
        await call.prepare("restricted", AuditFields(object_id="abc"))
        call.dispatched()
        with self.assertRaises(AuditUnavailable):
            call.dispatched()
        success = ToolOutcome(authorization="allowed", basis="restricted", dispatch="dispatched", outcome="success")
        await call.finish(success, AuditFields(business_no="42"))
        await call.finish(success)
        await obs.end("completed")
        self.assertEqual([(r.outcome, r.dispatch) for r in store.commits],
                         [("pending", "uncertain"), ("pending", "uncertain"), ("success", "dispatched")])
        self.assertEqual((store.commits[-1].object_id, store.commits[-1].business_no), ("abc", "42"))
        self.assertEqual([s.step_id for _, s in store.writes if s and s.finished_at], ["second"])

    async def test_cancel_reclaims_pending_steps_and_marks_the_final_snapshot(self):
        obs = observe(store := Recorder())
        step = obs.start_step("discovery")
        await step.close("success")
        await obs.cancel()
        await obs.end("interrupted")
        self.assertFalse(store.writes[-1][0].details_complete)
