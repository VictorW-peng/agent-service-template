import asyncio
import multiprocessing
import os
import sqlite3
import tempfile
import unittest
from contextlib import asynccontextmanager, closing
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import patch

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import create_async_engine

from support.store_fixture import development_store
from app.framework.db.schema import events, fragments, observations, runs, sessions, steps
from app.framework.db.store import Store


def crash_during_second_batch(path, owner, sid, session_key, initial_count):
    async def purge():
        engine = create_async_engine("sqlite+aiosqlite:///" + path.as_posix(),
                                     execution_options={"schema_translate_map": {"agent_app": None}})
        with closing(sqlite3.connect(path)) as observer:
            @sa.event.listens_for(engine.sync_engine, "after_cursor_execute")
            def interrupt(conn, cursor, statement, parameters, context, executemany):
                if context.isdelete:
                    committed = observer.execute("SELECT COUNT(*) FROM log_run_step WHERE session_id=?",
                                                 (session_key,)).fetchone()[0]
                    if 0 < committed < initial_count:
                        os._exit(42)

            await Store(engine, owner).purge(sid)
        await engine.dispose()

    asyncio.run(purge())


async def seed(store):
    target = await store.accept("long history")
    await store.finish(target["run_id"], "failed")
    kept = await store.accept("leave intact")
    await store.finish(kept["run_id"], "failed")
    sid = target["session_id"]
    audit = {"created_by": store.app_id, "updated_by": store.app_id}
    async with store.engine.begin() as conn:
        key = await conn.scalar(sa.select(sessions.c.id).where(sessions.c.session_no == sid))
        await conn.execute(runs.insert(), [
            dict(audit, session_id=key, run_no=f"old-{i}", input="old", input_msg_id=f"input-{i}",
                 status=5, reply_ids=[]) for i in range(2500)
        ])
        history = list(await conn.scalars(sa.select(runs.c.id).where(runs.c.session_id == key).order_by(runs.c.id)))
        start = datetime.now(UTC)
        measured = dict(audit, session_id=key, started_at=start, revision=1)
        await conn.execute(observations.insert(), [
            dict(measured, run_id=rid, app_name="test", agent_id=store.app_id, model_calls=1,
                 usage_state="unknown", details_complete=True) for rid in history
        ])
        await conn.execute(steps.insert(), [
            dict(measured, run_id=rid, step_id="model", kind="model", seq=1, status="running") for rid in history
        ])
        await conn.execute(fragments.insert(), [
            dict(audit, session_id=key, run_id=history[0], ref="ref", part_no=i, start_at=i,
                 length=1, kind="json", payload="1") for i in range(1500)
        ])
        await conn.execute(events.insert(), [
            dict(audit, session_id=key, run_id=rid, seq=seq, event_type="run.ended", payload={"status": "failed"})
            for seq, rid in enumerate(history[1:], start=3)
        ])
        await conn.execute(sessions.update().where(sessions.c.id == key).values(revision=2502))
    return target, kept, key


class PurgeTests(unittest.TestCase):
    def test_restart_finishes_bounded_batches_and_preserves_other_session(self):
        from fastapi.testclient import TestClient
        from app.main import create_app
        from support.http_fixture import sqlite_database

        with tempfile.TemporaryDirectory() as directory, patch.dict(
            os.environ, {"AGENT_AUTH_MODE": "development", "AGENT_WORKSPACE_DIR": directory, "NACOS_MCP_POLICY_DATA_ID": ""}
        ):
            path = Path(directory, "sessions.db")
            database = sqlite_database(path)
            with TestClient(create_app(database=database)) as client:
                store = development_store(client.app.state.runs.store)
                target, kept, key = client.portal.call(seed, store)
                sid = target["session_id"]
                kept_url = "/api/sessions/" + kept["session_id"]
                before = client.get(kept_url).json()
                client.portal.call(store.delete, sid)
                self.assertEqual(client.get("/api/sessions/" + sid).status_code, 404)
                self.assertEqual(client.get("/api/runs/" + target["run_id"]).status_code, 404)
                self.assertEqual(client.get("/api/sessions/" + sid + "/events").status_code, 404)
                self.assertEqual([row["session_id"] for row in client.get("/api/sessions").json()], [kept["session_id"]])

            child = multiprocessing.get_context("spawn").Process(
                target=crash_during_second_batch, args=(path, store.app_id, sid, key, 2501)
            )
            child.start()
            try:
                child.join(30)
                self.assertEqual(child.exitcode, 42)
            finally:
                if child.is_alive():
                    child.kill()
                    child.join()
                child.close()

            counts = """SELECT (SELECT COUNT(*) FROM log_run_step WHERE session_id=?),
                               (SELECT COUNT(*) FROM t_run_observation WHERE session_id=?),
                               (SELECT COUNT(*) FROM log_session_event WHERE session_id=?),
                               (SELECT COUNT(*) FROM t_run WHERE session_id=?),
                               (SELECT COUNT(*) FROM t_session WHERE id=? AND is_deleted=1),
                               (SELECT COUNT(*) FROM t_context_fragment WHERE session_id=?)"""
            keys = (key,) * 6
            with closing(sqlite3.connect(path)) as observer:
                remaining = observer.execute(counts, keys).fetchone()
            self.assertTrue(0 < 2501 - remaining[0] <= 1000)
            self.assertEqual(remaining[1:], (2501, 2502, 2501, 1, 1500))
            commits = [remaining]

            @asynccontextmanager
            async def observed_database():
                async with database() as (engine, url):
                    @sa.event.listens_for(engine.sync_engine, "commit")
                    def record_commit(conn):
                        current = tuple(conn.exec_driver_sql(counts, keys).one())
                        if current != commits[-1]:
                            commits.append(current)

                    yield engine, url

            with TestClient(create_app(database=observed_database)) as restarted:
                self.assertEqual(restarted.get(kept_url).json(), before)
                store = restarted.app.state.runs.store
                self.assertEqual(restarted.portal.call(store.pending_deletions), [])
                restarted.portal.call(store.purge, sid)
                restarted.portal.call(restarted.app.state.runs.restore)
                self.assertEqual(restarted.get(kept_url).json(), before)
            self.assertEqual(commits[-2:], [(0, 0, 0, 0, 1, 0), (0, 0, 0, 0, 0, 0)])
            for previous, current in zip(commits, commits[1:]):
                removed = sum(previous) - sum(current)
                self.assertTrue(0 < removed <= 1000, (previous, current))
