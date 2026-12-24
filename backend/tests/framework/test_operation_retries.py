"""Cross-attempt operation identity and authorized receipt delivery via the Agent API."""
import json
from dataclasses import replace

import httpx
import pytest

from app.bootstrap import application
from app.extensions import (
    OperationKey, OperationNotExecuted, Preview, Proceed, RunHooks, ToolResultRule, Unnecessary,
    WriteEvidence, WriteOperation,
    current_tool_call, direct_tool, tool_policy, write_request_extensions,
)
from support.runs import find_first, model_stream, replay, wait_confirmation, wait_run, with_model
from .test_context_readback import invoke


def identify(ctx):
    return OperationKey("repair", ctx.arguments["alarm"])


def describe(ctx):
    return Preview("报修", ctx.arguments["alarm"], {"code": "E08"}, "新建维修单")


def answer(request):
    return model_stream({"content": "ok"}, "stop")


def retry(client, rid):
    response = client.post(f"/api/runs/{rid}/retry")
    response.raise_for_status()
    return response.json()["run_id"]


def decide(client, rid, alarm, decision="approve", previous=None):
    item = wait_confirmation(client, rid, previous=previous)
    assert item["target"] == alarm
    cid = item["confirmation_id"]
    client.post(f"/api/runs/{rid}/confirmations/{cid}", json={"decision": decision}).raise_for_status()
    return cid


class Repairs:
    def __init__(self):
        self.sent = []
        self.tickets = {}
        self.queries = []

    def create(self, alarm):
        call = current_tool_call()
        self.sent.append((alarm, call))
        self.tickets.setdefault(call.operation_id, alarm)
        return {"ticket": alarm, "private": "original"}

    def classify(self, ctx, result):
        return WriteEvidence("completed", "repair")

    async def lookup(self, subject, operation_id):
        self.queries.append(operation_id)
        ticket = self.tickets[operation_id]
        return WriteEvidence("completed", "repair", value={"ticket": ticket, "private": "current"},
                             result_summary="private-lookup")

    def restore(self, ctx, evidence):
        return evidence.value


def test_retry_and_regeneration_follow_alarm_identity_and_use_only_current_receipts():
    repairs = Repairs()
    values, attempts, views = [], [], []

    @tool_policy(WriteOperation(identify=identify, describe=describe, receipt=repairs))
    def submit(alarm: str):
        return repairs.create(alarm)

    def bind(run):
        async def save(answer):
            attempts.append((run.run_id, run.original_run_id))
            for alarm in ("BA" if len(attempts) == 2 else "AB"):
                values.append(await run.call_local(submit, alarm=alarm, summarize=lambda raw: raw["ticket"]))
            if len(attempts) == 1:
                raise TimeoutError("lost answer")

        return RunHooks(after_saved=save, audit_fields=views.append)

    app = replace(application, bind=bind, local_tools=(submit,))
    with with_model(answer, business=app) as client:
        ids = client.post("/api/runs", json={"input": "报修 E08"}).json()
        first, sid = ids["run_id"], ids["session_id"]
        ca = decide(client, first, "A")
        cb = decide(client, first, "B", previous=ca)
        assert wait_run(client, first)["status"] == "failed"
        second = retry(client, first)
        regenerated = wait_run(client, second)
        assert regenerated["status"] == "completed"
        assert not regenerated["confirmations"]
        assert [tool["output"] for tool in regenerated["tools"]] == ["B", "A"]
        third = retry(client, second)
        assert wait_run(client, third)["status"] == "completed"
        new = client.post("/api/runs", json={"input": "报修 E08", "session_id": sid}).json()["run_id"]
        cc = decide(client, new, "A")
        cd = decide(client, new, "B", previous=cc)
        assert wait_run(client, new)["status"] == "completed"
        assert "private" not in str((replay(client, sid), client.get(f"/api/sessions/{sid}").json()))

    assert attempts == [(first, first), (second, first), (third, first), (new, new)]
    assert len({ca, cb, cc, cd}) == 4
    assert [alarm for alarm, _ in repairs.sent] == ["A", "B", "A", "B"]
    assert len(repairs.tickets) == 4
    a, b, c, d = repairs.tickets
    assert repairs.queries == [b, a, a, b]
    assert values[2:6] == [{"ticket": alarm, "private": "current"} for alarm in "BAAB"]
    calls = [v for v in views if v.phase == "finish" and v.tool_name == "submit"]
    assert len({v.invocation_id for v in calls}) == 8
    assert [v.operation_id for v in calls] == [a, b, b, a, a, b, c, d]


@pytest.mark.parametrize("channel", ["http", "sdk"])
def test_lost_direct_response_restores_authorized_result_once_and_preserves_transport(channel):
    repairs = Repairs()
    values, views = [], []

    def lost_response(alarm):
        repairs.create(alarm)
        raise httpx.ReadError("private-transport")

    def factory():
        transport = httpx.MockTransport(lambda request: lost_response(request.url.path.strip("/")))
        return httpx.AsyncClient(base_url="https://repair.test", transport=transport)

    policy = WriteOperation(identify=identify, describe=describe, receipt=repairs)

    @direct_tool(operation=policy, http=factory)
    async def submit(client, /, alarm: str):
        await client.post("/" + alarm, extensions=write_request_extensions())

    @direct_tool(operation=policy)
    async def save(alarm: str):
        lost_response(alarm)

    def bind(run):
        async def after(answer):
            tool = submit if channel == "http" else save
            values.append(await run.call_direct(tool, alarm="A", summarize=lambda raw: raw["ticket"]))

        return RunHooks(after_saved=after, audit_fields=views.append)

    with with_model(answer, business=replace(application, bind=bind)) as client:
        rid = client.post("/api/runs", json={"input": "维修"}).json()["run_id"]
        decide(client, rid, "A")
        run = wait_run(client, rid)
        assert run["confirmations"][0]["execution"] == "completed"
        assert run["confirmations"][0]["result_summary"] is None
        assert run["tools"][0]["output"] == "A"
        repeated = wait_run(client, retry(client, rid))
        assert repeated["tools"][0]["output"] == "A" and repeated["confirmations"] == []
        assert "private" not in str((run, repeated))
    assert values == [{"ticket": "A", "private": "current"}] * 2
    (_, call), = repairs.sent
    assert repairs.queries == [call.operation_id] * 2
    original, restored = [v for v in views if v.phase == "finish"]
    assert (original.dispatch, original.outcome, original.reason) == ("dispatched", "unknown", "transport_error")
    assert (restored.dispatch, restored.outcome) == ("not_sent", "not_executed")


def model_steps(messages):
    @find_first("submit", before=(1, 3))
    def respond(request):
        messages.append(json.loads(request.content)["messages"])
        return invoke("submit", alarm="A") if len(messages) % 2 else answer(request)

    return respond


@pytest.mark.parametrize("channel", ["local", "direct"])
def test_model_gets_filtered_receipt_after_conversion_failure_without_repeating_write(channel):
    repairs, messages = Repairs(), []

    def project(run, raw):
        if not run.retry_of_run_id:
            raise ValueError("private-projection")
        return "model-" + raw["ticket"]

    rule = ToolResultRule(model=project, public=lambda run, raw: "user-" + raw["ticket"])
    policy = WriteOperation(identify=identify, describe=describe, receipt=repairs)
    decorate = tool_policy(policy, result=rule) if channel == "local" else direct_tool(operation=policy, result=rule)

    @decorate
    async def submit(alarm: str):
        repairs.create(alarm)
        raise ConnectionError("private")

    business = replace(application, local_tools=(submit,))
    with with_model(model_steps(messages), business=business) as client:
        first = client.post("/api/runs", json={"input": "维修"}).json()["run_id"]
        decide(client, first, "A")
        run = wait_run(client, first)
        assert run["confirmations"][0]["execution"] == "completed"
        assert "工具结果转换失败" in str(messages[1])
        repeated = wait_run(client, retry(client, first))
        assert not repeated["confirmations"]
        assert repeated["tools"][-1]["output"] == "user-A"
    assert "model-A" in str(messages[-1]) and "user-A" not in str(messages)
    assert "private" not in str((messages, run, repeated))
    (_, call), = repairs.sent
    assert repairs.queries == [call.operation_id] * 2


def test_script_unknown_result_uses_receipt_instead_of_launching_another_process(tmp_path):
    from support.runs import find_response
    from .test_skill_scripts import TOOL, args, write_script_app

    business, marker = write_script_app(tmp_path)
    adapter = business.tool_adapters[-1]
    queries, messages = [], []

    class Receipt:
        def classify(self, ctx, result):
            return WriteEvidence("unknown", "submission")

        async def lookup(self, subject, operation_id):
            queries.append(operation_id)
            return WriteEvidence("completed", "repair", value={"model": "verified", "private": "hidden"})

        def restore(self, ctx, evidence):
            return evidence.value

    rule = replace(adapter.operations["repair"], receipt=Receipt())
    adapters = (*business.tool_adapters[:-1], replace(adapter, operations={"repair": rule}))
    app = replace(business, tool_adapters=adapters)

    def respond(request):
        messages.append(json.loads(request.content)["messages"])
        return [find_response(skills=("one",)), invoke("Skill", skill="one"),
                invoke(TOOL, **args()), answer(request)][(len(messages) - 1) % 4]

    with with_model(respond, business=app, AGENT_SKILLS_DIR=str(tmp_path)) as client:
        first = client.post("/api/runs", json={"input": "维修"}).json()["run_id"]
        decide(client, first, "A08")
        run = wait_run(client, first)
        assert run["confirmations"][0]["execution"] == "completed"
        assert "verified" in str(messages[3])
        repeated = wait_run(client, retry(client, first))
        assert repeated["status"] == "completed" and not repeated["confirmations"]
        assert "verified" in str(messages[-1]) and "hidden" not in str(messages)
    line, = marker.read_text().splitlines()
    assert queries == [json.loads(line)[1]] * 2


@pytest.mark.parametrize("loss", ["exception", "unverified"])
def test_model_stream_with_uncertain_write_closes_before_looking_up_receipt(loss):
    messages, events = [], []

    class Receipt(Repairs):
        def classify(self, ctx, result):
            return WriteEvidence("unknown", "submission")

        async def lookup(self, subject, operation_id):
            events.append("lookup")
            return WriteEvidence("completed", "repair", value="工单已受理")

    repairs = Receipt()

    @tool_policy(WriteOperation(identify=identify, describe=describe, receipt=repairs))
    async def submit(alarm: str):
        try:
            repairs.create(alarm)
            yield "已提交"
            if loss == "exception":
                raise ConnectionError("private")
        finally:
            events.append("closed")

    business = replace(application, local_tools=(submit,))
    with with_model(model_steps(messages), business=business) as client:
        first = client.post("/api/runs", json={"input": "维修"}).json()["run_id"]
        decide(client, first, "A")
        run = wait_run(client, first)
        assert run["confirmations"][0]["execution"] == "completed"
    assert events == ["closed", "lookup"]
    assert "工单已受理" in str(messages[-1]) and "private" not in str(messages)


@pytest.mark.parametrize("cause", ["no_lookup", "missing", "fault", "unknown"])
def test_unverified_write_requires_manual_check_even_when_retry_changes_tool_and_key(cause):
    messages, writes, blocked, queries = [], [], [], []

    class Receipt:
        def classify(self, ctx, result):
            return WriteEvidence("unknown", "submitted")

        async def lookup(self, subject, operation_id):
            queries.append(operation_id)
            if cause == "fault":
                raise TimeoutError("private")
            if cause == "missing":
                return None
            return WriteEvidence("unknown", "repair", value="private")

    policy = WriteOperation(identify=identify, describe=describe,
                            receipt=None if cause == "no_lookup" else Receipt())

    @tool_policy(policy)
    def submit(alarm: str):
        writes.append(current_tool_call().operation_id)
        raise ConnectionError("private")

    @tool_policy(WriteOperation(identify=identify, low_risk=True, confirmation="direct"))
    def other(alarm: str):
        writes.append(alarm)

    def bind(run):
        async def after(answer):
            try:
                await run.call_local(other, alarm="B")
            except OperationNotExecuted as exc:
                blocked.append(exc.kind)

        return RunHooks(after_saved=after)

    @find_first("submit")
    def respond(request):
        messages.append(json.loads(request.content)["messages"])
        return invoke("submit", alarm="A") if len(messages) == 1 else answer(request)

    business = replace(application, bind=bind, local_tools=(submit, other))
    with with_model(respond, business=business) as client:
        first = client.post("/api/runs", json={"input": "维修"}).json()["run_id"]
        decide(client, first, "A")
        run = wait_run(client, first)
        assert run["confirmations"][0]["execution"] == "unknown"
        assert "请人工核实" in str(messages[1]) and "private" not in str(messages)
        repeated = wait_run(client, retry(client, first))
        assert not repeated["confirmations"] and repeated["status"] == "completed"
    assert len(writes) == 1
    assert blocked == ["write_blocked", "unknown"]
    assert queries == ([] if cause == "no_lookup" else writes * 2)


@pytest.mark.parametrize("reason", ["rejected", "expired", "unnecessary"])
def test_unsent_attempt_requires_fresh_approval_for_new_parameters(reason):
    previews, values, writes = [], [], []

    def preview(ctx):
        previews.append(ctx.operation_id)
        return replace(describe(ctx), parameters={"priority": ctx.arguments["priority"]})

    def review(ctx, summary):
        return Unnecessary() if ctx.arguments["priority"] == 1 else Proceed()

    @tool_policy(WriteOperation(identify=identify, describe=preview, recheck=review))
    def submit(alarm: str, priority: int):
        writes.append((current_tool_call().operation_id, priority))
        return "ok"

    def bind(run):
        async def after(answer):
            try:
                values.append(await run.call_local(submit, alarm="A", priority=len(values) + 1))
            except OperationNotExecuted as exc:
                values.append(exc.kind)

        return RunHooks(after_saved=after)

    business = replace(application, bind=bind, local_tools=(submit,))
    timeout = "1" if reason == "expired" else "10"
    with with_model(answer, business=business, AGENT_CONFIRMATION_TIMEOUT_SECONDS=timeout) as client:
        first = client.post("/api/runs", json={"input": "维修"}).json()["run_id"]
        if reason != "expired":
            decide(client, first, "A", "reject" if reason == "rejected" else "approve")
        original, = wait_run(client, first)["confirmations"]
        assert original["execution"] == "not_sent" and not writes
        second = retry(client, first)
        cid = decide(client, second, "A")
        assert cid != original["confirmation_id"]
        approved, = wait_run(client, second)["confirmations"]
        assert approved["execution"] == "completed" and approved["parameters"] == {"priority": 2}
        assert wait_run(client, retry(client, second))["confirmations"] == []
        assert client.get(f"/api/runs/{first}").json()["confirmations"] == [original]
    assert values == [reason, "ok", "changed"]
    assert previews[0] == previews[1] and writes == [(previews[0], 2)]


def test_source_rejection_requires_receipt_permission_and_another_confirmation():
    attempts, queries, outcomes, tickets = [], [], [], []

    class Receipt:
        def classify(self, ctx, result):
            return WriteEvidence("completed", "repair")

        async def lookup(self, subject, operation_id):
            queries.append(operation_id)
            return WriteEvidence("rejected", "repair", resubmission_allowed=len(queries) >= 3)

    @tool_policy(WriteOperation(identify=identify, describe=describe, receipt=Receipt()))
    def submit(alarm: str):
        attempts.append(current_tool_call().operation_id)
        if len(attempts) == 1:
            raise TimeoutError
        tickets.append(alarm)
        return "ok"

    def bind(run):
        async def save(answer):
            try:
                outcomes.append(await run.call_local(submit, alarm="A"))
            except OperationNotExecuted as exc:
                outcomes.append(exc.kind)

        return RunHooks(after_saved=save)

    with with_model(answer, business=replace(application, local_tools=(submit,), bind=bind)) as client:
        first = client.post("/api/runs", json={"input": "维修"}).json()["run_id"]
        cid = decide(client, first, "A")
        original, = wait_run(client, first)["confirmations"]
        assert (original["resolution"], original["execution"]) == ("approved", "rejected")
        second = retry(client, first)
        assert wait_run(client, second)["confirmations"] == []
        assert not tickets
        third = retry(client, second)
        assert decide(client, third, "A") != cid
        assert wait_run(client, third)["confirmations"][0]["execution"] == "completed"
    assert outcomes == ["upstream_rejected", "upstream_rejected", "ok"]
    assert tickets == ["A"] and attempts == [attempts[0]] * 2 and queries == [attempts[0]] * 3


@pytest.mark.parametrize("registered_sibling", [False, True])
def test_business_direct_factory_does_not_borrow_another_namespace_receipt(registered_sibling):
    sent, queries, blocked = [], [], []

    def make_tool(namespace):
        class Receipt:
            def classify(self, ctx, result):
                return WriteEvidence("completed", "return")

            async def lookup(self, subject, operation_id):
                queries.append((namespace, operation_id))
                if namespace == "notify":
                    return WriteEvidence("not_sent", "receipt")

        @direct_tool(public_result=lambda value: value,
                     operation=WriteOperation(identify=lambda ctx: OperationKey(namespace, "A"),
                                              confirmation="direct", low_risk=True, receipt=Receipt()))
        async def execute():
            sent.append((namespace, current_tool_call().operation_id))
            if namespace == "repair":
                raise TimeoutError
            return "ok"

        return execute

    repair, notify = make_tool("repair"), make_tool("notify")

    @direct_tool(operation=WriteOperation(identify=lambda ctx: OperationKey("repair", "B"),
                                           confirmation="direct", low_risk=True))
    async def another_repair():
        sent.append(("other", current_tool_call().operation_id))
        return "ok"

    retry_tool = another_repair if registered_sibling else notify

    def bind(run):
        async def saved(result):
            try:
                await run.call_direct(repair if run.run_id == run.original_run_id else retry_tool)
            except OperationNotExecuted as error:
                blocked.append(error.kind)

        return RunHooks(after_saved=saved)

    app = replace(application, bind=bind, local_tools=(notify,) if registered_sibling else ())
    with with_model(answer, business=app) as client:
        first = client.post("/api/runs", json={"input": "repair"}).json()["run_id"]
        assert wait_run(client, first)["status"] == "completed"
        assert wait_run(client, retry(client, first))["status"] == "completed"
    assert blocked == ["unknown", "unknown"]
    assert len(sent) == 1 and queries == sent


def test_verified_completion_without_restoration_returns_only_the_allowed_receipt():
    messages, receipts, calls = [], [], []

    class Receipt:
        def classify(self, ctx, result):
            return WriteEvidence("completed", "repair")

        async def lookup(self, subject, operation_id):
            return WriteEvidence("completed", "repair", value="business-only")

    @tool_policy(WriteOperation(identify=identify, describe=describe, receipt=Receipt()))
    def submit(alarm: str):
        calls.append(alarm)
        return "已提交"

    def bind(run):
        async def save(answer):
            if run.retry_of_run_id:
                try:
                    await run.call_local(submit, alarm="A")
                except OperationNotExecuted as exc:
                    receipts.append((exc.kind, exc.receipt.value))

        return RunHooks(after_saved=save)

    app = replace(application, local_tools=(submit,), bind=bind)
    with with_model(model_steps(messages), business=app) as client:
        first = client.post("/api/runs", json={"input": "维修"}).json()["run_id"]
        decide(client, first, "A")
        assert wait_run(client, first)["status"] == "completed"
        repeated = wait_run(client, retry(client, first))
        assert repeated["status"] == "completed" and not repeated["confirmations"]
    assert "原操作已完成" in str(messages[-1])
    assert "business-only" not in str((messages, repeated))
    assert receipts == [("already_completed", "business-only")] and calls == ["A"]
