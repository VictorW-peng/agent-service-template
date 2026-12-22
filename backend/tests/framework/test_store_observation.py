"""The database is the only authorized readback surface for private measurements."""

import tempfile
import unittest
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

import sqlalchemy as sa

from app.framework.db.schema import audits, observations, runs, steps
from app.framework.db.sqlite import sqlite_database
from app.framework.db.store import Store
from app.framework.runtime.contracts import AuditRecord, ObservationSnapshot, ObservationStep, Owner
from app.framework.runtime.errors import DatabaseUnavailable, Missing, StorageError


class ObservationStoreTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        root = self.enterContext(tempfile.TemporaryDirectory())
        self.path = Path(root) / "app.db"
        await self.open_database()
        self.ids = await self.store.accept("question")
        self.rid, self.sid = self.ids["run_id"], self.ids["session_id"]

    async def open_database(self):
        self.database = sqlite_database(sa.MetaData(), self.path)
        engine, _ = await self.enterAsyncContext(self.database)
        self.app = Store(engine, "app")
        self.store = self.app.for_owner(Owner(app_id="app", kind="user", user_id="alice"))
        self.other = self.app.for_owner(Owner(app_id="app", kind="user", user_id="bob"))

    async def rows(self, *columns):
        async with self.app.engine.connect() as reader:
            return (await reader.execute(sa.select(*columns))).all()

    async def test_only_committed_budget_failure_has_a_private_reason_even_without_summary(self):
        await self.store.finish(self.rid, "failed", internal_reason="budget_exceeded")
        self.assertEqual(await self.store.finish(self.rid, "stopped"), "failed")
        retry = (await self.store.retry(self.rid))["run_id"]
        await self.store.stop(retry)
        self.assertEqual(await self.store.finish(retry, "failed", internal_reason="budget_exceeded"), "stopped")
        archive = (await self.store.retry(self.rid))["run_id"]
        await self.store.finish(archive, "failed", error_message="budget_exceeded")
        await self.store.finish(archive, "failed", internal_reason="budget_exceeded")
        await self.app.recover()
        self.assertEqual(dict(await self.rows(runs.c.run_no, runs.c.internal_reason)),
                         {self.rid: "budget_exceeded", retry: None, archive: None})
        view, _ = await self.store.run_snapshot(self.rid)
        history, _ = await self.store.snapshot(self.sid)
        events = await self.store.events(self.sid, 0)
        self.assertNotIn("internal_reason", repr((view, history, events)))
        self.assertEqual(sum(e["type"] == "run.ended" for e in events), 3)
        self.assertEqual(await self.rows(observations), [])

    def snapshot(self):
        return ObservationSnapshot(**self.ids, app_name="service", app_version="v2", template_version="v1",
                                   agent_id="app", started_at=datetime.now(UTC), revision=1, token_limit=10)

    async def test_absolute_revisions_preserve_out_of_order_steps_and_owner_boundary(self):
        old = self.snapshot()
        first = ObservationStep(step_id="one", kind="model", seq=1, revision=1,
                                started_at=old.started_at, status="running")
        newer = replace(old, revision=3, model_calls=2, usage_state="partial", input_tokens=0, output_tokens=10)
        second = replace(first, step_id="two", seq=2, revision=3, status="success", output_tokens=10,
                         finished_at=datetime.now(UTC), resources={"model": "test"})
        for store, invalid in [(self.other, old), (self.store, replace(old, session_id="other")),
                               (self.store, replace(old, agent_id="other"))]:
            with self.assertRaises(Missing):
                await store.save_observation(invalid, first)
        await self.store.save_observation(newer, second)
        await self.store.save_observation(newer, second)
        await self.store.save_observation(old, first)
        await self.store.save_observation(old, replace(first, input_tokens=0, revision=2))
        await self.store.save_observation(old, first)
        await self.store.save_observation(old, replace(second, revision=4, output_tokens=20))
        row, = await self.rows(observations)
        self.assertEqual((row.revision, row.model_calls, row.input_tokens, row.output_tokens), (3, 2, 0, 10))
        detail = {row.step_id: row for row in await self.rows(steps)}
        self.assertEqual((detail["one"].input_tokens, detail["one"].output_tokens), (0, None))
        self.assertEqual((detail["two"].output_tokens, detail["two"].resources), (10, {"model": "test"}))
        await self.store.finish(self.rid, "failed")
        await self.store.save_observation(replace(newer, revision=4, finished_at=datetime.now(UTC)))
        row, = await self.rows(observations)
        self.assertIsNotNone(row.finished_at)

    async def test_restart_only_closes_unfinished_measurements_and_never_replays_terminal(self):
        initial = replace(self.snapshot(), input_tokens=10, model_calls=1, usage_state="partial")
        waiting = ObservationStep(step_id="m", kind="model", seq=1, revision=1, status="running",
                                  started_at=initial.started_at, input_tokens=10)
        await self.store.save_observation(initial, waiting)
        await self.store.finish(self.rid, "failed", internal_reason="budget_exceeded")
        active = await self.store.accept("active")
        await self.store.save_observation(replace(initial, **active), waiting)
        events = await self.store.events(self.sid, 0)
        await self.app.engine.dispose()
        await self.open_database()
        await Store(self.app.engine, "other").recover()
        self.assertTrue(all(row.finished_at is None for row in await self.rows(observations)))
        await self.app.recover()
        await self.app.recover()
        self.assertEqual(events, await self.store.events(self.sid, 0))
        self.assertEqual((await self.store.execution(active["run_id"]))["status"], "interrupted")
        self.assertEqual(dict(await self.rows(runs.c.run_no, runs.c.internal_reason)),
                         {self.rid: "budget_exceeded", active["run_id"]: None})
        summaries = await self.rows(observations)
        self.assertEqual(len(summaries), 2)
        for row in summaries:
            self.assertIsNotNone(row.finished_at)
            self.assertFalse(row.details_complete)
            self.assertEqual((row.duration_ms, row.input_tokens, row.output_tokens), (None, 10, None))
        recovered = await self.rows(steps)
        self.assertEqual(len(recovered), 2)
        for row in recovered:
            self.assertEqual((row.status, row.input_tokens, row.duration_ms), ("interrupted", 10, None))
            self.assertIsNotNone(row.finished_at)

    def audit(self):
        return AuditRecord(**self.ids, app_name="service", app_version="v2", agent_id="app",
                           invocation_id="tool-1", initiator="model", source="local", tool_name="work",
                           authorization="allowed", basis="public", dispatch="uncertain", outcome="pending",
                           object_id="ticket")

    async def test_preparation_never_reuses_a_permit_and_rejection_needs_no_prepare(self):
        audit = self.audit()
        denied = replace(audit, invocation_id="tool-2", authorization="denied", dispatch="not_sent",
                         outcome="not_executed", reason="denied")
        with self.assertRaises(Missing):
            await self.other.prepare_audit(audit)
        await self.store.prepare_audit(audit)
        with self.assertRaises(StorageError):
            await self.store.prepare_audit(audit)
        await self.store.finish_audit(denied)
        await self.store.finish_audit(denied)
        await self.store.finish(self.rid, "failed")
        await self.app.recover()
        records = {row.invocation_id: row for row in await self.rows(audits)}
        self.assertEqual(set(records), {"tool-1", "tool-2"})
        first = records["tool-1"]
        self.assertEqual((first.owner_kind, first.owner_id, first.run_no), ("user", "alice", self.rid))
        self.assertEqual((first.outcome, first.dispatch), ("pending", "uncertain"))
        self.assertEqual(records["tool-2"].outcome, "not_executed")

    async def test_purge_blocks_late_writes_but_matching_audit_can_settle_once(self):
        audit, snapshot = self.audit(), self.snapshot()
        await self.store.prepare_audit(audit)
        await self.store.save_observation(snapshot)
        await self.store.finish(self.rid, "failed")
        await self.store.delete(self.sid)
        with self.assertRaises(Missing):
            await self.store.save_observation(snapshot)
        await self.app.purge(self.sid)
        final = replace(audit, dispatch="dispatched", outcome="success", object_id="override",
                        business_no="done", duration_ms=7, request_id="request")
        denied = replace(audit, invocation_id="tool-2", dispatch="not_sent", outcome="not_executed")
        for operation, record in [(self.store.save_observation, snapshot), (self.store.prepare_audit, audit),
                                  (self.store.finish_audit, denied), (self.other.finish_audit, final),
                                  (self.store.finish_audit, replace(final, run_id="other")),
                                  (self.store.finish_audit, replace(final, invocation_id="other"))]:
            with self.assertRaises(Missing):
                await operation(record)
        await self.store.finish_audit(final)
        await self.store.finish_audit(final)
        await self.store.finish_audit(replace(final, outcome="failed", business_no="changed"))
        await self.app.engine.dispose()
        await self.open_database()
        await self.app.recover()
        record, = await self.rows(audits)
        self.assertEqual((record.outcome, record.object_id, record.business_no, record.request_id),
                         ("success", "ticket", "done", "request"))
        self.assertEqual((record.created_by, record.owner_id, record.run_no),
                         ("app", "alice", self.rid))
        self.assertEqual(await self.rows(observations), [])
        self.assertEqual(await self.rows(runs), [])

    async def test_optional_write_cancellation_releases_locked_connection(self):
        import asyncio
        from time import monotonic

        async with self.app.engine.connect() as blocker:
            await blocker.exec_driver_sql("BEGIN IMMEDIATE")
            start = monotonic()
            with self.assertRaises((DatabaseUnavailable, TimeoutError)):
                async with asyncio.timeout(0.2):
                    await self.store.save_observation(self.snapshot())
            self.assertLess(monotonic() - start, 1.5)
            self.assertEqual(self.app.engine.pool.checkedout(), 1)
            async with self.app.engine.connect() as reused:
                self.assertEqual((await reused.exec_driver_sql("PRAGMA busy_timeout")).scalar(), 5000)
        await self.store.finish(self.rid, "completed", state={})
        self.assertEqual(await self.rows(observations), [])

    async def test_observation_deadline_includes_inflight_query_cancellation(self):
        await self.check_query_cancellation(final=False)

    async def test_observation_deadline_includes_final_query_cancellation(self):
        await self.check_query_cancellation(final=True)

    async def check_query_cancellation(self, *, final):
        import asyncio
        from threading import Event
        from unittest.mock import patch

        from app.framework.db import observation
        from app.framework.runtime.observation import RunObservation

        await self.store.finish(self.rid, "completed", state={})
        loop = asyncio.get_running_loop()
        entered, release = asyncio.Event(), Event()
        save = observation.save
        writers = []

        def blocked_query():
            # A SQLite function runs on aiosqlite's worker beyond the busy timeout.
            loop.call_soon_threadsafe(entered.set)
            release.wait(3)
            return 1

        async def delayed(conn, keys, snapshot, step):
            if bool(snapshot.finished_at) == final:
                writers.append(asyncio.current_task())
                driver = (await conn.get_raw_connection()).driver_connection
                await driver.create_function("blocked_query", 0, blocked_query)
                await conn.exec_driver_sql("SELECT blocked_query()")
            return await save(conn, keys, snapshot, step)

        with patch.object(observation, "save", delayed):
            obs = RunObservation(self.store, **self.ids, app_name="service", app_version="v2",
                                 template_version="v1", agent_id="app", write_timeout=0.2)
            ending = asyncio.create_task(obs.end("completed"))
            try:
                await asyncio.wait_for(entered.wait(), 2)
                done, _ = await asyncio.wait({ending}, timeout=0.45)
                self.assertIn(ending, done)
                self.assertFalse(obs.snapshot.details_complete)
                writer, = writers
                self.assertFalse(writer.done())
                self.assertEqual(writer.cancelling(), 1)
            finally:
                release.set()
                await asyncio.wait_for(ending, 2)
                if writers:
                    _, pending = await asyncio.wait(writers, timeout=2)
                    self.assertFalse(pending)
        self.assertFalse(obs.pending)
        self.assertEqual(self.app.engine.pool.checkedout(), 0)
        await obs.end("completed")
        events = await self.store.events(self.sid, 0)
        self.assertEqual(sum(e["type"] == "run.ended" for e in events), 1)
        self.assertFalse(any(row.finished_at for row in await self.rows(observations)))

    async def test_reader_blocking_optional_commit_does_not_poison_next_transaction(self):
        async with self.app.engine.connect() as blocker:
            await blocker.exec_driver_sql("BEGIN")
            await blocker.execute(sa.select(runs.c.id))
            with self.assertRaises(DatabaseUnavailable):
                await self.store.save_observation(self.snapshot())
            async with self.app.engine.connect() as reused:
                self.assertFalse((await reused.execute(sa.select(observations))).all())
        await self.store.finish(self.rid, "completed", state={})
        self.assertEqual(await self.rows(observations), [])
