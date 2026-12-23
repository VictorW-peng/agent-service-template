"""From backend run uv run --locked python tests/check_operation_restart.py.

Use STORE_TEST_POSTGRESQL_URL only for an authorized migrated test database.
Each window uses a separate process for the hard stop and for each recovery.
"""
import argparse
import asyncio
from dataclasses import asdict, replace
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from uuid import uuid4

import sqlalchemy as sa

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from framework.test_operation_recovery import (
    arm, cleanup, database, owner, prepare, request, restricted,
)
from app.framework.db.schema import audits, confirmation_audits
from app.framework.db.store import Store
from app.framework.runtime.contracts import AuditRecord
from app.framework.runtime.errors import StorageError

HARD_STOP = 71
WINDOWS = ("prepared", "waiting", "approved", "arming", "armed", "received", "settling", "settled")


async def interrupt(app, window, directory):
    store = owner(app)
    audit, operation = await prepare(app)
    cid = None

    def crash():
        (directory / "ids.json").write_text(json.dumps([asdict(audit), operation, cid]), encoding="utf-8")
        os._exit(HARD_STOP)  # Do not drain tasks, dispose the engine or roll back explicitly.

    if window == "prepared":
        crash()
    cid = await request(store, audit, operation)
    if window == "waiting":
        crash()
    await store.resolve_confirmation(audit.run_id, cid, "approve")
    if window == "approved":
        crash()
    if window == "arming":
        sa.event.listen(app.engine.sync_engine, "commit", lambda conn: crash(), once=True)
    await arm(store, audit, operation, cid)
    if window == "armed":
        crash()
    # The simulated source commits independently of the application's transaction.
    with (directory / "tickets").open("a", encoding="utf-8") as tickets:
        tickets.write(operation + "\n")
    if window == "received":
        crash()
    if window == "settling":
        sa.event.listen(app.engine.sync_engine, "commit", lambda conn: crash(), once=True)
    await store.finish_audit(replace(audit, dispatch="dispatched", outcome="success", upstream_state="completed"))
    assert window == "settled"
    crash()


async def retry(store, audit, operation, expected, tickets):
    rid = (await store.retry(audit.run_id))["run_id"]
    await store.append(rid, "run.started", {})
    attempt = replace(audit, run_id=rid, invocation_id=uuid4().hex, original_run_no=audit.run_id,
                      confirmation_mode="confirm" if expected == "unsent" else "direct")
    await store.prepare_audit(attempt)
    found = await store.reserve_write(rid, attempt.invocation_id, key_digest="alarm",
                                      source_ref="local", rule_ref="report")
    assert (found["operation_id"], found["state"]) == (operation, expected)
    if expected == "unsent":
        fresh = await request(store, attempt, operation)
        current, _ = await store.run_snapshot(rid)
        assert current["pending_confirmation"]["confirmation_id"] == fresh
    else:
        # Even a new direct-write policy cannot repeat a completed or uncertain dispatch.
        try:
            await store.arm_dispatch(rid, attempt.invocation_id, operation_id=operation, bound_digest="content")
        except StorageError:
            pass
        else:
            raise AssertionError("Retry acquired a second dispatch permit")
    if expected == "unknown":
        receipt = replace(attempt, invocation_id=uuid4().hex, operation_id=operation,
                          effect="read", confirmation_mode="direct", related_invocation_id=audit.invocation_id)
        await store.prepare_audit(receipt)
        state = "completed" if operation in tickets else "unknown"
        await store.finish_audit(replace(receipt, dispatch="dispatched", outcome="success", upstream_state=state))
        original, _ = await store.run_snapshot(audit.run_id)
        assert original["confirmations"][0]["execution"] == state
    await store.finish_audit(replace(attempt, dispatch="not_sent", outcome="not_executed"))
    await store.finish(rid, "stopped")


async def restart(app, window, directory, phase):
    data, operation, cid = json.loads((directory / "ids.json").read_text(encoding="utf-8"))
    audit = AuditRecord(**data)
    store = owner(app)
    await app.recover()
    history, _ = await store.snapshot(audit.session_id)
    run, = history["runs"]
    assert run["status"] == "interrupted" and run["pending_confirmation"] is None
    events = await store.events(audit.session_id, 0)
    expected_events = ["run.accepted", "run.started"]
    if cid:
        expected_events += ["confirmation.requested", "confirmation.resolved"]
    assert [e["type"] for e in events] == expected_events + ["run.ended"]
    assert [e["seq"] for e in events] == list(range(1, history["cursor"] + 1))
    row = await restricted(app, audits, audit)
    expected = "unsent"
    if window == "settled":
        expected = "completed"
        assert (row.dispatch, row.outcome, row.upstream_state) == ("dispatched", "success", "completed")
    elif window in ("armed", "received", "settling"):
        expected = "unknown"
        assert (row.dispatch, row.outcome) == ("uncertain", "unknown")
    else:
        assert (row.dispatch, row.outcome) == ("not_sent", "not_executed")
    decision = None
    if cid:
        decision = await restricted(app, confirmation_audits, audit)
        view, = run["confirmations"]
        assert view["confirmation_id"] == cid == decision.confirmation_id
        assert view["resolution"] == decision.resolution == ("invalidated" if window == "waiting" else "approved")
        assert decision.decider_id == (None if window == "waiting" else "alice")
        assert (decision.consumed_at is None) == (expected == "unsent")
        assert view["execution"] == ("not_sent" if expected == "unsent" else expected)
    else:
        assert not run["confirmations"]
    tickets = (directory / "tickets").read_text(encoding="utf-8").splitlines()
    assert tickets == ([operation] if window in ("received", "settling", "settled") else [])
    snapshot = json.dumps([history, events, tuple(row), tuple(decision) if decision else None], default=str)
    prior = directory / "first.json"
    if phase == "first":
        prior.write_text(snapshot, encoding="utf-8")
    else:
        assert prior.read_text(encoding="utf-8") == snapshot
        await retry(store, audit, operation, expected, tickets)
        assert (directory / "tickets").read_text(encoding="utf-8").splitlines() == tickets
        print(f"PASS {window} cursor={history['cursor']} writes={len(tickets)} state={expected}", flush=True)


async def worker(directory, app_id, window, phase):
    async with database(directory / "app.db") as engine:
        app = Store(engine, app_id)
        if phase == "create":
            await interrupt(app, window, directory)
        else:
            await restart(app, window, directory, phase)


async def cleanup_test_data(directory, app_id):
    async with database(directory / "app.db") as engine:
        await cleanup(Store(engine, app_id))


def exercise(window):
    with tempfile.TemporaryDirectory() as path:
        directory = Path(path)
        (directory / "tickets").touch()
        app_id = "restart-ops-" + uuid4().hex
        command = [sys.executable, __file__, "--window", window, "--worker", path, app_id]
        try:
            child = subprocess.run([*command, "create"], timeout=120)
            assert child.returncode == HARD_STOP
            for phase in ("first", "second"):
                subprocess.run([*command, phase], timeout=120, check=True)
        finally:
            if os.getenv("STORE_TEST_POSTGRESQL_URL"):
                asyncio.run(cleanup_test_data(directory, app_id))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--window", choices=WINDOWS)
    parser.add_argument("--worker", nargs=3, help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.worker:
        path, app_id, phase = args.worker
        asyncio.run(worker(Path(path), app_id, args.window, phase))
    else:
        for name in (args.window,) if args.window else WINDOWS:
            exercise(name)
