"""Optional acceptance on an explicitly selected, migrated PostgreSQL test DB."""

import asyncio
import os
import unittest
from uuid import uuid4

from app.db.connection import create_engine
from app.db.migrations import verify
from app.store import Busy, Store


@unittest.skipUnless(
    os.environ.get("STORE_TEST_POSTGRESQL_URL"), "requires migrated PostgreSQL test database"
)
class PostgreSQLTests(unittest.IsolatedAsyncioTestCase):
    async def test_competing_requests_and_recovery_across_pools(self):
        url = os.environ["STORE_TEST_POSTGRESQL_URL"]
        actor = f"test-{uuid4().hex}"
        engine = create_engine(url)
        self.addAsyncCleanup(engine.dispose)
        await verify(engine)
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
        view = await restarted.session(sid)
        self.assertEqual(view["context_head_run_id"], rid)
        self.assertEqual([run["status"] for run in view["runs"]], ["completed", "interrupted"])
        self.assertEqual(view["runs"][1]["answer"], "saved")
        self.assertEqual([ev["type"] for ev in await restarted.events(sid, 3)], ["answer.delta", "run.ended"])
