import asyncio
import json
from dataclasses import replace
from threading import Event

import pytest

from app.bootstrap import application
from app.extensions import (
    OperationKey, OperationNotExecuted, Preview, RunHooks, ToolResultRule, WriteEvidence, WriteOperation,
    current_tool_call, tool_policy,
)
from support.runs import find_first, model_stream, replay, wait_confirmation, wait_run, with_model


def key(ctx):
    return OperationKey("repair", ctx.arguments["alarm"])


def test_business_local_write_gets_the_operation_id_and_returns_raw_value():
    calls, receipts, views = [], [], []

    @tool_policy(WriteOperation(identify=key, confirmation="direct", low_risk=True))
    async def reserve(alarm: str = "A1"):
        calls.append(current_tool_call())
        return {"reserved": alarm, "private": "business-only"}

    def bind(run):
        async def saved(answer):
            receipts.append(await run.call_local(reserve))

        return RunHooks(after_saved=saved, audit_fields=views.append)

    business = replace(application, local_tools=(reserve,), bind=bind)
    with with_model(lambda request: model_stream({"content": "ok"}, "stop"), business=business) as client:
        rid = client.post("/api/runs", json={"input": "go"}).json()["run_id"]
        run = wait_run(client, rid)
    assert run["status"] == "completed"
    assert run["tools"] == [] and run["confirmations"] == []
    assert receipts == [{"reserved": "A1", "private": "business-only"}]
    call, = calls
    assert call.run_id == rid and call.operation_id
    assert views[-1].operation_id == call.operation_id
    assert views[-1].outcome == "success"
    assert call.operation_id not in str(run)


def describe(ctx):
    return Preview("申请维修", ctx.arguments["alarm"], {"priority": ctx.arguments["priority"]}, "创建一张工单")


def ask_model(name, messages, *, alarms=("A1",)):
    @find_first(name)
    def respond(request):
        messages.append(json.loads(request.content)["messages"])
        if len(messages) <= len(alarms):
            alarm = alarms[len(messages) - 1]
            fn = dict(name=name, arguments=json.dumps({"alarm": alarm, "internal": "private-args"}))
            tool = dict(index=0, id=f"call-{len(messages)}", type="function", function=fn)
            return model_stream({"role": "assistant", "tool_calls": [tool]}, "tool_calls")
        return model_stream({"content": "ok"}, "stop")

    return respond


@pytest.mark.parametrize("resolution, message", [
    ("rejected", "用户已拒绝本次操作。"),
    ("expired", "本次操作确认已过期。"),
])
def test_model_rejection_is_explained_and_blocks_a_different_business_write(resolution, message):
    messages, writes, blocked = [], [], []

    @tool_policy(WriteOperation(identify=key, describe=describe))
    def submit(alarm: str, internal: str, priority: int = 2):
        writes.append(alarm)

    @tool_policy(WriteOperation(identify=key, low_risk=True, confirmation="direct"))
    def reserve(alarm: str):
        writes.append(alarm)

    def bind(run):
        async def saved(answer):
            try:
                await run.call_local(reserve, alarm="A3")
            except OperationNotExecuted as exc:
                blocked.append(exc.kind)

        return RunHooks(after_saved=saved)

    business = replace(application, local_tools=(submit, reserve), bind=bind)
    timeout = "0.45" if resolution == "expired" else "10"
    with with_model(ask_model("submit", messages, alarms=("A1", "A2")), business=business,
                    AGENT_CONFIRMATION_TIMEOUT_SECONDS=timeout) as client:
        ids = client.post("/api/runs", json={"input": "go"}).json()
        rid = ids["run_id"]
        pending = wait_confirmation(client, rid)
        assert pending["target"] == "A1" and pending["parameters"] == {"priority": 2}
        assert not writes
        url = f"/api/runs/{rid}/confirmations/{pending['confirmation_id']}"
        if resolution == "rejected":
            assert client.post(url, json={"decision": "reject"}).status_code == 200
        run = wait_run(client, rid)
        events = replay(client, ids["session_id"])
        assert client.get("/api/sessions/" + ids["session_id"]).json()["runs"] == [run]
    assert "private-args" not in str((pending, run, events))
    assert message in str(messages[1]) and "本轮已禁止后续业务写入。" in str(messages[2])
    assert run["status"] == "completed"
    assert blocked == ["write_blocked"] and not writes
    history, = run["confirmations"]
    assert (history["resolution"], history["execution"]) == (resolution, "not_sent")
    decision, = [e["confirmation"] for e in events if e["type"] == "confirmation.resolved"]
    assert decision["resolution"] == resolution
    assert not any(e["type"] == "tool.output" for e in events)
    finished = [e for e in events if e["type"] == "tool.finished"]
    for tools in (run["tools"], finished):
        assert [tool["tool_call_id"] for tool in tools] == ["call-1", "call-2"]
        for tool in tools:
            assert tool["status"] == "error"
            assert tool["output"] is None and tool["output_status"] is None


def test_model_stream_settles_only_after_all_raw_values_and_closes_before_next_write():
    messages, events = [], []

    class Receipt:
        def classify(self, ctx, result):
            events.append(result)
            return WriteEvidence("completed", "repair")

    @tool_policy(WriteOperation(identify=key, describe=describe, receipt=Receipt()))
    async def submit(alarm: str, internal: str, priority: int = 2):
        try:
            events.append(current_tool_call().operation_id)
            yield "first"
            yield {"result": "second"}
        finally:
            events.append("closed")

    @tool_policy(WriteOperation(identify=key, low_risk=True, confirmation="direct"))
    def reserve(alarm: str):
        events.append(alarm)

    def bind(run):
        async def saved(answer):
            await run.call_local(reserve, alarm="A2")

        return RunHooks(after_saved=saved)

    business = replace(application, local_tools=(submit, reserve), bind=bind)
    with with_model(ask_model("submit", messages), business=business) as client:
        rid = client.post("/api/runs", json={"input": "go"}).json()["run_id"]
        cid = wait_confirmation(client, rid)["confirmation_id"]
        assert not events
        assert client.post(f"/api/runs/{rid}/confirmations/{cid}", json={"decision": "approve"}).status_code == 200
        run = wait_run(client, rid)
        deltas = [e["output"] for e in replay(client, run["session_id"]) if e["type"] == "tool.output"]
    assert events[0] and events[1:] == ["closed", ("first", {"result": "second"}), "A2"]
    assert deltas[0] == "first" and "second" in deltas[1]
    assert run["tools"][0]["output"] == "".join(deltas)
    assert run["confirmations"][0]["execution"] == "completed"
    assert run["status"] == "completed"
    assert "first" in str(messages[-1]) and "second" in str(messages[-1])


def test_approved_model_write_survives_conversion_failure_without_disclosure_or_resubmission():
    messages, writes = [], []

    def failed(run, raw):
        raise ValueError(raw)

    rule = ToolResultRule(model=failed, public="same")

    @tool_policy(WriteOperation(identify=key, describe=describe), result=rule)
    def submit(alarm: str, internal: str, priority: int = 2):
        writes.append(alarm)
        return "private-result"

    business = replace(application, local_tools=(submit,))
    with with_model(ask_model("submit", messages), business=business) as client:
        ids = client.post("/api/runs", json={"input": "go"}).json()
        rid = ids["run_id"]
        cid = wait_confirmation(client, rid)["confirmation_id"]
        assert client.post(f"/api/runs/{rid}/confirmations/{cid}", json={"decision": "approve"}).status_code == 200
        run = wait_run(client, rid)
        assert "private-result" not in str((messages, run, replay(client, ids["session_id"])))
    assert writes == ["A1"]
    assert run["confirmations"][0]["execution"] == "completed"
    assert run["tools"][0]["output_status"] == "conversion_failed"
    assert "工具结果转换失败" in str(messages[-1])


def test_stopping_unfiltered_model_stream_closes_generator_and_keeps_unverified_outcome():
    started, closed = Event(), Event()
    views = []

    @tool_policy(WriteOperation(identify=key, describe=describe))
    async def submit(alarm: str, internal: str, priority: int = 2):
        try:
            yield "first"
            started.set()
            await asyncio.Event().wait()
        finally:
            closed.set()

    business = replace(application, local_tools=(submit,), bind=lambda run: RunHooks(audit_fields=views.append))
    with with_model(ask_model("submit", []), business=business) as client:
        rid = client.post("/api/runs", json={"input": "go"}).json()["run_id"]
        cid = wait_confirmation(client, rid)["confirmation_id"]
        assert client.post(f"/api/runs/{rid}/confirmations/{cid}", json={"decision": "approve"}).status_code == 200
        assert started.wait(5)
        client.post(f"/api/runs/{rid}/stop").raise_for_status()
        run = wait_run(client, rid)
    assert closed.is_set() and run["status"] == "stopped"
    assert run["confirmations"][0]["execution"] == "unknown"
    assert views[-1].dispatch == "dispatched" and views[-1].outcome == "unknown"
