import asyncio
import unittest
from unittest.mock import AsyncMock

from app.framework.db.store import Store
from app.framework.runtime.contracts import Executor, ReplyReader
from app.framework.runtime.runs import Runs
from app.framework.runtime.sessions import Sessions
from support.store_fixture import make_store_engine


class StoreTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.engine = await make_store_engine()
        self.addAsyncCleanup(self.engine.dispose)
        self.store = Store(self.engine, "test")
        self.history = Sessions(self.store)

    async def test_batch_receipt_identifies_the_original_commit_after_a_lost_ack(self):
        from app.framework.runtime.errors import StorageError

        ids = await self.store.accept("first")
        sid, rid = ids["session_id"], ids["run_id"]
        source = dict(boot_id="boot", source_entry_id=f"text/{rid}/1")
        batch = dict(text="甲乙", first=1, through=2)
        receipt = await self.store.append(rid, "answer.delta", batch, **source)
        await self.store.stop(rid)
        repeated = await self.store.append(rid, "answer.delta", batch, **source)
        self.assertEqual(receipt, dict(**ids, **batch, seq=2, type="answer.delta"))
        self.assertEqual(repeated, receipt)
        with self.assertRaises(StorageError):
            await self.store.append(rid, "answer.delta", dict(batch, text="乙"), **source)
        self.assertEqual(await self.store.revision(sid), 3)

    async def test_stream_head_and_pages_are_scoped_to_committed_prefix(self):
        ids = await self.store.accept("first")
        sid, rid = ids["session_id"], ids["run_id"]
        old = await self.store.append(rid, "answer.delta", {"text": "old"})
        self.assertEqual((await self.store.stream_head(sid)).through, 0)
        new = await self.store.append(rid, "answer.delta", dict(text="甲乙", first=1, through=2))
        head = await self.store.stream_head(sid)
        self.assertEqual((head.seq, head.active_run_id, head.through), (3, rid, 2))
        await self.store.finish(rid, "failed")
        self.assertEqual(await self.store.event_page(sid, 1, head.seq, 1), [old])
        self.assertEqual(await self.store.event_page(sid, 2, head.seq, 128), [new])
        self.assertEqual((await self.store.stream_head(sid)).through, 0)
        await self.store.accept("second", sid)
        self.assertEqual((await self.store.stream_head(sid)).through, 0)
        view = await self.history.session(sid)
        self.assertEqual((view["cursor"], view["runs"][0]["answer"]), (5, "old甲乙"))

    async def test_cancelled_executor_releases_session_without_restart(self):
        executor = AsyncMock(spec=Executor)
        runs = Runs(self.store, executor, AsyncMock(spec=ReplyReader))
        self.addAsyncCleanup(runs.close)

        async def execute(sid, rid, question, input_id, base, emit, stop_requested, *, accepted, expires_at):
            await emit("run.started", {"_entry_id": "started"})
            child = asyncio.create_task(asyncio.sleep(0))
            child.cancel()
            await child

        executor.execute.side_effect = execute
        ids = await runs.accept("first")
        sid, rid = ids["session_id"], ids["run_id"]
        with self.assertRaises(asyncio.CancelledError):
            await runs.active[rid][2]
        view = await self.history.session(sid)
        self.assertIsNone(view["active_run_id"])
        self.assertEqual(view["runs"][0]["status"], "interrupted")
        self.assertIsNone(view["context_head_run_id"])
        self.assertEqual((await self.store.events(sid, 0))[-1]["type"], "run.ended")
        self.assertEqual(await runs.stop(rid), "interrupted")
        follow = await runs.accept("follow up", sid)
        self.assertEqual(follow["session_id"], sid)

    async def test_stop_cancelling_executor_child_ends_as_stopped(self):
        executor = AsyncMock(spec=Executor)
        runs = Runs(self.store, executor, AsyncMock(spec=ReplyReader))
        self.addAsyncCleanup(runs.close)
        started = asyncio.Event()

        async def execute(sid, rid, question, input_id, base, emit, stop_requested, *, accepted, expires_at):
            await emit("run.started", {"_entry_id": "started"})
            child = asyncio.create_task(asyncio.Event().wait())
            executor.stop.side_effect = lambda target: child.cancel()
            started.set()
            await child

        executor.execute.side_effect = execute
        ids = await runs.accept("cancel me")
        sid, rid = ids["session_id"], ids["run_id"]
        await asyncio.wait_for(started.wait(), 1)
        task = runs.active[rid][2]
        self.assertEqual(await runs.stop(rid), "stopping")
        with self.assertRaises(asyncio.CancelledError):
            await asyncio.wait_for(task, 1)
        events = await self.store.events(sid, 0)
        self.assertEqual([e["type"] for e in events], ["run.accepted", "run.started", "run.stopping", "run.ended"])
        self.assertEqual(events[-1]["status"], "stopped")
        self.assertIsNone(events[-1]["error_code"])
        self.assertIsNone((await self.history.session(sid))["active_run_id"])

    async def test_close_and_restart_interrupt_pending_stops(self):
        runs = Runs(self.store, AsyncMock(spec=Executor), AsyncMock(spec=ReplyReader))
        for shutdown in (True, False):
            ids = await self.store.accept("stop")
            rid = ids["run_id"]
            await self.store.stop(rid)
            if shutdown:
                runs.dispatch(ids, None)
                await runs.close()
            else:
                await self.store.recover()
            self.assertEqual((await self.history.run(rid))["status"], "interrupted")

    async def test_history_refreshes_cursor_after_reply_read(self):
        ids = await self.store.accept("first")
        sid, rid = ids["session_id"], ids["run_id"]
        await self.store.bind(rid, reply_id="reply")
        await self.store.finish(rid, "completed", state={})

        async def read(session_id, reply_ids):
            await self.store.accept("follow up", session_id)
            return [dict(reply_id="reply", block_index=0, type="text", text="saved")]

        view = await Sessions(self.store, read_replies=read).session(sid)
        self.assertEqual(view["cursor"], await self.store.revision(sid))
        self.assertEqual(view["runs"][0]["answer"], "saved")
        self.assertEqual(view["runs"][1]["input"], "follow up")

    async def test_committed_stop_wins_over_all_online_outcomes(self):
        for status in ("completed", "failed", "interrupted"):
            ids = await self.store.accept("question")
            sid, rid = ids["session_id"], ids["run_id"]
            self.assertEqual(await self.store.stop(rid), "stopping")
            result = await self.store.finish(rid, status, state={}, error_message="candidate")
            self.assertEqual(result, "stopped")
            self.assertIsNone((await self.history.session(sid))["context_head_run_id"])
            self.assertIsNone((await self.history.run(rid))["error"])
            self.assertEqual(await self.store.finish(rid, "completed", state={}), "stopped")
            self.assertEqual(len([e for e in await self.store.events(sid, 0) if e["type"] == "run.ended"]), 1)

    async def test_first_input_commits_run_and_event_at_same_cursor(self):
        ids = await self.store.accept("first question")
        view = await self.history.session(ids["session_id"])
        self.assertEqual(view["title"], "first question")
        self.assertEqual(view["active_run_id"], ids["run_id"])
        self.assertEqual(view["runs"][0]["status"], "accepted")
        self.assertEqual(view["cursor"], 1)
        self.assertEqual((await self.store.events(ids["session_id"], 0))[0]["type"], "run.accepted")

    async def test_old_retry_has_original_checkpoint_and_owns_new_head_only_after_success(self):
        from app.framework.runtime.errors import Busy

        first = await self.store.accept("A")
        sid, a = first["session_id"], first["run_id"]
        with self.assertRaises(Busy) as error:
            await self.store.accept("duplicate", sid)
        self.assertEqual(error.exception.active_run_id, a)
        await self.store.finish(a, "completed", state={"history": ["A"]})
        b = (await self.store.accept("B", sid))["run_id"]
        await self.store.finish(b, "completed", state={"history": ["A", "B"]})
        c = (await self.store.accept("C", sid))["run_id"]
        await self.store.finish(c, "completed", state={"history": ["A", "B", "C"]})
        retry = (await self.store.retry(b))["run_id"]
        self.assertEqual((await self.store.execution(retry))["base_state"], {"history": ["A"]})
        await self.store.finish(retry, "failed", error_message="failure")
        self.assertEqual((await self.history.session(sid))["context_head_run_id"], c)
        failed = retry
        retry = (await self.store.retry(failed))["run_id"]
        execution = await self.store.execution(retry)
        self.assertEqual(execution["base_state"], {"history": ["A"]})
        self.assertEqual(execution["original_run_id"], b)
        self.assertEqual(execution["retry_of_run_id"], failed)
        await self.store.finish(retry, "completed", state={"history": ["A", "B2"]})
        self.assertEqual((await self.history.session(sid))["context_head_run_id"], retry)
        snap = await self.history.run(retry)
        self.assertEqual((snap["base_run_id"], snap["retry_of_run_id"]), (a, failed))

    async def test_committed_partial_output_survives_idempotent_recovery(self):
        ids = await self.store.accept("inspect")
        rid, sid = ids["run_id"], ids["session_id"]
        await self.store.bind(rid, queue_item_id="queue", reply_id="reply")
        await self.store.append(rid, "run.started", {})
        for _ in range(2):
            await self.store.append(
                rid, "answer.delta", {"text": "partial"}, boot_id="boot", source_entry_id="1"
            )
        await self.store.append(rid, "tool.started", {"tool_call_id": "call", "name": "sample"})
        await self.store.append(rid, "tool.output", {"tool_call_id": "call", "output": "known"})
        self.assertEqual(await self.store.stop(rid), "stopping")
        await Store(self.engine, "other").recover()
        await self.store.recover()
        await self.store.recover()
        snap = await self.history.run(rid)
        self.assertEqual((snap["answer"], snap["status"]), ("partial", "interrupted"))
        self.assertEqual((snap["tools"][0]["output"], snap["tools"][0]["status"]), ("known", "unknown"))
        self.assertEqual(snap["reply_ids"], ["reply"])
        self.assertEqual(await self.store.stop(rid), "interrupted")
        events = await self.store.events(sid, 3)
        self.assertEqual(
            [evt["type"] for evt in events], ["tool.started", "tool.output", "run.stopping", "run.ended"]
        )

    async def test_sdk_final_replaces_only_matching_block_and_list_uses_sdk_title(self):
        ids = await self.store.accept("question")
        rid = ids["run_id"]
        await self.store.bind(rid, reply_id="first")
        await self.store.bind(rid, reply_id="second")
        await self.store.append(rid, "answer.delta", {"reply_id": "first", "block_index": 0, "text": "part"})
        await self.store.append(rid, "answer.delta", {"reply_id": "second", "block_index": 1, "text": "tail"})
        await self.store.finish(rid, "completed", state={})

        async def read(sid, replies):
            self.assertEqual(replies, ["first", "second"])
            return [{"reply_id": "first", "block_index": 0, "type": "text", "text": "full"}]

        async def title(sid):
            return "SDK title"

        store = self.store
        history = Sessions(store, read_replies=read, title=title)
        self.assertEqual((await history.run(rid))["answer"], "fulltail")
        self.assertEqual((await history.sessions())[0]["title"], "SDK title")

    async def test_polling_one_run_only_reads_its_own_sdk_replies(self):
        read = AsyncMock(return_value=[])
        store = self.store
        history = Sessions(store, read_replies=read)
        first = await store.accept("first")
        sid = first["session_id"]
        await store.bind(first["run_id"], reply_id="old")
        await store.finish(first["run_id"], "completed", state={})
        second = (await store.accept("second", sid))["run_id"]
        self.assertEqual((await history.run(second))["status"], "accepted")
        read.assert_not_awaited()
        await store.bind(second, reply_id="new")
        await store.finish(second, "completed", state={})
        self.assertEqual((await history.run(second))["base_run_id"], first["run_id"])
        read.assert_awaited_once_with(sid, ["new"])

    async def test_legacy_tool_events_merge_only_with_an_unambiguous_reply(self):
        async def read(sid, replies):
            return [dict(type="tool", reply_id=reply, tool_call_id=call, status="success", output=output)
                    for reply, call, output in (("A", "unique", "final"), ("A", "reused", "one"),
                                                ("B", "reused", "two"))]

        store = self.store
        history = Sessions(store, read_replies=read)
        rid = (await store.accept("history"))["run_id"]
        for reply in ("A", "B"):
            await store.bind(rid, reply_id=reply)
        for call in ("unique", "reused"):
            await store.append(rid, "tool.started", {"tool_call_id": call, "source": "local"})
            await store.append(rid, "tool.output", {"tool_call_id": call, "output": "old"})
        await store.finish(rid, "completed", state={})
        tools = (await history.run(rid))["tools"]
        self.assertCountEqual(
            [(t["tool_call_id"], t.get("reply_id"), t.get("source"), t["output"]) for t in tools],
            [("unique", "A", "local", "final"), ("reused", None, "local", "old"),
             ("reused", "A", None, "one"), ("reused", "B", None, "two")],
        )

    async def test_list_hides_session_deleted_during_title_read(self):
        removed = await self.store.accept("removed")
        await self.store.finish(removed["run_id"], "completed", state={})
        kept = await self.store.accept("kept")

        async def title(sid):
            if sid == removed["session_id"]:
                await self.store.delete(sid)
                return "stale title"
            return "visible title"

        history = Sessions(self.store, title=title)
        summaries = await history.sessions()
        self.assertEqual([(row["session_id"], row["title"]) for row in summaries],
                         [(kept["session_id"], "visible title")])

    async def test_detail_hides_session_deleted_during_title_read(self):
        from app.framework.runtime.errors import Missing

        ids = await self.store.accept("removed")
        await self.store.finish(ids["run_id"], "completed", state={})

        async def title(sid):
            await self.store.delete(sid)
            return "stale title"

        history = Sessions(self.store, title=title)
        with self.assertRaises(Missing):
            await history.session(ids["session_id"])

    async def test_sdk_read_cannot_publish_a_concurrently_deleted_run(self):
        from app.framework.runtime.errors import Missing

        ids = await self.store.accept("question")
        rid = ids["run_id"]
        await self.store.bind(rid, reply_id="reply")
        await self.store.finish(rid, "completed", state={})

        async def read_after_delete(sid, reply_ids):
            await self.store.delete(sid)
            return []

        store = self.store
        history = Sessions(store, read_replies=read_after_delete)
        with self.assertRaises(Missing):
            await history.run(rid)

    async def test_deleted_history_is_hidden_until_owned_cleanup_finishes(self):
        from app.framework.runtime.errors import Busy, Missing

        ids = await self.store.accept("delete")
        rid, sid = ids["run_id"], ids["session_id"]
        with self.assertRaises(Busy):
            await self.store.delete(sid)
        await self.store.finish(rid, "failed")
        other = Store(self.engine, "other")
        with self.assertRaises(Missing):
            await other.delete(sid)
        await self.store.delete(sid)
        self.assertEqual(await self.store.sessions(), [])
        with self.assertRaises(Missing):
            await self.history.run(rid)
        with self.assertRaises(Missing):
            await self.store.events(sid, 0)
        self.assertEqual(await other.pending_deletions(), [])
        self.assertEqual(await self.store.pending_deletions(), [sid])
        await self.store.purge(sid)
        self.assertEqual(await self.store.pending_deletions(), [])

    async def test_finish_translates_only_transient_driver_failures_as_retryable(self):
        from unittest.mock import Mock
        from asyncpg.exceptions import CannotConnectNowError, TooManyConnectionsError
        from sqlalchemy.exc import OperationalError, TimeoutError as PoolTimeout
        from app.framework.runtime.errors import DatabaseUnavailable, StorageError

        engine = Mock()
        store = Store(engine, "test")
        for error in (ConnectionRefusedError(), CannotConnectNowError(), OSError("dual stack"),
                      TooManyConnectionsError(), PoolTimeout(),
                      OperationalError(None, None, ConnectionResetError(), connection_invalidated=True)):
            with self.subTest(error=type(error).__name__):
                engine.begin.side_effect = error
                with self.assertRaises(DatabaseUnavailable) as raised:
                    await store.finish("r", "failed")
                self.assertIs(raised.exception.__cause__, error)

        engine.begin.side_effect = OperationalError(None, None, Exception("permanent"))
        with self.assertRaises(StorageError) as raised:
            await store.finish("r", "failed")
        self.assertNotIsInstance(raised.exception, DatabaseUnavailable)
