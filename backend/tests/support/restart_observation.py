"""Hard stops with one authenticated run and private database evidence per workspace."""
import asyncio
from contextlib import ExitStack
from dataclasses import replace
import json
import os
import threading
from unittest.mock import patch

from fastapi.testclient import TestClient
from sqlalchemy import select

from app.bootstrap import application
from app.extensions import ReadOnly, RunHooks, tool_policy
from app.framework.db.schema import audits, events, fragments, observations, runs, sessions, steps
from app.framework.db.store import NAMES, _OwnerStore as Store
from app.main import create_app
from framework.test_timeouts import stream
from support.runs import find_response, model_client, model_stream


EXPECTED_CALLS = {
    "before-frame": ["model"],
    "audit-prepared": ["model", "model"],
    "tool-dispatched": ["model", "model", "tool"],
    "budget-committed": ["model", "model"],
    "archive-failed": ["model", "archive", "tool"],
    "stop-committed": ["model", "model"],
}
PENDING = ("audit-prepared", "tool-dispatched")
COMMITTED = {"budget-committed": "failed", "stop-committed": "stopped", "archive-failed": "failed"}
LIMIT_MESSAGE = "本次任务已达到执行限制，请缩小问题范围后重试。"


def read_measurements(client, rid):
    app_id = client.app.state.app_id

    async def read():
        async with client.app.state.business_transaction() as conn:
            run = (await conn.execute(select(
                runs.c.id, runs.c.session_id, runs.c.status, runs.c.finished_at, runs.c.internal_reason,
            ).where(
                runs.c.created_by == app_id, runs.c.run_no == rid))).one()

            def by_run(table):
                return select(table).where(table.c.created_by == app_id, table.c.run_id == run.id)

            # Read steps first so a concurrent commit cannot pair the last step with older totals.
            models = (await conn.execute(by_run(steps).where(steps.c.kind == "model")
                                         .order_by(steps.c.seq))).all()
            summary = (await conn.execute(by_run(observations))).one_or_none()
            return run, summary, models

    return client.portal.call(read)


def check_completed_observation(client, rid, directory, phase, wait_until):
    """The run was committed, but its observer did not get to finalize the summary."""
    from app.bootstrap import PROJECT, TEMPLATE_VERSION

    def persisted():
        run, summary, models = read_measurements(client, rid)
        if summary is not None and models:
            return run, summary, models

    run, summary, models = wait_until(persisted, timeout=10)
    assert NAMES[run.status] == "completed" and run.internal_reason is None
    assert run.finished_at is not None and summary.duration_ms is None
    model, = models
    resources = model.resources
    assert model.step_id and resources["model"] == "restart-check"
    assert resources["model_version"] is None
    assert resources["prompt_sources"]["common"] == TEMPLATE_VERSION
    assert resources["prompt_sources"]["agent"] == PROJECT["version"]
    identity = [model.step_id, resources["model"], resources["model_version"], resources["prompt_sources"]]
    checkpoint = directory / "committed-resources.json"
    if phase == "create":
        assert summary.finished_at is None
        checkpoint.write_text(json.dumps(identity), encoding="utf-8")
    else:
        assert summary.finished_at == run.finished_at and not summary.details_complete
        assert model.finished_at is not None
        assert json.loads(checkpoint.read_text(encoding="utf-8")) == identity


def lose_summary(client, run):
    # Simulate a missing optional summary, retaining the observed usage and committed cause.
    async def remove():
        async with client.app.state.business_transaction() as conn:
            result = await conn.execute(observations.delete().where(
                observations.c.created_by == client.app.state.app_id,
                observations.c.session_id == run.session_id, observations.c.run_id == run.id))
            assert result.rowcount == 1

    client.portal.call(remove)


def assert_deleted(client, sid, rid, session_key):
    assert client.get("/api/sessions/" + sid).status_code == 404
    assert client.get("/api/runs/" + rid).status_code == 404

    async def check():
        async with client.app.state.business_transaction() as conn:
            for table in (sessions, runs, events, fragments, steps, observations):
                key = table.c.id if table is sessions else table.c.session_id
                assert await conn.scalar(select(table.c.id).where(
                    table.c.created_by == client.app.state.app_id, key == session_key)) is None, table.name

    client.portal.call(check)


def assert_audit(window, client, rid, directory, *, creating):
    app_id = client.app.state.app_id

    async def read():
        async with client.app.state.business_transaction() as conn:
            result = await conn.execute(select(audits).where(
                audits.c.created_by == app_id, audits.c.run_no == rid))
            return result.one()

    audit = client.portal.call(read)
    assert (audit.agent_id, audit.owner_kind, audit.owner_id) == (app_id, "user", "alice")
    initiator = "business" if window == "archive-failed" else "model"
    assert (audit.initiator, audit.source, audit.tool_name) == (initiator, "local", "record")
    if window in PENDING or window == "archive-failed":
        assert (audit.authorization, audit.basis) == ("allowed", "restricted")
        expected = ("uncertain", "pending") if window in PENDING else ("dispatched", "failed")
        assert (audit.dispatch, audit.outcome) == expected, audit
    else:
        assert audit.authorization == "not_checked"
        assert (audit.dispatch, audit.outcome, audit.reason) == ("not_sent", "not_executed", "budget_exceeded")
    saved = directory / "invocation"
    assert audit.invocation_id
    if creating:
        saved.write_text(audit.invocation_id, encoding="utf-8")
    else:
        assert saved.read_text(encoding="utf-8") == audit.invocation_id
    return audit.invocation_id


def assert_measurements(window, run, summary, models, *, recovered):
    assert run.internal_reason == ("budget_exceeded" if window == "budget-committed" else None)
    assert (run.finished_at is not None) == (recovered or window in COMMITTED)
    status = COMMITTED.get(window, "interrupted" if recovered else "running")
    assert NAMES[run.status] == status
    if window == "before-frame":
        model, = models
        assert model.status == ("interrupted" if recovered else "running")
        assert (model.finished_at is not None) == recovered
        assert model.first_response_ms is model.duration_ms is model.input_tokens is model.output_tokens is None
        totals = (1, None, None, "unknown")
    elif window == "archive-failed":
        model, = models
        assert (model.status, model.input_tokens, model.output_tokens) == ("success", 8, 2)
        if recovered:
            assert summary is None
            return
        totals = (1, 8, 2, "complete")
    else:
        known = 7 if window in PENDING else 10
        first, last = models
        assert first.status == last.status == "success"
        assert first.input_tokens is first.output_tokens is last.output_tokens is None
        assert last.input_tokens == known
        totals = (2, known, None, "partial")
    actual = summary.model_calls, summary.input_tokens, summary.output_tokens, summary.usage_state
    assert actual == totals, actual
    assert summary.token_limit == 10
    assert (summary.finished_at is not None) == recovered
    assert summary.duration_ms is None
    if recovered:
        assert not summary.details_complete


def wait_for_measurements(client, window, rid, wait_until):
    # Observation writes run in the background. Never signal the parent on a timer alone.
    count = EXPECTED_CALLS[window].count("model")

    def persisted():
        run, summary, models = read_measurements(client, rid)
        if len(models) == count and (window == "before-frame" or models[-1].finished_at is not None):
            return run, summary, models

    run, summary, models = wait_until(persisted, timeout=10)
    assert_measurements(window, run, summary, models, recovered=False)
    if window == "archive-failed":
        lose_summary(client, run)
    return run.session_id


def assert_public(client, window, sid, rid, invocation_id, replay_all):
    detail = client.get("/api/runs/" + rid).json()
    snapshot = client.get("/api/sessions/" + sid).json()
    assert snapshot["runs"] == [detail] and snapshot["active_run_id"] is None
    assert snapshot["context_head_run_id"] is None
    assert detail["status"] == COMMITTED.get(window, "interrupted")
    assert (detail["error"] == LIMIT_MESSAGE) == (window == "budget-committed")
    stream = replay_all(client, sid)
    ended, = [event for event in stream if event["type"] == "run.ended"]
    assert ended["run_id"] == rid and ended["status"] == detail["status"]
    assert ended.get("error") == detail["error"]
    public = json.dumps([snapshot, stream])
    for field in ("token_limit", "input_tokens", "output_tokens", "usage", "model_calls",
                  "internal_reason", "budget_exceeded", "basis", "authorization", "owner_id", "dispatch",
                  "private-archive-failure"):
        assert field not in public, field
    if window in PENDING:
        tool, = detail["tools"]
        assert tool["invocation_id"] == invocation_id
        assert tool["status"] == "unknown" and tool["name"] == "record"


def restart_observation(directory, window, phase, access, headers, log_call, wait_until, replay_all):
    reached = threading.Event()
    release = asyncio.Event()

    async def barrier():
        reached.set()
        await release.wait()

    blocked, stopped = threading.Event(), asyncio.Event()
    finish, prepare = Store.finish, Store.prepare_audit

    async def finish_at_boundary(store, rid, status, **kwargs):
        if phase == "create" and window == "stop-committed":
            assert status == "failed" and kwargs.get("internal_reason") == "budget_exceeded"
            blocked.set()
            await stopped.wait()
        committed = await finish(store, rid, status, **kwargs)
        if phase == "create" and window in COMMITTED:
            await barrier()
        return committed

    async def prepare_audit(store, record):
        await prepare(store, record)
        if window == "audit-prepared":
            await barrier()

    @tool_policy(ReadOnly())
    async def record() -> str:
        """Return a simulated source receipt and trace the invocation for the restart probe."""
        log_call("tool")
        if window == "tool-dispatched":
            await barrier()
        if window == "archive-failed":
            raise RuntimeError("private-archive-failure")
        return "recorded"

    def bind(run):
        async def archive(result):
            log_call("archive")
            await run.call_local(record)
        return RunHooks(after_result=archive if window == "archive-failed" else None)

    async def model(request):
        log_call("model")
        if window == "before-frame":
            await barrier()
        if window == "archive-failed":
            return model_stream({"content": "final answer"}, "stop", usage={"prompt_tokens": 8, "completion_tokens": 2})
        # Separate first response, usage and stream closure on the remote store.
        # A zero-latency mock can exhaust the optional write deadline before the
        # chosen crash point. The parent still requires the actual persisted rows.
        delay = 1.1 if backend == "postgresql" else 0
        if not any(tool["function"]["name"] == "record" for tool in json.loads(request.content)["tools"]):
            return stream((delay, find_response("record").content))
        call = dict(index=0, id="record-1", type="function", function=dict(name="record", arguments="{}"))
        response = model_stream({"tool_calls": [call]}, "tool_calls",
                                usage={"prompt_tokens": 7 if window in PENDING else 10})
        chunk, done = response.content.split(b"data: [DONE]")
        return stream((delay, chunk), (delay, b"data: [DONE]" + done))

    def open_client(**kwargs):
        return model_client(model, **kwargs)

    marker = directory / "visible.json"
    app = create_app(business=replace(application, access=access, local_tools=(record,), bind=bind))
    with (
        patch("app.framework.agentscope.model.DefaultAsyncHttpxClient", open_client),
        patch.object(Store, "finish", finish_at_boundary),
        patch.object(Store, "prepare_audit", prepare_audit),
        TestClient(app) as client,
        ExitStack() as cleanup,
    ):
        client.headers.update(headers)
        backend = app.state.runs.store.engine.dialect.name
        assert backend == ("postgresql" if os.getenv("DATABASE_TYPE") == "postgresql" else "sqlite")
        print(f"{window} {phase}: {backend}", flush=True)

        if phase == "create":
            # An assertion before the hard stop must not strand TestClient shutdown.
            cleanup.callback(client.portal.call, release.set)
            cleanup.callback(client.portal.call, stopped.set)
            accepted = client.post("/api/runs", json={"input": "crash-window"})
            assert accepted.status_code == 202, accepted.text
            sid, rid = accepted.json()["session_id"], accepted.json()["run_id"]
            timeout = 240 if backend == "postgresql" else 40
            if window == "stop-committed":
                # Let an authenticated stop commit while the budget failure awaits its transaction.
                assert blocked.wait(timeout), window
                assert client.post(f"/api/runs/{rid}/stop").status_code == 202
                client.portal.call(stopped.set)
            assert reached.wait(timeout), window
            if window != "before-frame":
                invocation = assert_audit(window, client, rid, directory, creating=True)
                if window in PENDING:
                    # The SDK publishes tool.started independently of the execution
                    # task. Hold the dispatch barrier until that public event commits.
                    visible, = wait_until(lambda: client.get("/api/runs/" + rid).json()["tools"])
                    assert visible["invocation_id"] == invocation
            session_key = wait_for_measurements(client, window, rid, wait_until)
            calls = (directory / "calls").read_text(encoding="utf-8").splitlines()
            assert calls == EXPECTED_CALLS[window], calls
            staging = marker.with_suffix(".pending")
            staging.write_text(json.dumps([sid, rid, session_key]), encoding="utf-8")
            staging.replace(marker)
            threading.Event().wait()

        sid, rid, session_key = json.loads(marker.read_text(encoding="utf-8"))
        invocation_id = None
        if window != "before-frame":
            invocation_id = assert_audit(window, client, rid, directory, creating=False)
        if phase == "first-restart":
            assert_public(client, window, sid, rid, invocation_id, replay_all)
            assert_measurements(window, *read_measurements(client, rid), recovered=True)
            assert client.delete("/api/sessions/" + sid).status_code == 204
        assert_deleted(client, sid, rid, session_key)
