import unittest

from app.store import Store
from support.store_fixture import make_store_engine


class StoreTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.engine = await make_store_engine()
        self.addAsyncCleanup(self.engine.dispose)
        self.store = Store(self.engine, "test")

    async def test_stop_wins_over_late_success_and_failure_but_not_recovery(self):
        for status in ("completed", "failed", "interrupted"):
            ids = await self.store.accept("question")
            sid, rid = ids["session_id"], ids["run_id"]
            self.assertEqual(await self.store.stop(rid), "stopping")
            result = await self.store.finish(rid, status, state={}, error_message="candidate")
            expected = "interrupted" if status == "interrupted" else "stopped"
            self.assertEqual(result, expected)
            self.assertIsNone((await self.store.session(sid))["context_head_run_id"])
            self.assertEqual((await self.store.run(rid))["error"], "candidate" if status == "interrupted" else None)
            self.assertEqual(await self.store.finish(rid, "completed", state={}), expected)
            self.assertEqual(len([e for e in await self.store.events(sid, 0) if e["type"] == "run.ended"]), 1)

    async def test_first_input_commits_run_and_event_at_same_cursor(self):
        ids = await self.store.accept("first question")
        view = await self.store.session(ids["session_id"])
        self.assertEqual(view["title"], "first question")
        self.assertEqual(view["active_run_id"], ids["run_id"])
        self.assertEqual(view["runs"][0]["status"], "accepted")
        self.assertEqual(view["cursor"], 1)
        self.assertEqual((await self.store.events(ids["session_id"], 0))[0]["type"], "run.accepted")

    async def test_old_retry_has_original_checkpoint_and_owns_new_head_only_after_success(self):
        from app.store import Busy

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
        self.assertEqual((await self.store.session(sid))["context_head_run_id"], c)
        failed = retry
        retry = (await self.store.retry(failed))["run_id"]
        execution = await self.store.execution(retry)
        self.assertEqual(execution["base_state"], {"history": ["A"]})
        self.assertEqual(execution["original_run_id"], b)
        self.assertEqual(execution["retry_of_run_id"], failed)
        await self.store.finish(retry, "completed", state={"history": ["A", "B2"]})
        self.assertEqual((await self.store.session(sid))["context_head_run_id"], retry)
        snap = await self.store.run(retry)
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
        snap = await self.store.run(rid)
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

        store = Store(self.engine, "test", read_replies=read, title=title)
        self.assertEqual((await store.run(rid))["answer"], "fulltail")
        self.assertEqual((await store.sessions())[0]["title"], "SDK title")

    async def test_polling_one_run_only_reads_its_own_sdk_replies(self):
        from unittest.mock import AsyncMock
        read = AsyncMock(return_value=[])
        store = Store(self.engine, "test", read_replies=read)
        first = await store.accept("first")
        sid = first["session_id"]
        await store.bind(first["run_id"], reply_id="old")
        await store.finish(first["run_id"], "completed", state={})
        second = (await store.accept("second", sid))["run_id"]
        self.assertEqual((await store.run(second))["status"], "accepted")
        read.assert_not_awaited()
        await store.bind(second, reply_id="new")
        await store.finish(second, "completed", state={})
        self.assertEqual((await store.run(second))["base_run_id"], first["run_id"])
        read.assert_awaited_once_with(sid, ["new"])

    async def test_legacy_tool_events_merge_only_with_an_unambiguous_reply(self):
        async def read(sid, replies):
            return [dict(type="tool", reply_id=reply, tool_call_id=call, status="success", output=output)
                    for reply, call, output in (("A", "unique", "final"), ("A", "reused", "one"),
                                                ("B", "reused", "two"))]

        store = Store(self.engine, "test", read_replies=read)
        rid = (await store.accept("history"))["run_id"]
        for reply in ("A", "B"):
            await store.bind(rid, reply_id=reply)
        for call in ("unique", "reused"):
            await store.append(rid, "tool.started", {"tool_call_id": call, "source": "local"})
            await store.append(rid, "tool.output", {"tool_call_id": call, "output": "old"})
        await store.finish(rid, "completed", state={})
        tools = (await store.run(rid))["tools"]
        self.assertCountEqual(
            [(t["tool_call_id"], t.get("reply_id"), t.get("source"), t["output"]) for t in tools],
            [("unique", "A", "local", "final"), ("reused", None, "local", "old"),
             ("reused", "A", None, "one"), ("reused", "B", None, "two")],
        )

    async def test_sdk_read_cannot_publish_a_concurrently_deleted_run(self):
        from app.store import Missing

        ids = await self.store.accept("question")
        rid = ids["run_id"]
        await self.store.bind(rid, reply_id="reply")
        await self.store.finish(rid, "completed", state={})

        async def read_after_delete(sid, reply_ids):
            await self.store.delete(sid)
            return []

        store = Store(self.engine, "test", read_replies=read_after_delete)
        with self.assertRaises(Missing):
            await store.run(rid)

    async def test_deleted_history_is_hidden_until_owned_cleanup_finishes(self):
        from app.store import Busy, Missing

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
            await self.store.run(rid)
        with self.assertRaises(Missing):
            await self.store.events(sid, 0)
        self.assertEqual(await other.pending_deletions(), [])
        self.assertEqual(await self.store.pending_deletions(), [sid])
        await self.store.purge(sid)
        self.assertEqual(await self.store.pending_deletions(), [])
