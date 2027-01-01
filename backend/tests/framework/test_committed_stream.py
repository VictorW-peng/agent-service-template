"""RunStore and Events contracts shared by HTTP replay and local executors."""
import asyncio
import json
import unittest
from contextlib import aclosing
from unittest.mock import AsyncMock, patch

from app.framework.api.events import encode_event
from app.framework.db.store import Store
from app.framework.runtime.events import Events
from support.run_tasks import active_task
from support.store_fixture import development_store, make_shutdown_engine, make_store_engine


class CommittedStreamTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        engine = await make_store_engine()
        self.addAsyncCleanup(engine.dispose)
        self.store = development_store(Store(engine, "test", thinking_policy="test"))
        self.events = Events(self.store)
        ids = await self.store.accept("hello")
        self.sid, self.rid = ids["session_id"], ids["run_id"]

    async def test_stop_fences_prefetched_thinking_but_new_history_can_read_prefix(self):
        sid, rid = self.sid, self.rid
        async with self.events.record(sid, rid) as emit:
            await emit("run.started", {"_entry_id": "start"})
            output = self.events.outputs[sid, rid]
            await output.publish_thinking("a", 0, "already committed", "v1:" + "a" * 64)
            await output.drain()
            async with aclosing(self.events.subscribe(sid, 2)) as old:
                self.assertEqual((await anext(old))["type"], "thinking.started")
                self.events.stop(sid, rid)
                delta = await anext(old)
                self.assertEqual(delta["text"], "")
                self.assertNotIn("n", delta)
        await self.store.finish(rid, "stopped")
        async with aclosing(self.events.subscribe(sid, 3)) as fresh:
            self.assertEqual((await anext(fresh))["text"], "already committed")

    async def test_delayed_high_water_cannot_reorder_live_thinking_and_answer(self):
        sid, rid = self.sid, self.rid
        read = self.store.stream_head
        paused, release = asyncio.Event(), asyncio.Event()

        async def delayed(*args):
            head = await read(*args)
            if not paused.is_set():
                paused.set()
                await release.wait()
            return head

        async with aclosing(self.events.subscribe(sid, 0, live=True)) as stream:
            self.assertEqual((await anext(stream))["seq"], 1)
            self.assertEqual((await anext(stream))["type"], "stream.ready")
            with patch.object(self.store, "stream_head", delayed):
                self.events.notify(sid)
                pending = asyncio.create_task(anext(stream))
                await asyncio.wait_for(paused.wait(), 2)
                try:
                    async with self.events.record(sid, rid) as emit:
                        await emit("run.started", {"_entry_id": "start"})
                        out = self.events.outputs[sid, rid]
                        await out.publish_thinking("a", 0, "first", "v1:" + "a" * 64)
                        await emit("thinking.finished", dict(reply_id="a", block_index=0))
                        await emit("answer.delta", dict(_entry_id=1, text="answer"))
                finally:
                    release.set()
                rows = [await asyncio.wait_for(pending, 2)]
                while rows[-1]["type"] != "answer.delta":
                    rows.append(await asyncio.wait_for(anext(stream), 2))
                self.assertEqual([row["seq"] for row in rows if "seq" in row], [2, 3, 4, 5, 6])
                self.assertEqual([row["type"] for row in rows[:4]],
                                 ["run.started", "thinking.started", "thinking.delta", "thinking.finished"])

    async def test_one_mib_backpressure_preserves_next_block_and_paged_prefix(self):
        from app.framework.runtime.output import MAX_PENDING_BYTES, MAX_PENDING_PARTS
        sid, rid = self.sid, self.rid
        body = "界" * 349525 + "!"
        async with self.events.record(sid, rid) as emit:
            await emit("run.started", {"_entry_id": "start"})
            output = self.events.outputs[sid, rid]
            before, release = asyncio.Event(), asyncio.Event()
            append = self.store.append

            async def hold(*args, **kwargs):
                before.set()
                await release.wait()
                return await append(*args, **kwargs)

            with patch.object(self.store, "append", hold):
                send = asyncio.create_task(output.publish_thinking("a", 0, body, "v1:" + "a" * 64))
                try:
                    await asyncio.wait_for(before.wait(), 2)
                    self.assertFalse(send.done())
                    self.assertLessEqual(output.pending_bytes, MAX_PENDING_BYTES)
                    self.assertLessEqual(output.pending_parts, MAX_PENDING_PARTS)
                finally:
                    release.set()
                await asyncio.wait_for(send, 20)
            await emit("thinking.finished", dict(reply_id="a", block_index=0))
            await output.publish_thinking("a", 1, "next-first", "v1:" + "b" * 64)
            await emit("thinking.finished", dict(reply_id="a", block_index=1))
        from app.framework.runtime.sessions import Sessions
        first, second = (await Sessions(self.store).run(rid))["thinking"]
        self.assertGreater(first["through"], 128)
        after, text = 0, []
        while after < first["through"]:
            page = await self.store.thinking_page(rid, "a", 0, after, first["through"])
            self.assertGreater(page["next_after"], after)
            after = page["next_after"]
            text.extend(p["text"] for p in page["parts"])
        self.assertEqual("".join(text), body)
        self.assertEqual(second["through"], 1)
        self.assertEqual((await self.store.thinking_page(rid, "a", 1, 0, 1))["parts"][0]["text"], "next-first")

    async def test_failed_executor_invalidates_blocked_first_write_before_cleanup(self):
        for reason in ("failure", "timeout", "cancelled", "revoked"):
            with self.subTest(reason=reason):
                ids = await self.store.accept("case " + reason)
                sid, rid = ids["session_id"], ids["run_id"]
                entered, release = asyncio.Event(), asyncio.Event()
                original = self.store.append

                async def delayed(target, kind, payload, **kwargs):
                    if kind == "thinking.delta":
                        entered.set()
                        await release.wait()
                    return await original(target, kind, payload, **kwargs)

                async def execute():
                    async with self.events.record(sid, rid) as emit:
                        await emit("run.started", {"_entry_id": "start"})
                        output = self.events.outputs[sid, rid]
                        await output.publish_thinking("a", 0, "not-to-be-delivered", "v1:" + "f" * 64)
                        await entered.wait()
                        if reason == "revoked":
                            output.revoke()
                        if reason == "cancelled":
                            raise asyncio.CancelledError
                        if reason == "timeout":
                            raise TimeoutError
                        raise RuntimeError

                with patch.object(self.store, "append", delayed):
                    task = asyncio.create_task(execute())
                    try:
                        await asyncio.wait_for(entered.wait(), 2)
                        await asyncio.sleep(0)
                        self.assertTrue(self.events.outputs[sid, rid].invalidated)
                    finally:
                        release.set()
                    with self.assertRaises((RuntimeError, TimeoutError, asyncio.CancelledError)):
                        await task
                self.assertEqual([r["type"] for r in await self.store.events(sid, 0)], ["run.accepted", "run.started"])

    async def test_paged_replay_respects_cursor_and_deletion_discards_backlog(self):
        sid, rid = self.sid, self.rid
        for index in range(5):
            await self.store.append(rid, "answer.delta", dict(text=str(index), first=index + 1, through=index + 1))
        async with aclosing(self.events.subscribe(sid, 7)) as invalid:
            self.assertEqual(await anext(invalid), {"type": "reset", "session_id": sid, "seq": 6})
        with patch("app.framework.runtime.events.PAGE_SIZE", 2):
            async with aclosing(self.events.subscribe(sid, 1)) as stream:
                for index in range(3):
                    event = await anext(stream)
                    frame = json.loads(encode_event(event).split("data: ")[1])
                    self.assertEqual(frame, dict(type="answer.delta", session_id=sid, run_id=rid, text=str(index)))
                await self.store.finish(rid, "completed", state={})
                await self.store.delete(sid)
                self.events.deleted(sid)
                self.assertEqual((await anext(stream))["type"], "session.deleted")
                self.assertIsNone(await anext(stream, None))

    async def test_commits_fan_out_without_online_reads_and_heartbeat_recovers_missed_stop(self):
        sid, rid = self.sid, self.rid
        async with aclosing(self.events.subscribe(sid, 0)) as a, aclosing(self.events.subscribe(sid, 0)) as b:
            for stream in (a, b):
                self.assertEqual((await anext(stream))["type"], "run.accepted")
            async with self.events.record(sid, rid) as emit:
                await emit("run.started", {"_entry_id": "start"})
                await emit("answer.delta", dict(_entry_id="1", text="甲"))
                await emit("tool.started", dict(_entry_id="2", tool_call_id="T", name="info"))
                await emit("tool.finished", dict(_entry_id="3", tool_call_id="T", status="success"))
                with patch.object(self.store, "stream_head", side_effect=AssertionError("unexpected read")), \
                     patch.object(self.store, "event_page", side_effect=AssertionError("unexpected page")):
                    for stream in (a, b):
                        rows = [await asyncio.wait_for(anext(stream), 1) for _ in range(4)]
                        self.assertEqual([r["seq"] for r in rows], [2, 3, 4, 5])
                        self.assertEqual(rows[1]["text"], "甲")
                        self.assertEqual(rows[-1]["name"], "info")
            await self.store.stop(rid)
            with patch("app.framework.runtime.events.HEARTBEAT", 0.01):
                self.assertIsNone(await anext(a))
                self.assertEqual((await anext(a))["type"], "run.stopping")

    async def test_size_and_count_seal_before_end_without_splitting_codepoints(self):
        sid, rid = self.sid, self.rid
        async with aclosing(self.events.subscribe(sid, 0)) as stream:
            await anext(stream)
            async with self.events.record(sid, rid) as emit:
                await emit("run.started", {"_entry_id": "start"})
                await anext(stream)
                for i in range(64):
                    await emit("answer.delta", dict(_entry_id=i, text=" "))
                first = await asyncio.wait_for(anext(stream), 1)
                self.assertEqual((first["text"], first["first"], first["through"]), (" " * 64, 1, 64))
                await emit("answer.delta", dict(_entry_id=65, text=""))
                big = "😀" * 1024 + "中" * 2000
                await emit("answer.delta", dict(_entry_id=66, text=big))
                second = await asyncio.wait_for(anext(stream), 1)
                self.assertEqual(second["text"], "😀" * 1024)
            rows = await self.store.events(sid, first["seq"])
            self.assertEqual("".join(r["text"] for r in rows), big)
            self.assertEqual([r["first"] for r in rows], [65, 66, 67])
            self.assertTrue(all(len(r["text"].encode()) <= 4096 for r in rows))

    async def test_continuous_trickle_flushes_from_first_fragment_while_still_running(self):
        sid, rid = self.sid, self.rid
        async with aclosing(self.events.subscribe(sid, 0)) as stream:
            await anext(stream)
            async with self.events.record(sid, rid) as emit:
                await emit("run.started", {"_entry_id": "start"})
                await anext(stream)
                await emit("answer.delta", dict(_entry_id=1, text="甲"))

                async def trickle():
                    for n in range(2, 12):
                        await asyncio.sleep(0.03)
                        await emit("answer.delta", dict(_entry_id=n, text="乙"))

                task = asyncio.create_task(trickle())
                try:
                    first = await asyncio.wait_for(anext(stream), 0.28)
                    self.assertTrue(first["text"].startswith("甲乙"))
                    self.assertFalse(task.done())
                finally:
                    await task

    async def test_inflight_batch_counts_towards_both_limits_until_confirmed(self):
        for piece, limit in (("x", 1024), ("🧭" * 1024, 64)):
            with self.subTest(piece=piece[0]):
                ids = await self.store.accept("pressure")
                sid, rid = ids["session_id"], ids["run_id"]
                paused, release = asyncio.Event(), asyncio.Event()
                append = self.store.append

                async def pause(target, kind, data, **source):
                    if target == rid and kind == "answer.delta":
                        paused.set()
                        await release.wait()
                    return await append(target, kind, data, **source)

                with patch.object(self.store, "append", pause):
                    async with self.events.record(sid, rid) as emit:
                        await emit("run.started", {"_entry_id": "start"})
                        for i in range(limit):
                            await emit("answer.delta", dict(_entry_id=i, text=piece))
                        blocked = asyncio.create_task(emit("answer.delta", dict(_entry_id="last", text="尾")))
                        try:
                            await asyncio.wait_for(paused.wait(), 1)
                            self.assertFalse(blocked.done())
                            self.assertEqual(await self.store.revision(sid), 2)
                            other = await self.store.accept("independent")
                            async with self.events.record(other["session_id"], other["run_id"]) as emit_other:
                                await emit_other("run.started", {"_entry_id": "start"})
                                await emit_other("answer.delta", dict(_entry_id=1, text="elsewhere"))
                            self.assertEqual(await self.store.revision(other["session_id"]), 3)
                        finally:
                            release.set()
                            await asyncio.wait_for(blocked, 2)
                rows = await self.store.events(sid, 2)
                self.assertEqual("".join(r["text"] for r in rows), piece * limit + "尾")

    async def test_revocation_disables_late_preview_replay_while_output_is_backpressured(self):
        from app.framework.runtime.errors import AccessDenied, AgentStopped
        entered, release = asyncio.Event(), asyncio.Event()
        append = self.store.append

        async def pause(rid, kind, data, **source):
            if kind == "answer.delta":
                entered.set()
                await release.wait()
            return await append(rid, kind, data, **source)

        sid, rid = self.sid, self.rid
        with patch.object(self.store, "append", pause), patch("app.framework.runtime.output.MAX_PENDING_PARTS", 1):
            async with self.events.record(sid, rid) as emit:
                await emit("run.started", {"_entry_id": "start"})
                await emit("answer.delta", {"text": "prefix"})
                blocked = asyncio.create_task(emit("answer.delta", {"text": "late"}))
                try:
                    await asyncio.wait_for(entered.wait(), 1)
                    self.events.close_run(sid, rid, AccessDenied)
                    with self.assertRaises(AgentStopped):
                        await asyncio.wait_for(blocked, 1)
                    async with aclosing(self.events.subscribe(sid, 2, live=True)) as fresh:
                        self.assertEqual((await anext(fresh))["type"], "stream.ready")
                        self.events.notify(sid)
                        with patch("app.framework.runtime.events.HEARTBEAT", 0.02):
                            self.assertIsNone(await anext(fresh))
                finally:
                    release.set()
        self.assertEqual([e["text"] for e in await self.store.events(sid, 2)], ["prefix"])

    async def test_final_batch_precedes_terminal_for_success_stop_truncation_and_failure(self):
        from app.framework.runtime.contracts import Executor, ReplyReader
        from app.framework.runtime.errors import IncompleteModelReply
        from support.run_tasks import development_runs
        from app.framework.runtime.sessions import Sessions

        append = self.store.append
        for outcome in ("completed", "stopped", "truncated", "failed"):
            with self.subTest(outcome=outcome):
                paused, release, returned = asyncio.Event(), asyncio.Event(), asyncio.Event()

                async def pause(rid, kind, data, **source):
                    if kind == "answer.delta":
                        paused.set()
                        await release.wait()
                    return await append(rid, kind, data, **source)

                async def execute(sid, rid, question, msg, base, emit, stopping, *, accepted, expires_at):
                    await emit("run.started", {"_entry_id": "start"})
                    await emit("answer.delta", dict(_entry_id="1", text="末"))
                    await emit("answer.delta", dict(_entry_id="2", text="段"))
                    returned.set()
                    if outcome == "truncated":
                        raise IncompleteModelReply()
                    if outcome == "failed":
                        raise RuntimeError()
                    from app.framework.runtime.contracts import ExecutionState
                    return ExecutionState({})

                executor = AsyncMock(spec=Executor)
                executor.execute.side_effect = execute
                runs = development_runs(self.store, executor, AsyncMock(spec=ReplyReader))
                self.addAsyncCleanup(runs.manager.close)
                before = await self.store.accept("success")
                sid, previous = before["session_id"], before["run_id"]
                await self.store.finish(previous, "completed", state={})
                with patch.object(self.store, "append", pause):
                    rid = (await runs.accept("next", sid))["run_id"]
                    task = active_task(runs, rid)
                    try:
                        await asyncio.wait_for(paused.wait(), 2)
                        self.assertTrue(returned.is_set())
                        if outcome == "stopped":
                            await runs.stop(rid)
                        view = await Sessions(self.store).session(sid)
                        self.assertEqual((view["active_run_id"], view["runs"][-1]["answer"]), (rid, ""))
                    finally:
                        release.set()
                        await asyncio.wait_for(task, 2)
                rows = await self.store.events(sid, 4)
                self.assertEqual([r["type"] for r in rows[-2:]], ["answer.delta", "run.ended"])
                view = await Sessions(self.store).session(sid)
                status = "failed" if outcome == "truncated" else outcome
                self.assertEqual((view["runs"][-1]["answer"], view["runs"][-1]["status"]), ("末段", status))
                self.assertEqual(view["context_head_run_id"], rid if status == "completed" else previous)

    async def test_stop_wakes_blocked_producer_but_drains_accepted_prefix(self):
        from app.framework.runtime.contracts import Executor, ReplyReader
        from support.run_tasks import development_runs

        append = self.store.append
        paused, release, woke = asyncio.Event(), asyncio.Event(), asyncio.Event()

        async def pause(target, kind, data, **source):
            if kind == "answer.delta":
                paused.set()
                await release.wait()
            return await append(target, kind, data, **source)

        async def execute(sid, rid, question, msg, base, emit, stopping, *, accepted, expires_at):
            await emit("run.started", {"_entry_id": "start"})
            try:
                await emit("answer.delta", dict(_entry_id="large", text="x" * 4096 + "y"))
            finally:
                woke.set()

        executor = AsyncMock(spec=Executor)
        executor.execute.side_effect = execute
        runs = development_runs(self.store, executor, AsyncMock(spec=ReplyReader))
        self.addAsyncCleanup(runs.manager.close)
        with patch.object(self.store, "append", pause), patch("app.framework.runtime.output.MAX_PENDING_PARTS", 1):
            ids = await runs.accept("pressure")
            rid = ids["run_id"]
            task = active_task(runs, rid)
            try:
                await asyncio.wait_for(paused.wait(), 1)
                self.assertEqual(await runs.stop(rid), "stopping")
                await asyncio.wait_for(woke.wait(), 0.5)
                self.assertFalse(task.done())
            finally:
                release.set()
                await asyncio.wait_for(task, 2)
        rows = await self.store.events(ids["session_id"], 3)
        self.assertEqual([r["type"] for r in rows], ["answer.delta", "run.ended"])
        self.assertEqual(rows[0]["text"], "x" * 4096)
        self.assertEqual(rows[1]["status"], "stopped")

    async def test_irrecoverable_write_wakes_executor_and_leaves_no_false_terminal(self):
        from app.framework.runtime.contracts import Executor, ReplyReader
        from app.framework.runtime.errors import StorageError
        from support.run_tasks import development_runs

        append = self.store.append
        woke = asyncio.Event()

        async def broken(target, kind, data, **source):
            if kind == "answer.delta":
                raise StorageError("bad write")
            return await append(target, kind, data, **source)

        async def execute(sid, rid, question, msg, base, emit, stopping, *, accepted, expires_at):
            await emit("run.started", {"_entry_id": "start"})
            await emit("answer.delta", dict(_entry_id=1, text="x" * 4096))
            try:
                await asyncio.Event().wait()
            finally:
                woke.set()

        executor = AsyncMock(spec=Executor)
        executor.execute.side_effect = execute
        runs = development_runs(self.store, executor, AsyncMock(spec=ReplyReader))
        self.addAsyncCleanup(runs.manager.close)
        with patch.object(self.store, "append", broken):
            ids = await runs.accept("broken")
            await asyncio.wait_for(active_task(runs, ids["run_id"]), 1)
        self.assertTrue(woke.is_set())
        self.assertEqual(await self.store.revision(ids["session_id"]), 2)
        self.assertEqual((await self.store.stream_head(ids["session_id"])).active_run_id, ids["run_id"])

    async def test_lost_batch_ack_retries_frozen_source_and_publishes_once(self):
        from app.framework.runtime.errors import DatabaseUnavailable

        append = self.store.append
        lost = False

        async def drop_ack(target, kind, data, **source):
            nonlocal lost
            row = await append(target, kind, data, **source)
            if kind == "answer.delta" and not lost:
                lost = True
                raise DatabaseUnavailable()
            return row

        async with aclosing(self.events.subscribe(self.sid, 0)) as stream:
            await anext(stream)
            with patch.object(self.store, "append", drop_ack):
                async with self.events.record(self.sid, self.rid) as emit:
                    await emit("run.started", {"_entry_id": "start"})
                    await emit("answer.delta", dict(_entry_id=1, text="甲"))
            self.assertTrue(lost)
            self.assertEqual(await self.store.revision(self.sid), 3)
            self.assertEqual((await anext(stream))["type"], "run.started")
            self.assertEqual((await anext(stream))["text"], "甲")

    async def test_admission_committed_during_shutdown_never_starts_a_model_call(self):
        from support.run_tasks import development_runs

        store = development_store(Store(await make_shutdown_engine(self), "test"))
        executor = AsyncMock()
        runs = development_runs(store, executor, AsyncMock())
        ids = await store.accept("in flight")
        runs.manager.begin_shutdown()
        runs.dispatch(ids, None, recheck=None)
        await asyncio.sleep(0)
        await runs.manager.close()
        executor.execute.assert_not_awaited()
        rows = await store.events(ids["session_id"], 1)
        self.assertEqual([r["status"] for r in rows], ["interrupted"])

    async def test_close_cancels_outage_retry_and_stops_production(self):
        from app.framework.runtime.contracts import Executor, ReplyReader
        from app.framework.runtime.errors import DatabaseUnavailable
        from support.run_tasks import development_runs

        append = self.store.append
        paused, exited = asyncio.Event(), asyncio.Event()

        async def offline(target, kind, data, **source):
            if kind == "answer.delta":
                paused.set()
                raise DatabaseUnavailable()
            return await append(target, kind, data, **source)

        async def execute(sid, rid, question, msg, base, emit, stopping, *, accepted, expires_at):
            await emit("run.started", {"_entry_id": "start"})
            await emit("answer.delta", dict(_entry_id=1, text="x" * 4096))
            try:
                await asyncio.Event().wait()
            finally:
                exited.set()

        executor = AsyncMock(spec=Executor)
        executor.execute.side_effect = execute
        runs = development_runs(self.store, executor, AsyncMock(spec=ReplyReader))
        before = asyncio.all_tasks()
        with patch.object(self.store, "append", offline):
            ids = await runs.accept("offline")
            await asyncio.wait_for(paused.wait(), 2)
            async with aclosing(runs.subscribe(ids["session_id"], 2, live=True)) as live:
                self.assertEqual((await anext(live))["type"], "stream.ready")
                runs.manager.begin_shutdown()
                await asyncio.wait_for(exited.wait(), 1)
                self.assertIsNone(await asyncio.wait_for(anext(live, None), 1))
                late = runs.subscribe(ids["session_id"], 2, live=True)
                self.assertIsNone(await asyncio.wait_for(anext(late, None), 1))
                await asyncio.wait_for(runs.manager.close(), 1)
        self.assertTrue(exited.is_set())
        self.assertFalse(asyncio.all_tasks() - before)
        rows = await self.store.events(ids["session_id"], 2)
        self.assertEqual([r["status"] for r in rows], ["interrupted"])

    async def test_concurrent_sdk_redelivery_preserves_reply_block_and_summary_boundaries(self):
        from app.framework.agentscope.events import Attempt

        async with self.events.record(self.sid, self.rid) as emit:
            first, release = asyncio.Event(), asyncio.Event()

            async def paused(kind, data):
                if kind == "answer.delta":
                    first.set()
                    await release.wait()
                await emit(kind, data)

            attempt = Attempt(self.rid, "msg", paused)
            await emit("queue.bound", {"queue_item_id": "queue"})
            await attempt.event(dict(_entry_id=1, type="CUSTOM", name="chat_input_started",
                                     value=dict(message_ids=["msg"], queue_item_id="queue")))
            await attempt.event(dict(_entry_id=2, type="REPLY_START", reply_id="a"))
            await attempt.event(dict(_entry_id=3, type="TEXT_BLOCK_START", reply_id="a", block_id=0))
            event = dict(_entry_id=4, type="TEXT_BLOCK_DELTA", reply_id="a", block_id=0, delta="甲")
            producer = asyncio.create_task(attempt.event(event))
            await first.wait()
            duplicate = asyncio.create_task(attempt.event(event))
            await asyncio.sleep(0)
            release.set()
            await asyncio.gather(producer, duplicate)
            await attempt.event(dict(_entry_id=5, type="TEXT_BLOCK_START", reply_id="a", block_id=1))
            await attempt.event(dict(event, _entry_id=6, block_id=1, delta="乙"))
            await asyncio.gather(
                emit("tool.started", dict(_entry_id="summary", tool_call_id="T", name="lookup")),
                attempt.event(dict(event, _entry_id=7, block_id=1, delta="丙")),
            )
            await attempt.event(dict(_entry_id=8, type="REPLY_START", reply_id="b"))
            await attempt.event(dict(_entry_id=9, type="TEXT_BLOCK_START", reply_id="b", block_id=0))
            await attempt.event(dict(event, _entry_id=10, reply_id="b", delta="丁"))
        rows = await self.store.events(self.sid, 2)
        self.assertEqual([row.get("text", row["type"]) for row in rows], ["甲", "乙", "tool.started", "丙", "丁"])
        self.assertEqual([row["through"] for row in rows if "text" in row], [1, 2, 3, 4])

    async def test_overflow_reset_never_rewinds_directly_delivered_commits(self):
        sid, rid = self.sid, self.rid
        async with aclosing(self.events.subscribe(sid, 0)) as default, \
                   aclosing(self.events.subscribe(sid, 0, live=True)) as live:
            for stream in (default, live):
                self.assertEqual((await anext(stream))["seq"], 1)
            self.assertEqual((await anext(live))["type"], "stream.ready")
            self.events.publish(await self.store.append(rid, "run.started", {}))
            with patch("app.framework.runtime.events.MAX_FRAMES", 2):
                for n in range(1, 5):
                    row = await self.store.append(rid, "answer.delta", dict(text=str(n), first=n, through=n))
                    self.events.publish(row)
                    if n == 1:
                        for stream in (default, live):
                            self.assertEqual((await anext(stream))["seq"], 2)
                            self.assertEqual((await anext(stream))["seq"], 3)
            for stream in (default, live):
                with self.subTest(live=stream is live):
                    reset = await anext(stream)
                    self.assertEqual(reset["type"], "reset")
                    self.assertGreaterEqual(reset["seq"], 3)
                    self.assertLessEqual(reset["seq"], 6)
                    self.assertIsNone(await anext(stream, None))

    async def test_slow_subscriber_resets_alone_and_large_tool_is_replayed(self):
        sid, rid = self.sid, self.rid
        async with aclosing(self.events.subscribe(sid, 0)) as slow, aclosing(self.events.subscribe(sid, 0)) as fast:
            await anext(slow)
            await anext(fast)
            with patch("app.framework.runtime.events.MAX_FRAMES", 2):
                async with self.events.record(sid, rid) as emit:
                    await emit("run.started", {"_entry_id": "start"})
                    self.assertEqual((await anext(fast))["seq"], 2)
                    await emit("tool.started", dict(_entry_id="tool", tool_call_id="T", name="info"))
                    self.assertEqual((await anext(fast))["seq"], 3)
                    data = "中" * 180000
                    await emit("tool.finished", dict(_entry_id="end", tool_call_id="T", output=data))
                    self.assertEqual((await anext(fast))["output"], data)
                    self.assertEqual((await anext(slow))["type"], "reset")
                    self.assertIsNone(await anext(slow, None))

    async def test_delayed_enqueue_receipt_does_not_wait_for_blocked_body_flush(self):
        paused, release = asyncio.Event(), asyncio.Event()
        append = self.store.append

        async def pause(target, kind, data, **source):
            if kind == "answer.delta":
                paused.set()
                await release.wait()
            return await append(target, kind, data, **source)

        with patch.object(self.store, "append", pause):
            async with self.events.record(self.sid, self.rid) as emit:
                await emit("queue.bound", {"queue_item_id": "q"})
                await emit("run.started", {"_entry_id": "start"})
                await emit("answer.delta", dict(_entry_id=1, text="x" * 4096))
                try:
                    await asyncio.wait_for(paused.wait(), 2)
                    await asyncio.wait_for(emit("queue.bound", {"queue_item_id": "q"}), 0.5)
                finally:
                    release.set()

    async def test_approved_descriptions_share_limits_and_retry_without_duplicate_text(self):
        from app.framework.runtime.errors import DatabaseUnavailable
        from app.framework.runtime.output import RunOutput
        from app.framework.runtime.sessions import Sessions

        append = self.store.append
        attempts = []

        async def lose_once(target, kind, data, **source):
            row = await append(target, kind, data, **source)
            if kind == "thinking.delta":
                attempts.append(source["source_entry_id"])
                if len(attempts) == 1:
                    raise DatabaseUnavailable()
            return row

        block = dict(reply_id="a", block_index=0)
        payload = dict(block, text="private", _public_source="approved-v1")
        with self.assertRaises(ValueError):
            await self.store.append(self.rid, "thinking.delta", payload)
        sources = [*["好"] * 64, "界" * 1500]
        published = []
        output = RunOutput(self.store, self.sid, self.rid, "boot", published.append, self.events.preview)
        with patch.object(self.store, "append", lose_once):
            try:
                await output.emit("run.started", {"_entry_id": "start"})
                for text in sources:
                    await output.emit("thinking.delta", payload)
                    await output.publish_thinking("a", 0, text, "v1:" + "a" * 64)
                await output.emit("thinking.finished", block)
                await output.emit("thinking.delta", payload)
            finally:
                await output.close()
        descriptions = [row for row in await self.store.events(self.sid, 0) if row["type"] == "thinking.delta"]
        self.assertEqual([len(row["text"]) for row in descriptions], [1, 63, 1365, 135])
        self.assertEqual(attempts[0], attempts[1])
        self.assertTrue(all(self.rid in key and len(key) <= 128 for key in attempts))
        self.assertNotIn("_public_source", encode_event(descriptions[0]))
        self.assertNotIn("private", str(await self.store.events(self.sid, 0)))
        view = await Sessions(self.store).run(self.rid)
        self.assertEqual(view["thinking"][0]["text"], "")
        self.assertEqual("".join(row["text"] for row in descriptions), "好" * 64 + "界" * 1500)

    async def test_thinking_only_boundaries_apply_backpressure_and_stop_releases_waiter(self):
        from app.framework.runtime.errors import AgentStopped

        entered, release = asyncio.Event(), asyncio.Event()
        append = self.store.append

        async def stall(target, kind, data, **source):
            if kind == "thinking.started":
                entered.set()
                await release.wait()
            return await append(target, kind, data, **source)

        with patch.object(self.store, "append", stall), patch("app.framework.runtime.output.MAX_PENDING_PARTS", 1):
            async with self.events.record(self.sid, self.rid) as emit:
                await emit("run.started", {"_entry_id": "start"})
                block = dict(reply_id="a", block_index=0)
                try:
                    await emit("thinking.started", block)
                    await asyncio.wait_for(entered.wait(), 2)
                    waiter = asyncio.create_task(emit("thinking.finished", block))
                    await asyncio.sleep(0)
                    self.assertFalse(waiter.done())
                    self.events.stop(self.sid, self.rid)
                    with self.assertRaises(AgentStopped):
                        await asyncio.wait_for(waiter, 1)
                finally:
                    release.set()
        self.assertEqual([r["type"] for r in await self.store.events(self.sid, 2)], [])

    async def test_sdk_empty_duplicate_and_interrupted_thinking(self):
        from app.framework.agentscope.events import Attempt
        from app.framework.runtime.sessions import Sessions

        async with self.events.record(self.sid, self.rid) as emit:
            attempt = Attempt(self.rid, "msg", emit)
            await emit("queue.bound", {"queue_item_id": "queue"})
            await attempt.event(dict(_entry_id=1, type="CUSTOM", name="chat_input_started",
                                     value=dict(message_ids=["msg"], queue_item_id="queue")))
            await attempt.event(dict(_entry_id=2, type="REPLY_START", reply_id="a"))
            for i, (number, phase) in enumerate([(1, "START"), (1, "END"), (1, "DELTA"),
                                                  (0, "START"), (0, "DELTA"), (0, "DELTA"),
                                                  (0, "END"), (0, "END"), (0, "DELTA"),
                                                  (2, "START"), (2, "DELTA")], 3):
                event = dict(_entry_id=i, type="THINKING_BLOCK_" + phase, reply_id="a", block_id=number,
                             delta="private", created_at="2026-12-26T01:00:00" + ("Z" if phase == "END" else ""))
                await attempt.event(event)
                await attempt.event(event)
        await self.store.finish(self.rid, "interrupted")
        view = await Sessions(self.store).run(self.rid)
        self.assertEqual([(b["block_index"], b["status"]) for b in view["thinking"]],
                         [(0, "finished"), (1, "interrupted")])
        self.assertNotIn("duration_ms", str(view))
        self.assertNotIn("private", str(await self.store.events(self.sid, 0)))

    async def test_description_timer_and_same_block_in_two_runs(self):
        from app.framework.runtime.errors import StorageError
        from app.framework.runtime.output import RunOutput

        block = dict(reply_id="same", block_index=0)
        sources = []
        original = self.store.append

        async def capture(target, kind, data, **source):
            if kind.startswith("thinking."):
                key = source["source_entry_id"]
                self.assertIn(target, key)
                self.assertLessEqual(len(key), 128)
                sources.append(key)
            return await original(target, kind, data, **source)

        async def produce(rid):
            published = []
            output = RunOutput(self.store, self.sid, rid, "boot", published.append, self.events.preview)
            try:
                await output.emit("run.started", {"_entry_id": rid})
                await output.publish_thinking(**block, text="首片", proof="v1:" + "a" * 64)
                await output.drain()
                with patch.object(asyncio.get_running_loop(), "call_later") as timer:
                    await output.publish_thinking(**block, text="公开", proof="v1:" + "a" * 64)
                    delay, seal = timer.call_args.args
                    self.assertEqual(delay, 0.1)
                    seal()
                    timer.return_value.cancel.assert_called_once()
                await output.drain()
                self.assertEqual((await self.store.events(self.sid, published[-1]["seq"] - 1))[0]["text"], "公开")
                await output.emit("thinking.finished", block)
            finally:
                await output.close()
            self.assertEqual([e["type"] for e in published],
                             ["run.started", "thinking.delta", "thinking.delta", "thinking.finished"])
            with self.assertRaisesRegex(StorageError, "Conflicting event source"):
                await original(rid, "thinking.started", dict(block, block_index=1),
                               boot_id="boot", source_entry_id=sources[-3])
            await self.store.finish(rid, "completed", state={})

        with patch.object(self.store, "append", capture):
            await produce(self.rid)
            other = await self.store.accept("next", self.sid)
            await produce(other["run_id"])
        self.assertEqual(len(set(sources)), 6)

    async def test_interleaved_replies_number_their_own_thinking_blocks(self):
        from app.framework.agentscope.events import Attempt

        emitted = []

        async def observe(kind, data):
            if kind.startswith("thinking."):
                emitted.append((kind, data["reply_id"], data["block_index"]))

        attempt = Attempt(self.rid, "msg", observe)
        for i, key in enumerate("ab"):
            await attempt.event(dict(_entry_id=i, type="REPLY_START", reply_id=key))
        for i, (key, action) in enumerate([
            ("a", "START"), ("b", "START"), ("b", "DELTA"), ("a", "DELTA"),
            ("a", "END"), ("b", "END"), ("a", "DELTA"),
        ], 2):
            await attempt.event(dict(_entry_id=i, type="THINKING_BLOCK_" + action, reply_id=key,
                                     block_id=1, delta="private"))
        self.assertEqual(emitted, [("thinking.started", "b", 0), ("thinking.started", "a", 0),
                                   ("thinking.finished", "a", 0), ("thinking.finished", "b", 0)])

    async def test_deadline_wakes_blocked_thinking_and_only_drains_started_block(self):
        from app.framework.runtime.contracts import Executor, ReplyReader
        from app.framework.runtime.sessions import Sessions
        from support.run_tasks import development_runs

        release, blocked, woke = asyncio.Event(), asyncio.Event(), asyncio.Event()
        append = self.store.append

        async def delay(target, kind, data, **source):
            if kind == "thinking.started":
                blocked.set()
                await release.wait()
            return await append(target, kind, data, **source)

        async def execute(sid, rid, question, msg, base, emit, stopping, **kwargs):
            block = dict(reply_id="a", block_index=0)
            await emit("run.started", {"_entry_id": "start"})
            await emit("thinking.started", block)
            try:
                await emit("thinking.finished", block)
            finally:
                woke.set()

        executor = AsyncMock(spec=Executor)
        executor.execute.side_effect = execute
        runs = development_runs(self.store, executor, AsyncMock(spec=ReplyReader), timeout=0.5)
        self.addAsyncCleanup(runs.manager.close)
        with patch.object(self.store, "append", delay), patch("app.framework.runtime.output.MAX_PENDING_PARTS", 1):
            ids = await runs.accept("pressure")
            rid = ids["run_id"]
            task = active_task(runs, rid)
            try:
                await asyncio.wait_for(blocked.wait(), 1)
                await asyncio.wait_for(woke.wait(), 2)
                self.assertFalse(task.done())
            finally:
                release.set()
                await asyncio.wait_for(task, 2)
        view = await Sessions(self.store).run(rid)
        self.assertEqual(view["status"], "failed")
        self.assertEqual(view["thinking"], [])

    async def test_thinking_failure_at_capacity_wakes_waiter_without_publishing_a_finish(self):
        from app.framework.runtime.contracts import Executor, ReplyReader
        from app.framework.runtime.errors import StorageError
        from support.run_tasks import development_runs

        waiting, woke = asyncio.Event(), asyncio.Event()
        append = self.store.append

        async def broken(target, kind, data, **source):
            if kind == "thinking.started":
                await waiting.wait()
                raise StorageError("injected failure")
            return await append(target, kind, data, **source)

        async def execute(sid, rid, question, msg, base, emit, stopping, **kwargs):
            block = dict(reply_id="a", block_index=0)
            await emit("run.started", {"_entry_id": "start"})
            await emit("thinking.started", block)
            waiting.set()
            try:
                await emit("thinking.finished", block)
            finally:
                woke.set()

        executor = AsyncMock(spec=Executor)
        executor.execute.side_effect = execute
        runs = development_runs(self.store, executor, AsyncMock(spec=ReplyReader))
        self.addAsyncCleanup(runs.manager.close)
        with patch.object(self.store, "append", broken), patch("app.framework.runtime.output.MAX_PENDING_PARTS", 1):
            ids = await runs.accept("pressure")
            await asyncio.wait_for(active_task(runs, ids["run_id"]), 2)
        self.assertTrue(woke.is_set())
        self.assertEqual(await self.store.revision(ids["session_id"]), 2)
        self.assertEqual((await self.store.stream_head(ids["session_id"])).active_run_id, ids["run_id"])
