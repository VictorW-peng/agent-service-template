"""Exercise operation decisions from a different authenticated entry point."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import replace
from threading import Event

import pytest

from app.bootstrap import application
from app.extensions import (
    Changed, OperationKey, OperationNotExecuted, Preview, Proceed, ReadOnly, RunHooks,
    Unnecessary, WriteOperation, current_tool_call, tool_policy,
)
from support.access import TestAccess
from support.runs import model_stream, replay, wait_confirmation, wait_run, with_model


def describe(ctx):
    return Preview("acknowledge", ctx.arguments["alarm"], {"before": 80}, "change", "private-revision")


def identify(ctx):
    return OperationKey("ack", ctx.arguments["alarm"])


@contextmanager
def scenario(*, recheck=None, describe=describe, required=False, **env):
    access = TestAccess()
    calls, reasons = [], []

    @tool_policy(WriteOperation(identify=identify, describe=describe, recheck=recheck))
    async def acknowledge(alarm: str, raw: str):
        calls.append((alarm, current_tool_call().operation_id))
        return "private-result"

    @tool_policy(WriteOperation(identify=identify, confirmation="direct", low_risk=True))
    async def log_alarm(alarm: str):
        calls.append((alarm, current_tool_call().operation_id))

    @tool_policy(ReadOnly())
    async def query():
        return "readable"

    def bind(run):
        async def after_result(result):
            try:
                await run.call_local(acknowledge, alarm="A08-1", raw="private-argument")
            except OperationNotExecuted as error:
                reasons.append(error.kind)
                if error.kind in ("rejected", "expired"):
                    try:
                        await run.call_local(log_alarm, alarm="A08-2")
                    except OperationNotExecuted as blocked:
                        reasons.append(blocked.kind)
                        if required:
                            raise
                    reasons.append(await run.call_local(query))
        return RunHooks(after_result=after_result)

    app = replace(application, access=access.policy, local_tools=(acknowledge, log_alarm, query), bind=bind)
    with with_model(lambda request: model_stream({"content": "analysis"}, "stop"),
                    business=app, AGENT_AUTH_MODE="required", **env) as client:
        client.headers.update(access.headers("alice"))
        ids = client.post("/api/runs", json={"input": "investigate"}).json()
        yield client, ids["run_id"], ids["session_id"], access, calls, reasons


def test_owner_reconnect_race_and_private_history():
    with scenario() as (client, rid, sid, access, calls, reasons):
        pending = wait_confirmation(client, rid)
        cid = pending["confirmation_id"]
        assert calls == []
        session = client.get("/api/sessions/" + sid).json()
        assert session["active_run_id"] == rid and session["runs"][0]["pending_confirmation"] == pending
        assert client.post("/api/runs", json={"input": "busy", "session_id": sid}).status_code == 409
        path = f"/api/runs/{rid}/confirmations/{cid}"
        approval = {"decision": "approve"}
        assert client.post(path, json=approval, headers=access.headers("bob")).status_code == 404
        assert client.post(path.replace(rid, "other"), json=approval).status_code == 404
        assert client.post(path, json=approval, headers={"X-Chat-Viewer": "changed"}).status_code == 409
        assert client.post(path, json=dict(approval, arguments={})).status_code == 422
        assert calls == []
        del client.headers["Authorization"]
        client.cookies.set("session", "web-alice")
        with ThreadPoolExecutor(2) as pool:
            answers = list(pool.map(lambda _: client.post(path, json=approval), range(2)))
        assert [response.status_code for response in answers] == [200, 200]
        assert answers[0].json() == answers[1].json()
        assert client.post(path, json={"decision": "reject"}).status_code == 409
        run = wait_run(client, rid)
        assert run["status"] == "completed" and not reasons
        assert len(calls) == 1 and calls[0][1]
        assert not run["pending_confirmation"] and run["tools"] == []
        history, = run["confirmations"]
        assert (history["resolution"], history["execution"]) == ("approved", "completed")
        events = replay(client, sid, headers={"cookie": "session=web-alice"})
        decisions = [e["confirmation"] for e in events if e["type"].startswith("confirmation.")]
        seq = next(i for i, e in enumerate(events, 1) if e["type"] == "confirmation.requested")
        assert len(decisions) == 2 and dict(decisions[0], start_seq=seq) == pending
        assert history["start_seq"] == seq and "start_seq" not in decisions[0]
        assert decisions[1]["resolution"] == "approved" and decisions[1]["execution"] == "pending"
        assert client.get("/api/sessions/" + sid).json()["runs"] == [run]
        assert client.post(path, json=approval).json() == answers[0].json()
        for marker in ("private-", "alice", calls[0][1], "scope_ref", "input_tokens"):
            assert marker not in str((run, events))


@pytest.mark.parametrize("required, expire", [(False, False), (False, True), (True, False)])
def test_refusal_blocks_other_writes_and_preserves_analysis(required, expire):
    timeout = "0.45" if expire else "10"
    with scenario(required=required, AGENT_CONFIRMATION_TIMEOUT_SECONDS=timeout) as (client, rid, sid, _, calls, reasons):
        pending = wait_confirmation(client, rid)
        path = f"/api/runs/{rid}/confirmations/" + pending["confirmation_id"]
        if not expire:
            assert client.post(path, json={"decision": "reject"}).status_code == 200
        run = wait_run(client, rid)
        assert client.post(path, json={"decision": "approve"}).status_code == 409
        assert calls == [] and reasons == ["expired" if expire else "rejected", "write_blocked"] + (
            [] if required else ["readable"])
        assert run["status"] == ("failed" if required else "completed")
        assert run["confirmations"][0]["execution"] == "not_sent"
        assert client.get("/api/sessions/" + sid).json()["context_head_run_id"] == (None if required else rid)


@pytest.mark.parametrize("rejected", [False, True])
def test_cancelled_wait_closes_request_and_honors_a_committed_refusal(monkeypatch, rejected):
    attempts, outcomes = [], []
    cancelled, resume = Event(), asyncio.Event()

    @tool_policy(WriteOperation(identify=identify, describe=describe))
    async def acknowledge(alarm: str):
        outcomes.append(alarm)

    @tool_policy(WriteOperation(identify=identify, low_risk=True, confirmation="direct"))
    async def archive(alarm: str):
        outcomes.append(alarm)

    def bind(run):
        async def after_result(result):
            task = asyncio.create_task(run.call_local(acknowledge, alarm="A08"))
            attempts.append(task)
            try:
                await task
            except asyncio.CancelledError:
                cancelled.set()
            await resume.wait()
            try:
                await run.call_local(archive, alarm="A09")
            except OperationNotExecuted as exc:
                outcomes.append(exc.kind)
        return RunHooks(after_result=after_result)

    app = replace(application, local_tools=(acknowledge, archive), bind=bind)
    with with_model(lambda request: model_stream({"content": "ok"}, "stop"), business=app) as client:
        rid = client.post("/api/runs", json={"input": "ack"}).json()["run_id"]
        cid = wait_confirmation(client, rid)["confirmation_id"]
        path = f"/api/runs/{rid}/confirmations/{cid}"
        try:
            if rejected:
                # Lose the wakeup so the caller is cancelled before it can poll the stored refusal.
                monkeypatch.setattr(client.app.state.runs.active[rid].operations, "wake", lambda cid: None)
                client.post(path, json={"decision": "reject"}).raise_for_status()
            client.portal.call(attempts[0].cancel)
            assert cancelled.wait(3)
            assert client.post(path, json={"decision": "approve"}).status_code == 409
            view = client.get(f"/api/runs/{rid}").json()
            assert view["status"] == "running" and view["pending_confirmation"] is None
            assert view["confirmations"][0]["resolution"] == ("rejected" if rejected else "invalidated")
        finally:
            client.portal.call(resume.set)
        assert wait_run(client, rid)["status"] == "completed"
        assert outcomes == (["write_blocked"] if rejected else ["A09"])


def test_new_condition_requires_a_new_decision_and_can_become_unnecessary():
    def check(ctx, preview):
        if preview.parameters["before"] == 80:
            return Changed(replace(preview, parameters={"before": 85}, revision="new"))
        return Unnecessary()

    with scenario(recheck=check) as (client, rid, _, _, calls, reasons):
        first = wait_confirmation(client, rid)["confirmation_id"]
        path = f"/api/runs/{rid}/confirmations/"
        approval = {"decision": "approve"}
        assert client.post(path + first, json=approval).status_code == 200
        second = wait_confirmation(client, rid, previous=first)
        assert second["parameters"] == {"before": 85}
        assert client.post(path + first, json={"decision": "reject"}).status_code == 409
        assert client.post(path + second["confirmation_id"], json=approval).status_code == 200
        run = wait_run(client, rid)
        assert [v["reason"] for v in run["confirmations"]] == ["changed", "unnecessary"]
        assert calls == [] and reasons == ["unnecessary"]


@pytest.mark.parametrize("stop", [True, False])
def test_stop_or_revoke_during_wait_without_subscriber(stop):
    with scenario(AGENT_ACCESS_RECHECK_SECONDS="0.1") as (client, rid, sid, access, calls, _):
        pending = wait_confirmation(client, rid)
        if stop:
            client.post(f"/api/runs/{rid}/stop").raise_for_status()
        else:
            access.denied.add(("alice", "tool"))
        run = wait_run(client, rid)
        assert not calls and run["confirmations"][0]["resolution"] == "invalidated"
        if stop:
            assert run["status"] == "stopped"
        else:
            assert run["error_code"] == "access_revoked"
        response = client.post(f"/api/runs/{rid}/confirmations/" + pending["confirmation_id"],
                               json={"decision": "approve"})
        assert response.status_code == 409


def test_stop_after_approval_during_business_recheck():
    entered = Event()

    async def review(ctx, preview):
        entered.set()
        await asyncio.sleep(20)
        return Proceed()

    with scenario(recheck=review) as (client, rid, _, _, calls, _):
        cid = wait_confirmation(client, rid)["confirmation_id"]
        client.post(f"/api/runs/{rid}/confirmations/{cid}", json={"decision": "approve"}).raise_for_status()
        assert entered.wait(3)
        client.post(f"/api/runs/{rid}/stop").raise_for_status()
        run = wait_run(client, rid)
        assert run["status"] == "stopped" and not calls
        assert run["confirmations"][0]["execution"] == "not_sent"


def test_invalid_summary_cannot_disclose_arguments_or_dispatch():
    with scenario(describe=lambda ctx: replace(describe(ctx), parameters={"bad": float("inf")})) as values:
        client, rid, _, _, calls, reasons = values
        run = wait_run(client, rid)
        assert run["confirmations"] == [] and "private-" not in str(run)
        assert reasons == ["verification_failed"] and not calls


def test_run_deadline_invalidates_before_single_item_expires():
    with scenario(RUN_TIMEOUT_SECONDS="1.8", AGENT_CONFIRMATION_TIMEOUT_SECONDS="30") as values:
        client, rid, _, _, calls, _ = values
        pending = wait_confirmation(client, rid)
        run = wait_run(client, rid)
        assert run["status"] == "failed" and not calls
        item, = run["confirmations"]
        assert (item["resolution"], item["reason"]) == ("invalidated", "run_timeout")
        assert item["confirmation_id"] == pending["confirmation_id"]


@pytest.mark.parametrize("failure", ["revoked", "unavailable", "business"])
def test_approval_does_not_skip_final_review(failure):
    async def check(ctx, preview):
        if failure == "business":
            raise ValueError("private-failure")
        if failure == "revoked":
            access.denied.add(("alice", "tool"))
        else:
            class Failure(set):
                def __contains__(self, pair):
                    if pair[1] == "tool":
                        raise RuntimeError("unavailable")
                    return super().__contains__(pair)

            access.denied = Failure()
        return Proceed()

    with scenario(recheck=check) as (client, rid, _, access, calls, reasons):
        cid = wait_confirmation(client, rid)["confirmation_id"]
        client.post(f"/api/runs/{rid}/confirmations/{cid}", json={"decision": "approve"}).raise_for_status()
        run = wait_run(client, rid)
        assert not calls and "private-" not in str(run)
        assert run["confirmations"][0]["execution"] == "not_sent"
        if failure == "business":
            assert reasons == ["verification_failed"]
        else:
            assert run["status"] == "failed"


def test_two_independent_reads_overlap_while_confirmed_and_direct_writes_stay_ordered():
    released, both_reading, writing = Event(), Event(), Event()
    order = []

    @tool_policy(ReadOnly())
    async def independent():
        order.append("read")
        if order.count("read") == 2:
            both_reading.set()
        while not both_reading.is_set():
            await asyncio.sleep(0.01)

    @tool_policy(WriteOperation(identify=identify, describe=describe))
    async def acknowledge(alarm: str):
        order.append(alarm)
        writing.set()
        while not released.is_set():
            await asyncio.sleep(0.01)

    @tool_policy(WriteOperation(identify=identify, confirmation="direct", low_risk=True))
    async def archive(alarm: str):
        order.append(alarm)

    def bind(run):
        async def after_result(result):
            await asyncio.gather(
                run.call_local(acknowledge, alarm="A08-1"), run.call_local(archive, alarm="archive"),
                run.call_local(acknowledge, alarm="A08-2"), run.call_local(independent), run.call_local(independent),
            )
        return RunHooks(after_result=after_result)

    business = replace(application, local_tools=(acknowledge, archive, independent), bind=bind)
    with with_model(lambda request: model_stream({"content": "ok"}, "stop"), business=business) as client:
        rid = client.post("/api/runs", json={"input": "alarms"}).json()["run_id"]
        path = f"/api/runs/{rid}/confirmations/"
        first = wait_confirmation(client, rid)
        assert first["target"] == "A08-1" and both_reading.wait(2) and order == ["read", "read"]
        client.post(path + first["confirmation_id"], json={"decision": "approve"}).raise_for_status()
        assert writing.wait(3)
        try:
            assert client.get(f"/api/runs/{rid}").json()["pending_confirmation"] is None
            assert order == ["read", "read", "A08-1"]
        finally:
            released.set()
        second = wait_confirmation(client, rid, previous=first["confirmation_id"])
        assert second["target"] == "A08-2"
        assert order[-1] == "archive"
        client.post(path + second["confirmation_id"], json={"decision": "approve"}).raise_for_status()
        run = wait_run(client, rid)
        assert run["status"] == "completed" and order[-3:] == ["A08-1", "archive", "A08-2"]
        assert [item["execution"] for item in run["confirmations"]] == ["completed", "completed"]


def test_lost_wakeup_is_recovered_without_using_the_sdk_timeout(monkeypatch):
    from app.extensions import direct_tool
    import time

    calls = []

    @direct_tool(operation=ReadOnly(confirmation="confirm", describe=describe), timeout=0.2)
    async def inspect_alarm(alarm: str):
        calls.append(alarm)
        return "ok"

    def bind(run):
        async def after_result(result):
            await run.call_direct(inspect_alarm, alarm="A08-1")
        return RunHooks(after_result=after_result)

    app = replace(application, bind=bind)
    with with_model(lambda request: model_stream({"content": "ok"}, "stop"), business=app,
                    AGENT_ACCESS_RECHECK_SECONDS="0.1") as client:
        rid = client.post("/api/runs", json={"input": "read"}).json()["run_id"]
        cid = wait_confirmation(client, rid)["confirmation_id"]
        monkeypatch.setattr(client.app.state.runs.active[rid].operations, "wake", lambda cid: None)
        time.sleep(0.3)
        client.post(f"/api/runs/{rid}/confirmations/{cid}", json={"decision": "approve"}).raise_for_status()
        assert wait_run(client, rid)["status"] == "completed" and calls == ["A08-1"]


def test_authorization_denial_precedes_request():
    access, calls = TestAccess(), []
    access.denied.add(("alice", "tool"))

    @tool_policy(WriteOperation(identify=identify, describe=describe))
    async def acknowledge(alarm: str):
        calls.append(alarm)

    def bind(run):
        async def after_result(result):
            await run.call_local(acknowledge, alarm="A08-1")
        return RunHooks(after_result=after_result)

    app = replace(application, access=access.policy, local_tools=(acknowledge,), bind=bind)
    with with_model(lambda request: model_stream({"content": "ok"}, "stop"), business=app,
                    AGENT_AUTH_MODE="required") as client:
        client.headers.update(access.headers("alice"))
        ids = client.post("/api/runs", json={"input": "check"}).json()
        run = wait_run(client, ids["run_id"])
        assert not calls and run["status"] == "failed" and not run["confirmations"]
        events = replay(client, ids["session_id"], headers=access.headers("alice"))
        assert not any(e["type"].startswith("confirmation.") for e in events)
