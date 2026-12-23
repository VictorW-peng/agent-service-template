"""Store-level confirmation recovery. Set STORE_TEST_POSTGRESQL_URL only for a migrated test DB."""
import asyncio
import os
import tempfile
import unittest
from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import sqlalchemy as sa

from app.framework.db.connection import create_engine
from app.framework.db.schema import audits, confirmation_audits, confirmations, events, runs, sessions, writes
from app.framework.db.sqlite import sqlite_database
from app.framework.db.store import Store
from app.framework.runtime.contracts import AuditRecord, Owner
from app.framework.runtime.errors import Missing, StorageError


@asynccontextmanager
async def database(path):
    if url := os.getenv("STORE_TEST_POSTGRESQL_URL"):
        engine = create_engine(url)
        try:
            yield engine
        finally:
            await engine.dispose()
    else:
        async with sqlite_database(sa.MetaData(), path) as (engine, _):
            yield engine


async def cleanup(app):
    async with app.engine.begin() as conn:
        for table in (confirmation_audits, audits, confirmations, writes, events, runs, sessions):
            await conn.execute(table.delete().where(table.c.created_by == app.app_id))


def owner(app, user="alice"):
    return app.for_owner(Owner(app_id=app.app_id, kind="user", user_id=user))


async def prepare(app):
    store = owner(app)
    ids = await store.accept("report")
    await store.append(ids["run_id"], "run.started", {})
    audit = AuditRecord(**ids, app_name="test", app_version=None, agent_id=app.app_id,
                        invocation_id=uuid4().hex, initiator="business", source="local",
                        authorization="allowed", basis="ok", dispatch="uncertain", outcome="pending")
    await store.prepare_audit(audit)
    write = await store.reserve_write(audit.run_id, audit.invocation_id, key_digest="alarm",
                                      source_ref="local", rule_ref="report")
    return audit, write["operation_id"]


async def request(store, audit, operation):
    cid = uuid4().hex
    await store.open_confirmation(
        audit.run_id, cid, invocation_id=audit.invocation_id, binding_digest="digest",
        operation_id=operation, expires_at=datetime.now(UTC) + timedelta(minutes=10),
        preview=dict(action="report", target="alarm", parameters={}, impact="ticket"),
    )
    return cid


async def arm(store, audit, operation, cid):
    await store.arm_dispatch(audit.run_id, audit.invocation_id, operation_id=operation,
                             confirmation_id=cid, binding_digest="digest", bound_digest="content")


async def restricted(app, table, audit):
    async with app.engine.connect() as conn:
        return (await conn.execute(sa.select(table).where(
            table.c.created_by == app.app_id, table.c.invocation_id == audit.invocation_id))).one()


class OperationRecoveryTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        path = Path(self.enterContext(tempfile.TemporaryDirectory())) / "app.db"
        engine = await self.enterAsyncContext(database(path))
        self.app = Store(engine, "recover-" + uuid4().hex)
        self.addAsyncCleanup(cleanup, self.app)
        self.store = owner(self.app)
        self.audit, self.op = await prepare(self.app)
        self.rid = self.audit.run_id

    async def test_restart_closes_unsent_audit_without_guessing_legacy_dispatch(self):
        legacy = replace(self.audit, invocation_id="legacy")
        await self.store.prepare_audit(legacy)
        await self.store.finish(self.rid, "failed")
        await Store(self.app.engine, "another-" + uuid4().hex).recover()
        self.assertEqual((await restricted(self.app, audits, self.audit)).outcome, "pending")
        await self.app.recover()
        row = await restricted(self.app, audits, self.audit)
        self.assertEqual((row.dispatch, row.outcome), ("not_sent", "not_executed"))
        row = await restricted(self.app, audits, legacy)
        self.assertEqual((row.dispatch, row.outcome), ("uncertain", "pending"))

    async def test_armed_write_on_terminal_run_requires_verification_after_restart(self):
        cid = await request(self.store, self.audit, self.op)
        await self.store.resolve_confirmation(self.rid, cid, "approve")
        await arm(self.store, self.audit, self.op, cid)
        await self.store.finish(self.rid, "failed")
        events_before = await self.store.events(self.audit.session_id, 0)
        await self.app.recover()
        run, _ = await self.store.run_snapshot(self.rid)
        self.assertEqual(run["confirmations"][0]["execution"], "unknown")
        row = await restricted(self.app, audits, self.audit)
        self.assertEqual((row.dispatch, row.outcome), ("uncertain", "unknown"))
        self.assertIsNone(row.upstream_state)
        self.assertEqual(events_before, await self.store.events(self.audit.session_id, 0))
        retry = (await self.store.retry(self.rid))["run_id"]
        await self.store.append(retry, "run.started", {})
        await self.store.prepare_audit(replace(self.audit, run_id=retry, invocation_id="retry"))
        found = await self.store.reserve_write(retry, "retry", key_digest="alarm", source_ref="local", rule_ref="report")
        self.assertEqual((found["operation_id"], found["state"]), (self.op, "unknown"))
        with self.assertRaises(StorageError):
            await self.store.arm_dispatch(retry, "retry", operation_id=self.op, bound_digest="content")
