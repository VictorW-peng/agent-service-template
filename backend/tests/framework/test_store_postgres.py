"""Optional acceptance on an explicitly selected, migrated PostgreSQL test DB."""

import asyncio
import os
import unittest
from contextlib import asynccontextmanager
from unittest.mock import AsyncMock
from uuid import uuid4

from app.framework.agentscope.schema import sdk_schema
from app.framework.db.connection import create_engine
from app.framework.db.migrations import verify
from app.extensions import BusinessFailure
from app.framework.runtime.runs import Runs
from app.framework.runtime.sessions import Sessions
from app.framework.runtime.errors import Busy, DatabaseUnavailable, Missing
from app.framework.db.store import Store
from support.store_fixture import development_store


@unittest.skipUnless(
    os.environ.get("STORE_TEST_POSTGRESQL_URL"), "requires migrated PostgreSQL test database"
)
class PostgreSQLTests(unittest.IsolatedAsyncioTestCase):
    async def test_native_segment_reconnect_page_expiry_and_cleanup(self):
        from unittest.mock import patch
        from app.framework.db import thinking
        from app.framework.runtime.events import Events

        url = os.environ["STORE_TEST_POSTGRESQL_URL"]
        engine = create_engine(url)
        self.addAsyncCleanup(engine.dispose)
        app_id = "native-" + uuid4().hex
        app = Store(engine, app_id, thinking_policy="verified")
        owner = development_store(app)
        ids = await owner.accept("fixture")
        sid, rid = ids["session_id"], ids["run_id"]

        async def cleanup():
            await app.recover()
            if sid in await owner.visible_sessions():
                await owner.delete(sid)
            await app.purge(sid)

        self.addAsyncCleanup(cleanup)
        events = Events(owner)
        async with events.record(sid, rid) as emit:
            await emit("run.started", {"_entry_id": "start"})
            channel = events.outputs[sid, rid]
            await channel.publish_thinking("reply", 0, "测试" * 1000, "v1:" + "f" * 64)
            await emit("thinking.finished", dict(reply_id="reply", block_index=0, duration_ms=50))
        await owner.finish(rid, "interrupted")
        peer = development_store(Store(engine, app_id, thinking_policy="verified"))
        block, = (await Sessions(peer).run(rid))["thinking"]
        self.assertEqual(block["through"], 2)
        page = await peer.thinking_page(rid, "reply", 0, 0, 2)
        self.assertEqual("".join(p["text"] for p in page["parts"]), "测试" * 1000)
        self.assertEqual((await peer.thinking_status(rid, "reply", 0))["body_status"], "available")
        with patch.object(thinking, "now_ms", return_value=block["expires_at"]):
            self.assertTrue(await thinking.sweep(app))
            self.assertFalse(await thinking.sweep(app))
            self.assertEqual((await peer.thinking_page(rid, "reply", 0, 0, 2))["body_status"], "expired")
            self.assertGreater((await peer.stream_head(sid)).minimum, 0)

    async def test_migrated_owner_constraints_and_index(self):
        from sqlalchemy import text
        from sqlalchemy.exc import IntegrityError

        engine = create_engine(os.environ["STORE_TEST_POSTGRESQL_URL"])
        self.addAsyncCleanup(engine.dispose)
        async with engine.connect() as conn:
            index = await conn.scalar(text(
                "SELECT indexdef FROM pg_indexes WHERE schemaname='agent_app' "
                "AND indexname='idx_t_session_owner_updated'"))
            self.assertIn("(created_by, owner_kind, owner_id, is_deleted, updated_at, id)", index)
            indexes = dict((await conn.execute(text(
                "SELECT indexname, indexdef FROM pg_indexes WHERE schemaname='agent_app' "
                "AND tablename IN ('t_run_observation','log_run_step','log_tool_audit')"
            ))).all())
            for name, columns in (("idx_t_run_observation_session_id_id", "(session_id, id)"),
                                  ("idx_log_run_step_session_id_id", "(session_id, id)"),
                                  ("idx_log_run_step_run_id_seq", "(run_id, seq)"),
                                  ("idx_log_tool_audit_run", "(created_by, run_no, id)")):
                self.assertIn(columns, indexes[name])
            for kind, user_id in (("user", None), (None, "alice")):
                with self.assertRaises(IntegrityError):
                    async with conn.begin_nested():
                        await conn.execute(text(
                            "INSERT INTO agent_app.t_session(created_by,updated_by,session_no,owner_kind,owner_id) "
                            "VALUES ('test','test',:sid,:kind,:user_id)"
                        ), dict(sid=uuid4().hex, kind=kind, user_id=user_id))

    async def test_lost_commit_receipt_and_deletion_between_replay_pages(self):
        url = os.environ["STORE_TEST_POSTGRESQL_URL"]
        writer, reader = create_engine(url), create_engine(url)
        self.addAsyncCleanup(writer.dispose)
        self.addAsyncCleanup(reader.dispose)
        actor = f"test-{uuid4().hex}"
        app_store = Store(writer, actor)
        store, peer = development_store(app_store), development_store(Store(reader, actor))
        ids = await store.accept("initial")
        sid, rid = ids["session_id"], ids["run_id"]

        async def cleanup():
            await app_store.recover()
            if sid in await store.visible_sessions():
                await store.delete(sid)
            await app_store.purge(sid)

        self.addAsyncCleanup(cleanup)

        class LostReceipt:
            @asynccontextmanager
            async def begin(self):
                async with writer.begin() as conn:
                    yield conn
                # The database committed, but the caller never receives confirmation.
                await writer.dispose()
                raise ConnectionResetError

        batch = dict(text="甲乙", first=1, through=2)
        source = dict(boot_id=uuid4().hex, source_entry_id=f"text/{rid}/1")
        with self.assertRaises(DatabaseUnavailable):
            await development_store(Store(LostReceipt(), actor)).append(rid, "answer.delta", batch, **source)
        await peer.stop(rid)
        receipt = await store.append(rid, "answer.delta", batch, **source)
        self.assertEqual(receipt, dict(**ids, **batch, seq=2, type="answer.delta"))
        await store.finish(rid, "stopped")
        view = await Sessions(peer).session(sid)
        self.assertEqual((view["cursor"], view["runs"][0]["answer"]), (4, "甲乙"))
        page = await peer.event_page(sid, 1, 4, 1, live=True)
        self.assertEqual(page, [receipt])
        await store.delete(sid)
        with self.assertRaises(Missing):
            await peer.event_page(sid, page[-1]["seq"], 4, 1, live=True)

    async def test_snapshot_and_replay_can_read_while_writer_holds_session_lock(self):
        from app.framework.db.schema import sessions

        engine = create_engine(os.environ["STORE_TEST_POSTGRESQL_URL"])
        self.addAsyncCleanup(engine.dispose)
        app_store = Store(engine, f"test-{uuid4().hex}")
        store = development_store(app_store)
        ids = await store.accept("initial")
        sid, rid = ids["session_id"], ids["run_id"]
        try:
            await store.append(rid, "answer.delta", dict(text="甲乙", first=1, through=2))
            async with engine.connect() as writer:
                # Hold an uncommitted revision on a separate physical connection.
                await writer.execute(sessions.update().where(sessions.c.session_no == sid).values(revision=3))
                # The writer stays checked out. Limit lock waits on the sole pooled reader,
                # excluding connection setup and remote round trips from the lock budget.
                async with engine.begin() as reader:
                    await reader.exec_driver_sql("SET lock_timeout = '3s'")
                view = await Sessions(store).session(sid)
                head = await store.stream_head(sid)
                page = await store.event_page(sid, 1, 3, 128)
                self.assertEqual((view["cursor"], view["runs"][0]["answer"]), (2, "甲乙"))
                self.assertEqual((head.seq, head.active_run_id, head.through), (2, rid, 2))
                self.assertEqual([(item["seq"], item["text"]) for item in page], [(2, "甲乙")])
        finally:
            await app_store.recover()
            await store.delete(sid)
            await app_store.purge(sid)

    async def test_long_business_code_releases_session_for_retry(self):
        class LongCode(BusinessFailure):
            code = "x" * 65
            public_message = "归档失败"

        engine = create_engine(os.environ["STORE_TEST_POSTGRESQL_URL"])
        self.addAsyncCleanup(engine.dispose)
        app_store = Store(engine, f"test-{uuid4().hex}")
        store = development_store(app_store)
        service = AsyncMock()
        service.execute.side_effect = LongCode()
        from app.framework.runtime.access import Access
        runs = Runs(app_store, service, service).for_access(Access.development(app_store.app_id))
        ids = await store.accept("report")
        sid, rid = ids["session_id"], ids["run_id"]
        try:
            await runs.execute(sid, rid, asyncio.Event(), None)
            run = await runs.history.run(rid)
            self.assertEqual((run["status"], run["error_code"], run["error"]),
                             ("failed", "business_error", LongCode.public_message))
            retry = await store.retry(rid)
            await store.finish(retry["run_id"], "completed", state={})
        finally:
            await app_store.recover()
            await store.delete(sid)
            await app_store.purge(sid)

    async def test_competing_requests_and_recovery_across_pools(self):
        url = os.environ["STORE_TEST_POSTGRESQL_URL"]
        actor = f"test-{uuid4().hex}"
        engine = create_engine(url)
        self.addAsyncCleanup(engine.dispose)
        await verify(engine, sdk_schema())
        app_store = Store(engine, actor)
        store = development_store(app_store)
        first = await store.accept("initial")
        sid, rid = first["session_id"], first["run_id"]

        async def cleanup():
            await app_store.recover()
            await store.delete(sid)
            await app_store.purge(sid)

        self.addAsyncCleanup(cleanup)

        await store.finish(rid, "completed", state={"history": ["initial"]})
        result = await asyncio.gather(
            store.accept("one", sid), store.accept("two", sid), return_exceptions=True
        )
        accepted = [item for item in result if isinstance(item, dict)]
        conflicts = [item for item in result if isinstance(item, Busy)]
        self.assertEqual(len(accepted), 1)
        self.assertEqual(len(conflicts), 1)
        next_id = accepted[0]["run_id"]
        self.assertEqual(conflicts[0].active_run_id, next_id)
        await store.append(next_id, "answer.delta", {"text": "saved"})
        await engine.dispose()

        reopened = create_engine(url)
        self.addAsyncCleanup(reopened.dispose)
        restarted = Store(reopened, actor)
        await restarted.recover()
        await restarted.recover()
        restarted = development_store(restarted)
        view = await Sessions(restarted).session(sid)
        self.assertEqual(view["context_head_run_id"], rid)
        self.assertEqual([run["status"] for run in view["runs"]], ["completed", "interrupted"])
        self.assertEqual(view["runs"][1]["answer"], "saved")
        self.assertEqual([ev["type"] for ev in await restarted.events(sid, 3)], ["answer.delta", "run.ended"])
