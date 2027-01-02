import asyncio
import unittest
from unittest.mock import AsyncMock

import sqlalchemy as sa

from app.framework.db.store import Store
from app.framework.runtime.contracts import Executor, ReplyReader
from support.run_tasks import development_runs
from app.framework.runtime.sessions import Sessions
from support.run_tasks import active_task
from support.store_fixture import development_store, make_shutdown_engine, make_store_engine


class StoreTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.engine = await make_store_engine()
        self.addAsyncCleanup(self.engine.dispose)
        self.app_store = Store(self.engine, "test")
        self.store = development_store(self.app_store)
        self.history = Sessions(self.store)

    async def test_optional_observation_and_required_event_can_overlap(self):
        from datetime import UTC, datetime
        from app.framework.runtime.contracts import ObservationSnapshot

        ids = await self.store.accept("concurrent")
        snapshot = ObservationSnapshot(**ids, app_name="service", app_version="v1", template_version="v1",
                                       agent_id="test", started_at=datetime.now(UTC), revision=1)
        await asyncio.gather(
            self.store.save_observation(snapshot), self.store.append(ids["run_id"], "run.started", {}),
        )
        self.assertEqual((await self.store.execution(ids["run_id"]))["status"], "running")

    async def test_same_app_isolation_precedes_busy_and_maintenance_never_claims(self):
        from app.framework.runtime.contracts import Owner
        from app.framework.runtime.errors import Missing

        app = Store(self.engine, "test")
        alice = app.for_owner(Owner(app_id="test", kind="user", user_id="local"))
        bob = app.for_owner(Owner(app_id="test", kind="user", user_id="Local"))
        dev = app.for_owner(Owner(app_id="test", kind="development", user_id="local"))
        with self.assertRaises(ValueError):
            app.for_owner(Owner(app_id="other", kind="user", user_id="local"))
        ids = await alice.accept("mine")
        sid, rid = ids["session_id"], ids["run_id"]
        for other in (bob, dev):
            self.assertEqual(await other.visible_sessions(), set())
            self.assertEqual(await other.sessions(), [])
            for command, args in [(other.accept, ("bad", sid)), (other.retry, (rid,)), (other.stop, (rid,)),
                                  (other.delete, (sid,)), (other.execution, (rid,)), (other.revision, (sid,)),
                                  (other.bind, (rid, "queue")), (other.finish, (rid, "failed")),
                                  (other.stage_output, (rid, "reply", {})), (other.append, (rid, "run.started", {})),
                                  (other.event_page, (sid, 0, 1, 1)), (other.tool_starts_at_cursor, (sid, 1))]:
                with self.subTest(command=command.__name__), self.assertRaises(Missing):
                    await command(*args)
        with self.assertRaises(Missing):
            await app.legacy_deletion(sid)
        await app.purge(sid)
        self.assertEqual((await alice.stream_head(sid)).active_run_id, rid)
        await app.recover()
        self.assertEqual((await alice.execution(rid))["status"], "interrupted")
        await alice.delete(sid)
        self.assertEqual(await app.pending_deletions(), [sid])
        self.assertFalse(await app.legacy_deletion(sid))
        await app.purge(sid)
        self.assertEqual(await app.pending_deletions(), [])

    async def test_execution_rejects_corrupt_cross_session_references(self):
        from app.framework.db.schema import runs
        from app.framework.runtime.errors import ContextChanged, StorageError

        foreign = await self.store.accept("other")
        await self.store.finish(foreign["run_id"], "completed", state={"secret": 1})
        ids = await self.store.accept("mine", context={"id": 1})
        rid = ids["run_id"]
        with self.assertRaises(ContextChanged):
            await self.store.retry(rid, {"id": True})
        async with self.engine.connect() as conn:
            key = await conn.scalar(sa.select(runs.c.id).where(runs.c.run_no == foreign["run_id"]))
        for column in ("base_run_id", "original_run_id", "retry_of_run_id"):
            async with self.engine.begin() as conn:
                changes = dict(base_run_id=None, retry_of_run_id=None, original_run_id=None)
                changes[column] = key
                await conn.execute(runs.update().where(runs.c.run_no == rid).values(**changes))
            with self.subTest(column=column), self.assertRaises(StorageError):
                await self.store.execution(rid)

    async def test_restore_defers_locked_workspace_but_recovers_other_runs_and_retries(self):
        from app.framework.runtime.runs import Runs

        reader = AsyncMock(spec=ReplyReader)
        manager = Runs(self.app_store, AsyncMock(spec=Executor), reader)
        for _ in range(2):
            ids = await self.store.accept("remove")
            await self.store.finish(ids["run_id"], "failed")
            await self.store.delete(ids["session_id"])
        locked, other = await self.app_store.pending_deletions()
        active = await self.store.accept("interrupted")

        async def remove(sid, *, legacy):
            if sid == locked:
                raise PermissionError("private workspace path")

        reader.delete_session.side_effect = remove
        with self.assertLogs("app.framework.runtime.observation_log", level="WARNING") as logs:
            await manager.restore()
        self.assertIn(locked, logs.output[0])
        self.assertNotIn("private workspace path", logs.output[0])
        reader.delete_session.assert_any_await(other, legacy=False)
        self.assertEqual(await self.app_store.pending_deletions(), [locked])
        self.assertEqual((await self.store.execution(active["run_id"]))["status"], "interrupted")

        reader.delete_session.side_effect = None
        await manager.restore()
        self.assertEqual(await self.app_store.pending_deletions(), [])

    async def test_restore_propagates_database_purge_failure(self):
        from app.framework.runtime.errors import StorageError
        from app.framework.runtime.runs import Runs

        ids = await self.store.accept("remove")
        await self.store.finish(ids["run_id"], "failed")
        await self.store.delete(ids["session_id"])
        manager = Runs(self.app_store, AsyncMock(spec=Executor), AsyncMock(spec=ReplyReader))
        self.app_store.purge = AsyncMock(side_effect=StorageError())
        with self.assertRaises(StorageError):
            await manager.restore()
        self.assertEqual(await self.app_store.pending_deletions(), [ids["session_id"]])

    async def _write_accepted(self, rid, change):
        from app.framework.db.schema import events as event_table, runs as run_table
        async with self.engine.begin() as conn:
            run_id = await conn.scalar(sa.select(run_table.c.id).where(run_table.c.run_no == rid))
            rows = (await conn.execute(sa.select(event_table.c.id, event_table.c.payload).where(
                event_table.c.run_id == run_id, event_table.c.event_type == "run.accepted"))).all()
            for row in rows:
                await conn.execute(event_table.update().where(event_table.c.id == row.id)
                                   .values(payload=change(dict(row.payload))))

    async def _make_legacy(self, rid):
        await self._write_accepted(rid, lambda payload: {
            key: value for key, value in payload.items() if key != "require_tool_start"})

    async def _delete_accepted(self, rid):
        from app.framework.db.schema import events as event_table, runs as run_table
        async with self.engine.begin() as conn:
            run_id = await conn.scalar(sa.select(run_table.c.id).where(run_table.c.run_no == rid))
            await conn.execute(event_table.delete().where(
                event_table.c.run_id == run_id, event_table.c.event_type == "run.accepted"))

    async def test_fragment_ranges_are_limited_to_the_active_success_branch(self):
        from app.framework.runtime.contracts import Fragment, Owner
        from app.framework.runtime.errors import StorageError

        ids = await self.store.accept("first")
        sid, owner = ids["session_id"], ids["run_id"]
        state = dict(version=1, refs=[dict(ref="data", owner_run_id=owner, origin=dict(run_id=owner))])
        pages = tuple(Fragment("data", i, i, 1, "json", str(i)) for i in range(3))
        with self.assertRaises(StorageError):
            await self.store.finish(owner, "completed", state=state, fragments=(*pages, pages[0]))
        self.assertIsNone((await self.history.session(sid))["context_head_run_id"])
        for _ in range(2):
            self.assertEqual(await self.store.finish(owner, "completed", state=state, fragments=pages), "completed")
        current = (await self.store.accept("next", sid))["run_id"]
        query = current, owner, "data", 1, 1
        self.assertEqual(await self.store.read_fragments(*query), pages[1:2])
        for other in (development_store(Store(self.engine, "other")),
                      self.app_store.for_owner(Owner(app_id="test", kind="user", user_id="other"))):
            self.assertFalse(await other.can_read(current))
            self.assertEqual(await other.read_fragments(*query), ())
        await self.store.stop(current)
        self.assertEqual(await self.store.read_fragments(*query), ())
        self.assertEqual(await self.store.finish(current, "completed", state=state, fragments=pages), "stopped")
        branch = (await self.store.retry(owner))["run_id"]
        other = (await self.store.accept("other"))["run_id"]
        for run in (branch, other):
            self.assertEqual(await self.store.read_fragments(run, *query[1:]), ())
        await self.app_store.recover()
        await self.store.delete(sid)
        self.assertEqual(await self.store.read_fragments(*query), ())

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
        runs = development_runs(self.store, executor, AsyncMock(spec=ReplyReader))
        self.addAsyncCleanup(runs.manager.close)

        async def execute(sid, rid, question, input_id, base, emit, stop_requested, *, accepted, expires_at):
            await emit("run.started", {"_entry_id": "started"})
            child = asyncio.create_task(asyncio.sleep(0))
            child.cancel()
            await child

        executor.execute.side_effect = execute
        ids = await runs.accept("first")
        sid, rid = ids["session_id"], ids["run_id"]
        with self.assertRaises(asyncio.CancelledError):
            await active_task(runs, rid)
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
        runs = development_runs(self.store, executor, AsyncMock(spec=ReplyReader))
        self.addAsyncCleanup(runs.manager.close)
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
        task = active_task(runs, rid)
        self.assertEqual(await runs.stop(rid), "stopping")
        with self.assertRaises(asyncio.CancelledError):
            await asyncio.wait_for(task, 1)
        events = await self.store.events(sid, 0)
        self.assertEqual([e["type"] for e in events], ["run.accepted", "run.started", "run.stopping", "run.ended"])
        self.assertEqual(events[-1]["status"], "stopped")
        self.assertIsNone(events[-1]["error_code"])
        self.assertIsNone((await self.history.session(sid))["active_run_id"])

    async def test_close_and_restart_interrupt_pending_stops(self):
        app_store = Store(await make_shutdown_engine(self), "test")
        store = development_store(app_store)
        history = Sessions(store)
        runs = development_runs(store, AsyncMock(spec=Executor), AsyncMock(spec=ReplyReader))
        for shutdown in (True, False):
            ids = await store.accept("stop")
            rid = ids["run_id"]
            await store.stop(rid)
            if shutdown:
                runs.dispatch(ids, None)
                await runs.manager.close()
            else:
                await app_store.recover()
            self.assertEqual((await history.run(rid))["status"], "interrupted")

    async def test_unsuccessful_attempts_only_project_confirmed_events(self):
        read = AsyncMock(return_value=[dict(reply_id="A", block_index=0, type="text", text="late")])
        history = Sessions(self.store, read_replies=read)
        for status in ("failed", "stopped", "interrupted"):
            with self.subTest(status=status):
                ids = await self.store.accept("first")
                rid, sid = ids["run_id"], ids["session_id"]
                await self.store.bind(rid, reply_id="A")
                await self.store.append(rid, "answer.delta", dict(reply_id="A", block_index=0, text="prefix"))
                await self.store.finish(rid, status)
                self.assertEqual((await history.run(rid))["answer"], "prefix")
                self.assertEqual((await history.session(sid))["runs"][0]["answer"], "prefix")
                read.assert_not_awaited()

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

    async def test_revocation_before_tool_event_or_staged_result_commit_rolls_back(self):
        from app.framework.runtime.errors import AccessDenied

        ids = await self.store.accept("first", output_type="report")
        sid, rid = ids["session_id"], ids["run_id"]
        await self.store.bind(rid, reply_id="A")
        before = await self.store.revision(sid)

        def deny():
            raise AccessDenied()

        with self.assertRaises(AccessDenied):
            await self.store.append(rid, "tool.output", {"output": "late"}, check_active=deny)
        with self.assertRaises(AccessDenied):
            await self.store.stage_output(rid, "A", {"value": "late"}, check_active=deny)
        self.assertEqual(await self.store.revision(sid), before)
        self.assertEqual(await self.store.finish(rid, "completed", state={}), "failed")

    async def test_invalidated_success_rolls_back_state_output_and_terminal_event(self):
        from app.framework.runtime.errors import AccessDenied

        ids = await self.store.accept("first", output_type="report")
        sid, rid = ids["session_id"], ids["run_id"]
        await self.store.bind(rid, reply_id="A")
        await self.store.stage_output(rid, "A", {"value": "draft"})
        before = await self.store.revision(sid)
        active = True

        def check():
            if not active:
                raise AccessDenied()

        def revoke_during_write(conn, cursor, statement, parameters, context, executemany):
            nonlocal active
            if statement.startswith("UPDATE"):
                active = False

        sa.event.listen(self.engine.sync_engine, "after_cursor_execute", revoke_during_write)
        try:
            with self.assertRaises(AccessDenied):
                delivery = dict(answer="draft[1]", citations=[{"number": 1}], origins={})
                await self.store.finish(rid, "completed", state={"private": 1}, check_active=check,
                                        knowledge_delivery=delivery)
        finally:
            sa.event.remove(self.engine.sync_engine, "after_cursor_execute", revoke_during_write)
        self.assertEqual(await self.store.revision(sid), before)
        self.assertIsNone((await self.history.session(sid))["context_head_run_id"])
        async with self.engine.connect() as conn:
            from app.framework.db.schema import runs
            self.assertIsNone(await conn.scalar(sa.select(runs.c.knowledge_delivery)))
        self.assertEqual(await self.store.finish(rid, "failed", error_code="access_revoked"), "failed")
        self.assertIsNone((await self.history.run(rid))["structured_output"])
        self.assertEqual(await self.store.finish(rid, "completed", state={}, check_active=check), "failed")
        self.assertEqual(await self.store.revision(sid), before + 1)

    async def test_committed_stop_wins_over_all_online_outcomes(self):
        for status in ("completed", "failed", "interrupted"):
            ids = await self.store.accept("question")
            sid, rid = ids["session_id"], ids["run_id"]
            self.assertEqual(await self.store.stop(rid), "stopping")
            delivery = dict(answer="candidate[1]", citations=[{"number": 1}], origins={})
            result = await self.store.finish(rid, status, state={}, error_message="candidate",
                                             knowledge_delivery=delivery)
            view = await self.history.run(rid)
            self.assertEqual((view["answer"], view["citations"]), ("", []))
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
        follow = (await self.store.accept("D", sid))["run_id"]
        self.assertEqual((await self.store.execution(follow))["base_branch"], (a, retry))
        await self.store.finish(follow, "failed")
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
        await self.app_store.recover()
        await self.app_store.recover()
        snap = await self.history.run(rid)
        self.assertEqual((snap["answer"], snap["status"]), ("partial", "interrupted"))
        self.assertEqual(snap["citations"], [])
        self.assertIsNone((await self.history.session(sid))["context_head_run_id"])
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

        read.reset_mock()
        read.return_value = [dict(reply_id=key, block_index=0, type="text", text=key) for key in ("new", "old")]
        view = await history.session(sid)
        read.assert_awaited_once_with(sid, ["old", "new"])
        self.assertEqual([run["answer"] for run in view["runs"]], ["old", "new"])


    async def test_new_runs_record_the_acceptance_marker_once(self):
        ids = await self.store.accept("first")
        events = await self.store.events(ids["session_id"], 0)
        self.assertEqual(events[0]["type"], "run.accepted")
        self.assertIs(events[0]["require_tool_start"], True)
        self.assertEqual(sum(event["type"] == "run.accepted" for event in events), 1)

    async def test_output_type_is_saved_on_accept_and_exposed_in_execution_and_history(self):
        ids = await self.store.accept("report", output_type="risk")
        rid, sid = ids["run_id"], ids["session_id"]
        execution = await self.store.execution(rid)
        self.assertEqual(execution["output_type"], "risk")
        view = await self.history.run(rid)
        self.assertEqual((view["output_type"], view["structured_output"]), ("risk", None))
        session = await self.history.session(sid)
        self.assertEqual((session["runs"][0]["output_type"], session["runs"][0]["structured_output"]),
                         ("risk", None))
        await self.store.finish(rid, "completed", state={})
        self.assertIsNone((await self.history.run(rid))["structured_output"])

    async def test_plain_text_run_has_no_output_type_and_no_structured_output(self):
        ids = await self.store.accept("plain")
        view = await self.history.run(ids["run_id"])
        self.assertIsNone(view["output_type"])
        self.assertIsNone(view["structured_output"])

    async def test_structured_rebuild_reads_manifests_once_and_respects_each_branch_prefix(self):
        from types import SimpleNamespace
        from app.framework.db.schema import runs
        from app.framework.runtime.contracts import Owner
        from app.framework.runtime.runs import UserRuns

        sid, branch = None, []
        for label in ("public", "protected", "future", "last"):
            ids = await self.store.accept(label, sid, output_type="risk")
            sid, rid = ids["session_id"], ids["run_id"]
            branch.append(rid)
            await self.store.bind(rid, reply_id=label)
            await self.store.stage_output(rid, label, {"label": label})
            source = dict(kind="data", source=["reading"], initiator="business", origin_run_id=rid,
                          public=label != "protected", scope_ref="private" if label == "protected" else None)
            await self.store.finish(rid, "completed", state={"private": label},
                                    manifest={"version": 1, "sources": [source]})
        # A later origin must not make the third turn's malformed manifest valid.
        async with self.engine.begin() as conn:
            await conn.execute(runs.update().where(runs.c.run_no == branch[2]).values(
                access_manifest={"version": 1, "sources": [source]}))
        current = await self.store.accept("next", sid)
        info = await self.store.execution(current["run_id"])
        other = self.app_store.for_owner(Owner(app_id="test", kind="user", user_id="other"))
        self.assertEqual(await other.structured_manifests(sid, tuple(branch)), {})

        queries = []

        @sa.event.listens_for(self.engine.sync_engine, "before_cursor_execute")
        def record(conn, cursor, statement, parameters, context, executemany):
            queries.append(statement.lower())

        service = SimpleNamespace(can_restore=lambda _: False, rebuild=lambda sid, turns: turns)
        bound = SimpleNamespace(store=self.store, service=service, history=self.history)
        turns = await UserRuns._starting_point(bound, info, SimpleNamespace(check_active=lambda: None))
        self.assertEqual([(t.run_id, t.question, t.structured_output) for t in turns], [
            (branch[0], "public", {"label": "public"}), (branch[3], "last", {"label": "last"}),
        ])
        query, = [sql for sql in queries if "access_manifest" in sql]
        self.assertNotIn("success_state", query.partition("from")[0])
        self.assertNotIn("for update", query)
        self.assertFalse(any("recursive" in sql for sql in queries))

    async def test_structured_output_is_public_only_for_completed_typed_runs(self):
        from app.framework.db.schema import runs as run_table

        async def store_value(rid, value):
            async with self.engine.begin() as conn:
                await conn.execute(run_table.update().where(run_table.c.run_no == rid)
                                   .values(structured_output=value))

        typed = await self.store.accept("typed", output_type="risk")
        await store_value(typed["run_id"], {"level": "high"})
        self.assertIsNone((await self.history.run(typed["run_id"]))["structured_output"])
        await self.store.finish(typed["run_id"], "completed", state={})
        self.assertEqual((await self.history.run(typed["run_id"]))["structured_output"], {"level": "high"})

        empty = await self.store.accept("empty", output_type="risk")
        await store_value(empty["run_id"], {})
        await self.store.finish(empty["run_id"], "completed", state={})
        self.assertEqual((await self.history.run(empty["run_id"]))["structured_output"], {})

        text = await self.store.accept("text")
        await store_value(text["run_id"], {"level": "high"})
        await self.store.finish(text["run_id"], "completed", state={})
        self.assertIsNone((await self.history.run(text["run_id"]))["structured_output"])

        failed = await self.store.accept("failed", output_type="risk")
        await store_value(failed["run_id"], {"level": "high"})
        await self.store.finish(failed["run_id"], "failed")
        self.assertIsNone((await self.history.run(failed["run_id"]))["structured_output"])
        async with self.engine.connect() as conn:
            self.assertIsNone(await conn.scalar(
                sa.select(run_table.c.structured_output).where(run_table.c.run_no == failed["run_id"])))

    async def test_retry_input_includes_output_type_and_mismatch_is_rejected(self):
        from app.framework.runtime.contracts import RetryInput
        from app.framework.runtime.errors import OutputTypeUnavailable

        first = await self.store.accept("report", output_type="risk")
        rid, sid = first["run_id"], first["session_id"]
        await self.store.finish(rid, "completed", state={})
        self.assertEqual(await self.store.retry_input(rid), RetryInput(None, "risk", session_id=sid))
        retry = await self.store.retry(rid, output_type="risk")
        self.assertEqual((await self.store.execution(retry["run_id"]))["output_type"], "risk")
        await self.store.finish(retry["run_id"], "failed")
        with self.assertRaises(OutputTypeUnavailable):
            await self.store.retry(rid, output_type="other")
        with self.assertRaises(OutputTypeUnavailable):
            await self.store.retry(rid)
        self.assertEqual(len((await self.history.session(sid))["runs"]), 2)
        plain = await self.store.accept("plain")
        await self.store.finish(plain["run_id"], "completed", state={})
        self.assertEqual(await self.store.retry_input(plain["run_id"]), RetryInput(None, None, session_id=plain["session_id"]))

    async def test_tool_finished_projects_output_status_and_explicit_empty_values(self):
        ids = await self.store.accept("tools")
        rid = ids["run_id"]
        await self.store.bind(rid, reply_id="A")

        def model_start(call, invocation):
            return {"reply_id": "A", "tool_call_id": call, "name": "lookup", "source": "local",
                    "initiator": "model", "invocation_id": invocation, "result_source": "public_event"}

        for call, invocation, output, status in (
            ("c1", "i1", [], "available"), ("c2", "i2", None, "hidden"), ("c3", "i3", {"items": []}, "available"),
        ):
            started = model_start(call, invocation)
            await self.store.append(rid, "tool.started", started)
            await self.store.append(rid, "tool.finished", {**started, "status": "success",
                                                          "output": output, "output_status": status})
        await self.store.finish(rid, "completed", state={})
        tools = {tool["tool_call_id"]: tool for tool in (await self.history.run(rid))["tools"]}
        self.assertEqual((tools["c1"]["output_status"], tools["c1"]["output"]), ("available", []))
        self.assertEqual((tools["c2"]["output_status"], tools["c2"]["output"]), ("hidden", None))
        self.assertEqual((tools["c3"]["output_status"], tools["c3"]["output"]), ("available", {"items": []}))

    async def test_new_run_merges_sdk_tool_block_only_for_unique_sdk_marked_model_start(self):
        async def read(sid, replies):
            return [dict(type="tool", reply_id="A", tool_call_id="call", status="success", output="sdk-final")]

        history = Sessions(self.store, read_replies=read)
        ids = await self.store.accept("history")
        rid, sid = ids["run_id"], ids["session_id"]
        await self.store.bind(rid, reply_id="A")
        started = dict(reply_id="A", tool_call_id="call", name="lookup", source="local",
                       initiator="model", invocation_id="invocation", result_source="sdk")
        await self.store.append(rid, "tool.started", started)
        await self.store.append(rid, "tool.finished", {**started, "status": "success",
                                                      "output": "streamed", "output_status": "available"})
        await self.store.finish(rid, "completed", state={})
        tool, = (await history.run(rid))["tools"]
        self.assertEqual((tool["output"], tool["status"], tool["output_status"], tool["invocation_id"]),
                         ("sdk-final", "success", "available", "invocation"))
        self.assertNotIn("result_source", tool)
        self.assertEqual((await history.session(sid))["runs"][0]["tools"], [tool])

    async def test_new_run_does_not_merge_sdk_tool_blocks_without_a_trusted_start(self):
        async def read(sid, replies):
            return [dict(type="tool", reply_id="A", tool_call_id="call", status="success", output="sdk-final")]

        history = Sessions(self.store, read_replies=read)
        start = dict(reply_id="A", tool_call_id="call", name="lookup", source="local",
                     initiator="model", invocation_id="invocation")

        async def run_case(start_payloads, *, change=None, delete_accepted=False):
            ids = await self.store.accept("history")
            rid = ids["run_id"]
            await self.store.bind(rid, reply_id="A")
            if delete_accepted:
                await self._delete_accepted(rid)
            if change is not None:
                await self._write_accepted(rid, change)
            for payload in start_payloads:
                await self.store.append(rid, "tool.started", payload)
            await self.store.finish(rid, "completed", state={})
            return (await history.run(rid))["tools"]

        self.assertEqual(await run_case([]), [])
        self.assertNotIn("sdk-final", str(await run_case([start])))
        self.assertNotIn("sdk-final", str(await run_case([{**start, "result_source": "public_event"}])))
        self.assertNotIn("sdk-final", str(await run_case([
            {**start, "result_source": "sdk"}, {**start, "invocation_id": "second", "result_source": "sdk"}])))
        self.assertNotIn("sdk-final", str(await run_case([{**start, "result_source": "sdk"}],
                                                         delete_accepted=True)))
        self.assertNotIn("sdk-final", str(await run_case(
            [{**start, "result_source": "sdk"}],
            change=lambda payload: {**payload, "require_tool_start": False})))


    async def test_legacy_tool_events_merge_only_with_an_unambiguous_reply(self):
        async def read(sid, replies):
            return [dict(type="tool", reply_id=reply, tool_call_id=call, status="success", output=output)
                    for reply, call, output in (("A", "unique", "final"), ("A", "reused", "one"),
                                                ("B", "reused", "two"))]

        store = self.store
        history = Sessions(store, read_replies=read)
        rid = (await store.accept("history"))["run_id"]
        await self._make_legacy(rid)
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

    async def test_detail_reuses_unchanged_snapshot_after_sdk_reads(self):
        ids = await self.store.accept("question")
        await self.store.bind(ids["run_id"], reply_id="first")
        await self.store.finish(ids["run_id"], "completed", state={})
        self.store.snapshot = AsyncMock(wraps=self.store.snapshot)
        read = AsyncMock(return_value=[])
        history = Sessions(self.store, title=AsyncMock(return_value="title"), read_replies=read)
        view = await history.session(ids["session_id"])
        self.assertEqual(view["title"], "title")
        read.assert_awaited_once()
        self.store.snapshot.assert_awaited_once()

    async def test_detail_reloads_if_another_turn_started_during_sdk_read(self):
        ids = await self.store.accept("first")
        await self.store.finish(ids["run_id"], "completed", state={})

        async def title(sid):
            await self.store.accept("second", sid)
            return "title"

        view = await Sessions(self.store, title=title).session(ids["session_id"])
        self.assertEqual([run["input"] for run in view["runs"]], ["first", "second"])
        self.assertEqual(view["active_run_id"], view["runs"][-1]["run_id"])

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
            await development_store(other).delete(sid)
        await self.store.delete(sid)
        self.assertEqual(await self.store.sessions(), [])
        with self.assertRaises(Missing):
            await self.history.run(rid)
        with self.assertRaises(Missing):
            await self.store.events(sid, 0)
        self.assertEqual(await other.pending_deletions(), [])
        self.assertEqual(await self.app_store.pending_deletions(), [sid])
        await self.app_store.purge(sid)
        self.assertEqual(await self.app_store.pending_deletions(), [])

    async def test_finish_translates_only_transient_driver_failures_as_retryable(self):
        from unittest.mock import Mock
        from asyncpg.exceptions import CannotConnectNowError, TooManyConnectionsError
        from sqlalchemy.exc import OperationalError, TimeoutError as PoolTimeout
        from app.framework.runtime.errors import DatabaseUnavailable, StorageError

        engine = Mock()
        store = development_store(Store(engine, "test"))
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
