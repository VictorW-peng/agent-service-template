"""MCP-05 receipts are independent, authorized evidence of a prior operation."""
import pytest
from mcp.types import CallToolResult

from app.extensions import OperationNotExecuted, Permit, RunHooks
from app.framework.agentscope.mcp_receipts import receipt_evidence
from support.mcp_writes import delegate, write_agent
from support.runs import wait_confirmation, wait_run
from support.tool_audit import audit_rows


def receipt(operation_id, **changes):
    return {"operation_id": operation_id, "execution_state": "completed",
            "recorded_at": "2026-12-21T11:55:00+08:00", "business_reference": "private-ticket", **changes}


@pytest.mark.parametrize("state", ["completed", "not_sent", "rejected", "unknown"])
def test_only_the_operation_receipt_provides_write_evidence(state):
    payload = receipt("op-1", execution_state=state)
    reply = CallToolResult(content=[], structured_content={
        "found": True, "receipt": payload, "result_meta": {"request_id": "query-request"},
    })
    evidence = receipt_evidence(reply, "op-1")
    assert evidence.state == state and evidence.source == "receipt"
    assert evidence.business_reference == "private-ticket" and evidence.value == payload
    assert evidence.resubmission_allowed is False


@pytest.mark.parametrize("found, payload", [
    (True, None), (False, None), (False, receipt("op-1")), (1, receipt("op-1")),
    (True, receipt("different-operation")),
    (True, {"operation_id": "op-1", "recorded_at": "2026-12-21T11:55:00Z"}),
    (True, receipt("op-1", execution_state="success")),
    (True, receipt("op-1", recorded_at="2026-12-21T11:55:00")),
    (True, receipt("op-1", recorded_at=0)),
    (True, receipt("op-1", recorded_at="0")),
    (True, receipt("op-1", business_reference={"untrusted": "value"})),
    (True, receipt("op-1", resubmission_allowed=True)),
])
def test_missing_mismatched_or_invalid_receipt_is_not_write_evidence(found, payload):
    reply = CallToolResult(content=[], structured_content={
        "found": found, "receipt": payload, "result_meta": {"execution_state": "completed"},
    })
    assert receipt_evidence(reply, "op-1") is None


def uncertain_write():
    return CallToolResult(content=[], is_error=True, meta={"app/tool_error": {
        "request_id": "write-request", "execution_state": "unknown", "code": "DEPENDENCY_TIMEOUT",
    }})


def approve(client):
    rid = client.post("/api/runs", json={"input": "acknowledge alarm"}).json()["run_id"]
    cid = wait_confirmation(client, rid)["confirmation_id"]
    client.post(f"/api/runs/{rid}/confirmations/{cid}", json={"decision": "approve"}).raise_for_status()
    return rid, wait_run(client, rid)


@pytest.mark.parametrize("source", ["static", "nacos"])
def test_unknown_write_and_retry_query_current_receipt_without_replaying_write(source):
    calls, issues = [], []

    async def call_tool(name, arguments, *, meta):
        calls.append((name, arguments, meta))
        if name == "ack":
            return uncertain_write()
        return CallToolResult(content=[], structured_content={
            "found": True, "receipt": receipt(arguments["operation_id"]),
            "result_meta": {"request_id": f"read-{len(calls)}"},
        })

    def bind(run):
        async def after(result):
            try:
                await run.call_mcp("equipment", "ack", {"id": 7})
            except OperationNotExecuted as exc:
                issues.append((exc.kind, exc.receipt))
        return RunHooks(after_result=after)

    with write_agent(bind, call_tool, source=source) as client:
        first, view = approve(client)
        assert view["confirmations"][0]["execution"] == "completed"
        second = client.post(f"/api/runs/{first}/retry").json()["run_id"]
        retry = wait_run(client, second)
        assert retry["status"] == "completed" and not retry["confirmations"]
        rows = audit_rows(client)

    assert [name for name, _, _ in calls] == ["ack", "get_operation_receipt", "get_operation_receipt"]
    assert [(kind, evidence.business_reference) for kind, evidence in issues] == [
        ("already_completed", "private-ticket"), ("already_completed", "private-ticket"),
    ]
    write, = [row for row in rows if row["tool_name"] == "ack" and row["dispatch"] == "dispatched"]
    operation_id = write["operation_id"]
    assert operation_id and write["upstream_state"] == "unknown" and write["request_id"] == "write-request"
    queries = [row for row in rows if row["tool_name"] == "get_operation_receipt"]
    for rid, row, (_, args, meta) in zip((first, second), queries, calls[1:], strict=True):
        assert args == {"operation_id": operation_id}
        assert meta == {"app/delegation": "grant-get_operation_receipt", "app/run_id": rid,
                        "app/invocation_id": row["invocation_id"]}
        assert row["operation_id"] == operation_id and row["related_invocation_id"] == write["invocation_id"]
        assert row["effect"] == "read" and row["basis"] == "restricted"
        assert row["upstream_state"] == "completed" and row["evidence_source"] == "receipt"
    assert [row["request_id"] for row in queries] == ["read-2", "read-3"]
    assert "private-ticket" not in str((rows, view, retry))


@pytest.mark.parametrize("failure", ["public", "denied", "mismatch", "missing", "error"])
def test_unverified_receipt_blocks_following_writes_despite_successful_query_or_service_access(failure):
    calls, issues = [], []

    async def decide(login, target):
        if target.kind == "tool" and target.source[-1] == "get_operation_receipt":
            if failure == "public":
                return Permit(public=True)
            if failure == "denied":
                return None
        return await delegate(login, target)

    async def call_tool(name, arguments, *, meta):
        calls.append(name)
        if name == "ack":
            return uncertain_write()
        if failure == "error":
            return CallToolResult(content=[], is_error=True, meta={"app/tool_error": {
                "code": "INTERNAL_ERROR", "execution_state": "completed", "request_id": "read-error",
            }})
        payload = None if failure == "missing" else receipt("someone-else")
        return CallToolResult(content=[], structured_content={"found": payload is not None, "receipt": payload})

    def bind(run):
        async def after(result):
            for number in (7, 8):
                try:
                    await run.call_mcp("equipment", "ack", {"id": number})
                except OperationNotExecuted as exc:
                    issues.append(exc.kind)
        return RunHooks(after_result=after)

    with write_agent(bind, call_tool, decide=decide) as client:
        _, view = approve(client)
        query, = [row for row in audit_rows(client) if row["tool_name"] == "get_operation_receipt"]

    assert issues == ["unknown", "write_blocked"]
    assert view["confirmations"][0]["execution"] == "unknown"
    assert query["upstream_state"] is None
    if failure in ("public", "denied"):
        assert calls == ["ack"] and query["dispatch"] == "not_sent"
    else:
        assert calls == ["ack", "get_operation_receipt"]
        assert query["outcome"] == ("failed" if failure == "error" else "success")
