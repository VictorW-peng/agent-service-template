import asyncio
import json

import pytest
from mcp.types import CallToolResult

from app.extensions import OperationNotExecuted, Permit, RunHooks, WriteEvidence, WriteOperation, direct_tool
from app.framework.tools.mcp_transport import ToolCallError
from support.mcp_writes import delegate, identify, write_agent
from support.runs import find_first, model_stream, wait_confirmation, wait_run
from support.tool_audit import audit_rows


def test_nacos_write_queues_before_a_later_direct_write_while_checking_registration():
    sent, outcomes = [], []

    class Receipt:
        def classify(self, ctx, result):
            return WriteEvidence("completed", "return")

    @direct_tool(operation=WriteOperation(identify=identify, confirmation="direct", low_risk=True, receipt=Receipt()))
    async def archive(id: int):
        sent.append(id)

    async def call_tool(name, arguments, *, meta):
        sent.append(name)
        return CallToolResult(content=[])

    def bind(run):
        async def saved(result):
            results = await asyncio.gather(
                run.call_mcp("equipment", "ack", {"id": 7}), run.call_direct(archive, id=8),
                return_exceptions=True,
            )
            outcomes.extend(item.kind for item in results if isinstance(item, OperationNotExecuted))
        return RunHooks(after_result=saved)

    with write_agent(bind, call_tool, source="nacos") as client:
        rid = client.post("/api/runs", json={"input": "investigate"}).json()["run_id"]
        cid = wait_confirmation(client, rid)["confirmation_id"]
        client.post(f"/api/runs/{rid}/confirmations/{cid}", json={"decision": "reject"}).raise_for_status()
        assert wait_run(client, rid)["status"] == "completed"
        assert sent == [] and outcomes == ["rejected", "write_blocked"]


@pytest.mark.parametrize("source", ["static", "nacos"])
def test_confirmed_write_signs_after_approval_and_records_source_result(source):
    calls, grants, connections = [], [], []
    arguments = {"id": 7}

    class Signer:
        async def sign(self, grant):
            grants.append(grant)
            return "private-proof"

    async def call_tool(name, arguments, *, meta):
        calls.append((name, arguments, meta))
        return CallToolResult(content=[], structured_content={"result_meta": {"request_id": "req-1"}})

    def bind(run):
        async def saved(result):
            await run.call_mcp("equipment", "ack", arguments)
        return RunHooks(after_result=saved)

    with write_agent(bind, call_tool, signer=Signer(), source=source, connections=connections) as client:
        rid = client.post("/api/runs", json={"input": "investigate"}).json()["run_id"]
        cid = wait_confirmation(client, rid)["confirmation_id"]
        assert calls == grants == connections == []
        arguments["id"] = 8
        client.post(f"/api/runs/{rid}/confirmations/{cid}", json={"decision": "approve"}).raise_for_status()
        run = wait_run(client, rid)
        assert run["status"] == "completed" and run["confirmations"][0]["execution"] == "completed"
        row, = audit_rows(client)
        grant, = grants
        assert grant.subject == "alice" and grant.audience == "plant"
        assert grant.operation_id == row["operation_id"] and row["operation_id"]
        assert row["source"] == source and row["request_id"] == "req-1"
        assert calls == [("ack", {"id": 7}, {
            "app/delegation": "grant-ack", "app/confirmation": "private-proof",
            "app/run_id": rid, "app/invocation_id": row["invocation_id"], "app/operation_id": row["operation_id"],
        })]
        for marker in ("private-proof", "grant-ack", row["operation_id"]):
            assert marker not in str(run)
        assert "private-proof" not in str(row)


@pytest.mark.parametrize("withdrawal", ["notified", "silent", "registration", "during_signing"])
def test_nacos_approval_cannot_dispatch_a_withdrawn_binding(withdrawal):
    signed, sent, errors = [], [], []

    class Signer:
        async def sign(self, grant):
            signed.append(grant)
            if withdrawal == "during_signing":
                registry.policies[registry.data_id] = {}
            return "private-proof"

    async def call_tool(name, arguments, *, meta):
        sent.append(name)
        return CallToolResult(content=[])

    def bind(run):
        async def saved(result):
            try:
                await run.call_mcp("equipment", "ack", {"id": 7})
            except ToolCallError as exc:
                errors.append(exc.kind)
        return RunHooks(after_result=saved)

    with write_agent(bind, call_tool, signer=Signer(), source="nacos") as client:
        registry = client.app.state.catalog.registry
        rid = client.post("/api/runs", json={"input": "investigate"}).json()["run_id"]
        cid = wait_confirmation(client, rid)["confirmation_id"]
        if withdrawal == "registration":
            registry.endpoints.clear()
        elif withdrawal in ("silent", "notified"):
            registry.policies[registry.data_id] = {}
            if withdrawal == "notified":
                client.portal.call(registry.listeners[registry.data_id])
        client.post(f"/api/runs/{rid}/confirmations/{cid}", json={"decision": "approve"}).raise_for_status()
        run = wait_run(client, rid)
        row, = audit_rows(client)
    assert len(signed) == int(withdrawal == "during_signing") and sent == []
    assert run["status"] == "completed" and errors == ["denied"]
    item, = run["confirmations"]
    assert (item["resolution"], item["execution"]) == ("approved", "not_sent")
    assert row["dispatch"] == "not_sent" and row["authorization"] == "denied"


@pytest.mark.parametrize("name, args", [("ack", {"id": 7}), ("get_operation_receipt", {"operation_id": "x"})])
def test_public_access_cannot_authorize_direct_writes_or_their_receipts(name, args):
    calls, errors = [], []

    async def decide(login, target):
        return Permit(public=target.kind == "tool")

    async def call_tool(name, arguments, *, meta):
        calls.append(meta)
        return CallToolResult(content=[])

    def bind(run):
        async def saved(result):
            try:
                await run.call_mcp("equipment", name, args)
            except ToolCallError as exc:
                errors.append(exc.kind)
        return RunHooks(after_result=saved)

    operation = WriteOperation(identify=identify, confirmation="direct", low_risk=True)
    with write_agent(bind, call_tool, decide=decide, operation=operation) as client:
        rid = client.post("/api/runs", json={"input": "investigate"}).json()["run_id"]
        assert wait_run(client, rid)["status"] == "completed"
        row, = audit_rows(client)
    assert errors == ["denied"] and calls == []
    assert row["dispatch"] == "not_sent" and row["authorization"] == "denied"


@pytest.mark.parametrize("behavior", ["raise", " ", "", 123, "reject"])
def test_model_sees_safe_failure_without_dispatch_or_credential_leak(behavior, caplog):
    sent, signed, messages = [], [], []

    class Signer:
        async def sign(self, grant):
            signed.append(grant)
            if behavior == "raise":
                raise ValueError("private-signing-error")
            return behavior

    async def call_tool(name, arguments, *, meta):
        sent.append(meta)
        return CallToolResult(content=[])

    @find_first("ack")
    def respond(request):
        messages.append(json.loads(request.content)["messages"])
        if len(messages) > 1:
            return model_stream({"content": "done"}, "stop")
        call = {"index": 0, "id": "1", "type": "function",
                "function": {"name": "ack", "arguments": '{"id":7}'}}
        return model_stream({"role": "assistant", "tool_calls": [call]}, "tool_calls")

    with write_agent(lambda run: RunHooks(), call_tool, signer=Signer(), respond=respond) as client:
        rid = client.post("/api/runs", json={"input": "investigate"}).json()["run_id"]
        cid = wait_confirmation(client, rid)["confirmation_id"]
        decision = "reject" if behavior == "reject" else "approve"
        client.post(f"/api/runs/{rid}/confirmations/{cid}", json={"decision": decision}).raise_for_status()
        run = wait_run(client, rid)
        row, = [row for row in audit_rows(client) if row["tool_name"] == "ack"]
    assert run["status"] == "completed" and run["confirmations"][0]["execution"] == "not_sent"
    assert not sent and len(signed) == int(decision == "approve")
    assert row["dispatch"] == "not_sent"
    assert ("用户已拒绝" if behavior == "reject" else "无法核实本次操作") in str(messages[-1])
    tool, = run["tools"]
    assert tool["output"] is None and tool["output_status"] is None
    for marker in ("OperationNotExecuted", "private-signing-error"):
        assert marker not in str((messages, run, row, caplog.text))


@pytest.mark.parametrize("obstacle", ["receipt", "revoked"])
def test_write_requires_a_receipt_for_this_operation_and_current_permission_after_signing(obstacle):
    sent, signed = [], []
    schema = None
    if obstacle == "receipt":
        # A service that accepts the catalog's discovery probe alone cannot reconcile this write.
        schema = {"type": "object", "required": ["operation_id"], "properties": {
            "operation_id": {"type": "string", "enum": ["210f4d1a254341b99ec37ff8d425b520"]},
        }}

    class Signer:
        async def sign(self, grant):
            signed.append(grant)
            return "private-proof"

    async def decide(login, target):
        if target.kind == "tool" and signed and obstacle == "revoked":
            return None
        return await delegate(login, target)

    async def call_tool(name, arguments, *, meta):
        sent.append(meta)
        return CallToolResult(content=[])

    def bind(run):
        async def saved(result):
            try:
                await run.call_mcp("equipment", "ack", {"id": 7})
            except OperationNotExecuted as exc:
                assert exc.kind == "verification_failed"
        return RunHooks(after_result=saved)

    with write_agent(bind, call_tool, signer=Signer(), decide=decide, receipt_schema=schema) as client:
        rid = client.post("/api/runs", json={"input": "investigate"}).json()["run_id"]
        cid = wait_confirmation(client, rid)["confirmation_id"]
        client.post(f"/api/runs/{rid}/confirmations/{cid}", json={"decision": "approve"}).raise_for_status()
        run = wait_run(client, rid)
        row, = audit_rows(client)
    assert not sent and len(signed) == int(obstacle == "revoked")
    assert row["dispatch"] == "not_sent" and run["confirmations"][0]["execution"] == "not_sent"


@pytest.mark.parametrize("state, notice", [
    ("completed", "已完成"), ("not_sent", "未发出"), ("rejected", "已拒绝"),
])
def test_explicit_source_errors_report_known_write_state_without_query_or_resend(state, notice):
    sent, errors = [], []

    async def call_tool(name, arguments, *, meta):
        sent.append((name, meta))
        return CallToolResult(content=[], is_error=True, meta={"app/tool_error": {
            "code": "DEPENDENCY_INVALID_RESPONSE", "request_id": "req-2", "execution_state": state,
        }})

    def bind(run):
        async def saved(result):
            try:
                await run.call_mcp("equipment", "ack", {"id": 7})
            except ToolCallError as exc:
                errors.append(str(exc))
        return RunHooks(after_result=saved)

    operation = WriteOperation(identify=identify, confirmation="direct", low_risk=True)
    with write_agent(bind, call_tool, operation=operation) as client:
        rid = client.post("/api/runs", json={"input": "investigate"}).json()["run_id"]
        assert wait_run(client, rid)["status"] == "completed"
        row, = audit_rows(client)
    (name, meta), = sent
    assert name == "ack" and "app/confirmation" not in meta and meta["app/delegation"] == "grant-ack"
    assert row["operation_id"] == meta["app/operation_id"] and row["request_id"] == "req-2"
    assert row["upstream_state"] == state and row["outcome"] == "failed"
    assert notice in errors[0]
