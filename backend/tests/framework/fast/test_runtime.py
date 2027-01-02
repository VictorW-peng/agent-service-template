"""Exercise the run lifecycle with only runtime contracts and the standard library."""
import asyncio
import json
import unittest
from unittest.mock import AsyncMock

from app.framework.runtime.contracts import AcceptedRun, ExecutionState, Executor, Fragment, ReplyReader, RetryInput, RunStore
from support.run_tasks import active_task, assert_timeout_record, development_runs


class RecheckTests(unittest.IsolatedAsyncioTestCase):
    def test_recheck_interval_defaults_to_fifteen_seconds_and_must_be_positive_and_finite(self):
        import os
        from unittest.mock import patch
        from app.framework.config.settings import TimeoutSettings

        with patch.dict(os.environ):
            os.environ.pop("AGENT_ACCESS_RECHECK_SECONDS", None)
            self.assertEqual(TimeoutSettings().access_recheck, 15)
            os.environ["AGENT_ACCESS_RECHECK_SECONDS"] = "0.25"
            self.assertEqual(TimeoutSettings().access_recheck, 0.25)
            for value in ("0", "-1", "nan", "inf", "invalid"):
                os.environ["AGENT_ACCESS_RECHECK_SECONDS"] = value
                with self.subTest(value=value), self.assertRaisesRegex(ValueError, "AGENT_ACCESS_RECHECK_SECONDS"):
                    TimeoutSettings()

    async def test_elapsed_intervals_block_delivery_and_coalesce_missed_ticks(self):
        from unittest.mock import patch
        from app.framework.runtime.rechecks import Rechecks

        loop = asyncio.get_running_loop()
        now = loop.time()
        ticks = asyncio.Queue()
        release = asyncio.Event()

        async def check():
            ticks.put_nowait(loop.time())
            await release.wait()

        with patch.object(loop, "time", lambda: now):
            checks = Rechecks(15, check)
            try:
                await asyncio.sleep(0)
                now += 14
                await checks.ready()
                self.assertTrue(ticks.empty())
                now += 1
                delivery = asyncio.create_task(checks.ready())
                self.assertEqual(await ticks.get(), now)
                now += 40
                await asyncio.sleep(0)
                self.assertFalse(delivery.done())
                self.assertTrue(ticks.empty())
                release.set()
                self.assertEqual(await ticks.get(), now)
                await delivery
                self.assertTrue(ticks.empty())
            finally:
                await checks.close()


class LifecycleTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.store = AsyncMock(spec=RunStore)
        self.executor = AsyncMock(spec=Executor)
        self.runs = development_runs(self.store, self.executor, AsyncMock(spec=ReplyReader))
        self.addAsyncCleanup(self.runs.manager.close)
        self.ids = {"session_id": "s", "run_id": "r"}
        self.store.accept.return_value = self.ids
        self.store.execution.return_value = dict(
            session_id="s", run_id="r", original_run_id="r", retry_of_run_id=None, status="accepted",
            context=None, input="hello", input_msg_id="msg", base_state=None, output_type=None,
        )
        self.finished = asyncio.Event()

        async def finish(rid, status, **kwargs):
            self.finished.set()
            return status

        self.store.finish.side_effect = finish

    async def test_admission_dispatches_once_and_commits_returned_state(self):
        parts = (Fragment("ref", 0, 0, 1, "json", "1"),)
        self.executor.execute.return_value = ExecutionState({"history": ["hello"]}, parts)
        self.assertEqual(await self.runs.accept("hello"), self.ids)
        await asyncio.wait_for(self.finished.wait(), 1)
        self.executor.execute.assert_awaited_once()
        call = self.executor.execute.await_args
        self.assertEqual(call.args[:5], ("s", "r", "hello", "msg", None))
        self.assertEqual(call.kwargs["accepted"], AcceptedRun("r", None, None))
        self.store.accept.assert_awaited_once_with("hello", None, None, output_type=None)
        self.store.finish.assert_awaited_once_with(
            "r", "completed", state={"history": ["hello"]}, fragments=parts, knowledge_delivery=None, manifest=None,
            check_active=call.kwargs["accepted"].access.check_active)
        await call.kwargs["accepted"].read_fragments("owner", "ref", 0, 1)
        self.store.read_fragments.assert_awaited_once_with("r", "owner", "ref", 0, 1)

    async def test_long_unobserved_run_cannot_finish_after_revocation_or_fault(self):
        from app.framework.runtime.access import Access
        from app.framework.runtime.contracts import Permit

        for code in ("access_revoked", "access_unavailable"):
            with self.subTest(code=code):
                entered = asyncio.Event()
                self.finished.clear()
                self.store.finish.reset_mock()

                async def decide(login, target):
                    if entered.is_set():
                        if code == "access_revoked":
                            return None
                        await asyncio.Event().wait()
                    return Permit()

                async def execute(*args, **kwargs):
                    entered.set()
                    try:
                        await asyncio.Event().wait()
                    except asyncio.CancelledError:
                        return ExecutionState({"late": "success"})

                self.executor.execute.side_effect = execute
                runs = self.runs.manager.for_access(Access.development(
                    "test", decide=decide, timeout=0.05, recheck_seconds=0.02))
                await runs.accept("hello")
                await asyncio.wait_for(self.finished.wait(), 1)
                self.store.finish.assert_awaited_once()
                self.assertEqual(self.store.finish.await_args.args, ("r", "failed"))
                self.assertEqual(self.store.finish.await_args.kwargs["error_code"], code)
                self.store.stop.assert_not_awaited()

    async def test_retry_dispatches_original_question_and_base_only_after_commit(self):
        saved = {"id": "X"}
        context = object()
        runs = development_runs(self.store, self.executor, AsyncMock(spec=ReplyReader), dump_context=lambda obj: saved)
        self.addAsyncCleanup(runs.manager.close)
        self.store.retry_input.return_value = RetryInput(saved, "risk")
        self.store.retry.return_value = self.ids
        self.store.execution.return_value.update(
            original_run_id="a", retry_of_run_id="b", base_state={"head": "before"}, context=saved,
            output_type="risk",
        )
        self.assertEqual(await runs.retry_input("b"), RetryInput(saved, "risk"))
        self.assertEqual(await runs.retry("b", saved, context, output_type="risk"), self.ids)
        await asyncio.wait_for(self.finished.wait(), 1)
        self.store.retry.assert_awaited_once_with("b", saved, output_type="risk")
        call = self.executor.execute.await_args
        self.assertEqual(call.args[2:5], ("hello", "msg", {"head": "before"}))
        self.assertEqual(call.kwargs["accepted"], AcceptedRun("a", "b", context, "risk"))

    async def test_accept_passes_output_type_to_store_and_executor(self):
        self.store.execution.return_value.update(output_type="risk")
        self.assertEqual(await self.runs.accept("hello", output_type="risk"), self.ids)
        await asyncio.wait_for(self.finished.wait(), 1)
        self.store.accept.assert_awaited_once_with("hello", None, None, output_type="risk")
        call = self.executor.execute.await_args
        self.assertEqual(call.kwargs["accepted"], AcceptedRun("r", None, None, "risk"))

    async def test_stop_signals_only_the_requested_run(self):
        from app.framework.runtime.errors import AgentStopped

        started, release = asyncio.Event(), asyncio.Event()

        async def execute(*args, **kwargs):
            started.set()
            await release.wait()
            if args[6]():
                raise AgentStopped()

        self.executor.execute.side_effect = execute
        self.store.stop.return_value = "stopping"
        await self.runs.accept("hello")
        await asyncio.wait_for(started.wait(), 1)
        await self.runs.stop("another")
        self.executor.stop.assert_not_awaited()
        await self.runs.stop("r")
        self.executor.stop.assert_awaited_once_with("r")
        release.set()
        await asyncio.wait_for(self.finished.wait(), 1)
        self.store.finish.assert_awaited_once_with("r", "stopped")

    async def test_stop_rollback_releases_waiting_dispatch_until_retry_commits(self):
        from types import SimpleNamespace
        from app.framework.runtime.contracts import BoundCall
        from app.framework.runtime.errors import AgentStopped, StorageError

        started, pending, rollback, release = (asyncio.Event() for _ in range(4))

        async def execute(*args, **kwargs):
            started.set()
            await release.wait()
            return ExecutionState({})

        async def fail_stop(rid):
            pending.set()
            await rollback.wait()
            raise StorageError()

        self.executor.execute.side_effect = execute
        self.executor.stop.side_effect = lambda rid: release.set()
        self.store.execution.return_value.update(status="running")
        await self.runs.accept("hello")
        await asyncio.wait_for(started.wait(), 1)
        ops = self.runs.active["r"].operations

        async def dispatch_tool():
            call = BoundCall(invocation_id="inv", initiator="business", source=("local", "read"), arguments={},
                             policy=SimpleNamespace(kind="read", confirmation="direct", recheck=None),
                             authorize=AsyncMock(), revalidate=AsyncMock(), check_active=lambda: None)
            async with ops.execute(call) as permit:
                await permit.arm()
                permit.claim(lambda: sent.append("read"))

        sent = []
        self.store.stop.side_effect = fail_stop
        stop = asyncio.create_task(self.runs.stop("r"))
        await asyncio.wait_for(pending.wait(), 1)
        dispatch = asyncio.create_task(dispatch_tool())
        await asyncio.sleep(0)
        self.assertFalse(dispatch.done())
        self.assertEqual(sent, [])
        rollback.set()
        with self.assertRaises(StorageError):
            await stop
        await asyncio.wait_for(dispatch, 1)
        self.assertEqual(sent, ["read"])
        self.assertFalse(ops.closed)
        self.executor.stop.assert_not_awaited()

        self.store.stop.side_effect = None
        self.store.stop.return_value = "stopping"
        self.assertEqual(await self.runs.stop("r"), "stopping")
        with self.assertRaises(AgentStopped):
            ops.check(True)
        await asyncio.wait_for(self.finished.wait(), 1)
        self.store.finish.assert_awaited_once_with("r", "stopped")

    async def test_stop_does_not_wait_on_a_writer_that_is_waiting_for_stop(self):
        from app.framework.runtime.errors import OperationNotExecuted

        started, pending, released, finish = (asyncio.Event() for _ in range(4))

        async def execute(*args, accepted, **kwargs):
            ops = accepted.operations
            try:
                async with ops.transaction(readonly=False):
                    started.set()
                    await pending.wait()
                    await ops.before_commit()
            except OperationNotExecuted:
                released.set()
            await finish.wait()
            return ExecutionState({})

        async def stop(rid):
            pending.set()
            await released.wait()
            return "stopping"

        self.store.unverified_writes.return_value = []
        self.store.stop.side_effect = stop
        self.executor.execute.side_effect = execute
        self.executor.stop.side_effect = lambda rid: finish.set()
        await self.runs.accept("hello")
        await asyncio.wait_for(started.wait(), 1)
        self.assertEqual(await asyncio.wait_for(self.runs.stop("r"), 1), "stopping")
        await asyncio.wait_for(self.finished.wait(), 1)
        self.store.finish.assert_awaited_once_with("r", "stopped")

    async def test_lost_stop_ack_signals_executor_only_after_confirming_stop(self):
        from app.framework.runtime.errors import ConfirmationConflict, StorageError

        started, release = asyncio.Event(), asyncio.Event()

        async def execute(*args, **kwargs):
            started.set()
            await release.wait()
            return ExecutionState({})

        self.executor.execute.side_effect = execute
        self.executor.stop.side_effect = lambda rid: release.set()
        self.store.stop.side_effect = StorageError()
        await self.runs.accept("hello")
        await asyncio.wait_for(started.wait(), 1)
        self.store.execution.side_effect = StorageError()
        with self.assertRaises(StorageError):
            await self.runs.stop("r")
        self.assertTrue(self.runs.active["r"].operations.closed)
        self.store.resolve_confirmation.return_value = {}
        with self.assertRaises(ConfirmationConflict):
            await self.runs.decide("r", "cid", "approve")
        self.store.resolve_confirmation.assert_awaited_once_with("r", "cid", None)
        self.store.execution.side_effect = None
        self.store.execution.return_value.update(status="running")
        with self.assertRaises(StorageError):
            await self.runs.stop("r")
        self.executor.stop.assert_not_awaited()
        self.store.execution.return_value.update(status="stopping")
        self.assertEqual(await self.runs.stop("r"), "stopping")
        self.assertEqual(self.store.stop.await_count, 3)
        self.executor.stop.assert_awaited_once_with("r")
        await asyncio.wait_for(self.finished.wait(), 1)
        self.store.finish.assert_awaited_once_with("r", "stopped")

    async def test_deadline_covers_synchronous_work_and_translated_cancellation(self):
        import time

        async def block(*args, **kwargs):
            time.sleep(0.03)
            return ExecutionState({"history": ["late"]})

        async def translate(*args, **kwargs):
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                raise ValueError("business failure")

        self.runs.timeout = 0.01
        for execute in (block, translate):
            with self.subTest(execute=execute.__name__):
                self.executor.execute.side_effect = execute
                with self.assertLogs("app.framework.runtime.observation_log") as log:
                    await self.runs.execute("s", "r", asyncio.Event(), None)
                self.assertEqual(self.store.finish.await_args.args, ("r", "failed"))
                self.assertEqual(self.store.finish.await_args.kwargs["error_code"], "timeout")
                assert_timeout_record(log, "r", "run")

    async def test_deadline_fails_blocked_execution(self):
        runs = development_runs(self.store, self.executor, AsyncMock(spec=ReplyReader), timeout=0.01)
        self.addAsyncCleanup(runs.manager.close)
        async def wait(*args, **kwargs):
            await asyncio.Event().wait()

        self.executor.execute.side_effect = wait
        await runs.accept("hello")
        await asyncio.wait_for(self.finished.wait(), 1)
        self.assertEqual(self.store.finish.await_args.args, ("r", "failed"))
        self.assertEqual(self.store.finish.await_args.kwargs["error_code"], "timeout")

    async def test_unconfirmed_output_releases_optional_writes_without_finishing(self):
        from app.framework.runtime.output import UnconfirmedOutput

        writing, released = asyncio.Event(), asyncio.Event()

        async def save(snapshot, step):
            writing.set()
            try:
                await asyncio.Event().wait()
            finally:
                released.set()

        async def execute(*args, **kwargs):
            await writing.wait()
            raise UnconfirmedOutput()

        self.store.save_observation.side_effect = save
        self.executor.execute.side_effect = execute
        await self.runs.accept("hello")
        await asyncio.wait_for(active_task(self.runs, "r"), 1)
        self.assertTrue(released.is_set())
        self.store.finish.assert_not_awaited()

    async def test_only_budget_failure_requests_a_private_reason(self):
        from app.framework.runtime.errors import BudgetExceeded, BusinessFailure

        class ArchiveFailure(BusinessFailure):
            code = "agent_error"
            public_message = BudgetExceeded.public_message

        for exception, expected in ((BudgetExceeded, "budget_exceeded"), (ArchiveFailure, None)):
            with self.subTest(exception=exception):
                self.executor.execute.side_effect = exception
                self.finished.clear()
                await self.runs.accept("hello")
                await asyncio.wait_for(self.finished.wait(), 1)
                call = self.store.finish.await_args
                self.assertEqual(call.args, ("r", "failed"))
                self.assertEqual(call.kwargs["error_code"], "agent_error")
                self.assertEqual(call.kwargs["error_message"], "本次任务已达到执行限制，请缩小问题范围后重试。")
                self.assertEqual(call.kwargs.get("internal_reason"), expected)

    async def test_shutdown_during_final_snapshot_does_not_repeat_terminal_commit(self):
        writing, released = asyncio.Event(), asyncio.Event()

        async def save(snapshot, step):
            if snapshot.finished_at:
                writing.set()
                try:
                    await asyncio.Event().wait()
                finally:
                    released.set()

        self.store.save_observation.side_effect = save
        self.executor.execute.return_value = ExecutionState({"history": ["answer"]})
        # A committed stop can win against the pending success transaction.
        self.store.finish.side_effect = None
        self.store.finish.return_value = "stopped"
        with self.assertLogs("app.framework.runtime.observation_log") as logs:
            await self.runs.accept("hello")
            await asyncio.wait_for(writing.wait(), 1)
            await self.runs.manager.close()
        self.assertTrue(released.is_set())
        self.store.finish.assert_awaited_once()
        records = [json.loads(record.getMessage()) for record in logs.records]
        self.assertEqual([item["status"] for item in records if item["event"] == "run.ended"], ["stopped"])

    async def test_shutdown_keeps_slow_final_rollback_until_driver_returns(self):
        writing, release, cleaned = asyncio.Event(), asyncio.Event(), asyncio.Event()

        async def save(snapshot, step):
            if snapshot.finished_at:
                writing.set()
                try:
                    await asyncio.Future()
                finally:
                    await release.wait()
                    cleaned.set()

        self.store.save_observation.side_effect = save
        self.executor.execute.return_value = ExecutionState({"history": ["answer"]})
        await self.runs.accept("hello")
        run = self.runs.active["r"]
        run.observation.timeout_seconds = 0.2
        await asyncio.wait_for(writing.wait(), 1)
        closing = asyncio.create_task(self.runs.manager.close())
        try:
            done, _ = await asyncio.wait({closing}, timeout=0.45)
            self.assertIn(closing, done)
            self.assertTrue(run.task.cancelled())
            self.assertEqual(run.committed_status, "completed")
            self.store.finish.assert_awaited_once()
            writer, = self.runs.manager.observation_cleanup
        finally:
            release.set()
            await asyncio.wait_for(closing, 1)
        await asyncio.wait({writer}, timeout=1)
        self.assertTrue(cleaned.is_set())
        self.assertFalse(self.runs.manager.observation_cleanup)

    async def test_close_interrupts_even_before_executor_starts(self):
        with self.assertLogs("app.framework.runtime.observation_log") as logs:
            await self.runs.accept("hello")
            await self.runs.manager.close()
        records = [json.loads(record.getMessage()) for record in logs.records]
        self.assertEqual([(item["stage"], item["status"]) for item in records if item["event"] == "run.ended"],
                         [("shutdown", "interrupted")])
        self.executor.execute.assert_not_awaited()
        self.store.finish.assert_awaited_once_with(
            "r", "interrupted", recovery=True, error_code="service_interrupted", error_message="服务关闭，运行已中断。",
        )

    async def test_unconfirmed_admission_reconciles_without_execution(self):
        from app.framework.runtime.errors import AdmissionUnconfirmed

        self.store.accept.side_effect = AdmissionUnconfirmed(self.ids)
        with self.assertRaises(AdmissionUnconfirmed):
            await self.runs.accept("hello")
        self.executor.execute.assert_not_awaited()
        self.assertEqual(self.store.finish.await_args.args, ("r", "interrupted"))
