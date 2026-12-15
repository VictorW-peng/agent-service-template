"""Optional acceptance on an explicitly selected, migrated PostgreSQL test DB."""

import asyncio
import os
import unittest
from unittest.mock import AsyncMock
from uuid import uuid4

from app.framework.agentscope.schema import sdk_schema
from app.framework.db.connection import create_engine
from app.framework.db.migrations import verify
from app.extensions import BusinessFailure
from app.framework.runtime.runs import Runs
from app.framework.runtime.sessions import Sessions
from app.framework.runtime.errors import Busy
from app.framework.db.store import Store


@unittest.skipUnless(
    os.environ.get("STORE_TEST_POSTGRESQL_URL"), "requires migrated PostgreSQL test database"
)
class PostgreSQLTests(unittest.IsolatedAsyncioTestCase):
    async def test_long_business_code_releases_session_for_retry(self):
        class LongCode(BusinessFailure):
            code = "x" * 65
            public_message = "归档失败"

        engine = create_engine(os.environ["STORE_TEST_POSTGRESQL_URL"])
        self.addAsyncCleanup(engine.dispose)
        store = Store(engine, f"test-{uuid4().hex}")
        service = AsyncMock()
        service.execute.side_effect = LongCode()
        runs = Runs(store, service, service)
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
            await store.recover()
            await store.delete(sid)
            await store.purge(sid)

    async def test_competing_requests_and_recovery_across_pools(self):
        url = os.environ["STORE_TEST_POSTGRESQL_URL"]
        actor = f"test-{uuid4().hex}"
        engine = create_engine(url)
        self.addAsyncCleanup(engine.dispose)
        await verify(engine, sdk_schema())
        store = Store(engine, actor)
        first = await store.accept("initial")
        sid, rid = first["session_id"], first["run_id"]

        async def cleanup():
            await store.recover()
            await store.delete(sid)
            await store.purge(sid)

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
        view = await Sessions(restarted).session(sid)
        self.assertEqual(view["context_head_run_id"], rid)
        self.assertEqual([run["status"] for run in view["runs"]], ["completed", "interrupted"])
        self.assertEqual(view["runs"][1]["answer"], "saved")
        self.assertEqual([ev["type"] for ev in await restarted.events(sid, 3)], ["answer.delta", "run.ended"])
