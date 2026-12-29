"""End-to-end tests for Ticket 03: managed @direct_tool(resource=...), guards, audit, and write settlement."""
from __future__ import annotations

import asyncio
import json
from dataclasses import replace
from datetime import UTC, datetime

import httpx
import pytest
from fastapi import APIRouter, Request
from fastapi.testclient import TestClient
from pydantic import BaseModel

from app.bootstrap import application, check_production, create_app
from app.extensions import (
    BusinessError,
    CallRunner,
    DependencyError,
    DependencyErrorCode,
    DirectCallError,
    HttpClient,
    ListResult,
    OperationKey,
    OperationNotExecuted,
    Preview,
    ReadOnly,
    ResultSource,
    RunHooks,
    ToolResultRule,
    UpstreamExecutionState,
    WriteEvidence,
    WriteOperation,
    build_result_meta,
    current_resource,
    direct_tool,
    read_request_extensions,
    resource_for,
    tool_policy,
    write_request_extensions,
)
from app.framework.config.health import CheckError
from app.framework.db.schema import confirmations, writes
from support.access import TestAccess
from support.runs import find_first, find_response, model_stream, wait_confirmation, wait_run, with_model
from support.tool_audit import audit_rows


def _finish(request):
    return model_stream({"content": "done"}, "stop")


def _execute(client, text="test"):
    rid = client.post("/api/runs", json={"input": text}).json()["run_id"]
    return wait_run(client, rid)


def _table_rows(client, table):
    async def read():
        async with client.app.state.business_transaction() as conn:
            rows = await conn.execute(table.select())
            return [dict(row) for row in rows.mappings()]

    return client.portal.call(read)


class _DummyManaged:
    def start(self):
        return None

    def close(self):
        return None


def test_direct_tool_resource_startup_and_check_production_validation(monkeypatch, tmp_path):
    @direct_tool(resource="mes.http", operation=ReadOnly(), public_result=str)
    async def read_mes(client, /, code: str):
        return code

    # 1. Missing BusinessApp.resources fails immediately in create_app
    with pytest.raises(ValueError, match="undeclared resource"):
        create_app(business=replace(application, local_tools=(read_mes,), resources=None))

    # 2. Declared resources does not include 'mes.http' -> fails on lifespan startup
    def register_other(registry):
        registry.register("other.http", factory=_DummyManaged, required=True)

    business_missing = replace(application, local_tools=(read_mes,), resources=register_other)
    with pytest.raises(ValueError, match="undeclared resource"):
        with with_model(_finish, business=business_missing):
            pass

    # 3. Sync function or non-positional-only param on @direct_tool(resource=...) fails create_app
    @direct_tool(resource="mes.http", operation=ReadOnly(), public_result=str)
    def sync_tool(client, /, code: str):
        return code

    @direct_tool(resource="mes.http", operation=ReadOnly(), public_result=str)
    async def non_posonly_tool(client, code: str):
        return code

    def register_mes(registry):
        registry.register("mes.http", factory=_DummyManaged, required=True)

    for bad_fn in (sync_tool, non_posonly_tool):
        with pytest.raises(ValueError):
            create_app(business=replace(application, local_tools=(bad_fn,), resources=register_mes))

    # 4. check_production catches undeclared resource reference
    from app import bootstrap as bootstrap_module
    from app.framework.config import settings as settings_module

    monkeypatch.setattr(bootstrap_module, "application", business_missing)
    monkeypatch.setattr(settings_module, "APP_ENV", "production")
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    monkeypatch.setenv("OPENAI_MODEL", "test-model")
    monkeypatch.setenv("AGENT_AUTH_MODE", "required")
    monkeypatch.setenv("DATABASE_TYPE", "postgresql")
    monkeypatch.setenv("DATABASE_USERNAME", "fixture")
    monkeypatch.setenv("DATABASE_PASSWORD", "test-secret")
    monkeypatch.setenv("AGENT_WORKSPACE_DIR", str(tmp_path))
    monkeypatch.setattr(
        bootstrap_module,
        "application",
        replace(business_missing, access=TestAccess().policy),
    )
    with pytest.raises(CheckError, match="invalid"):
        check_production(settings_module.PROJECT["name"], settings_module.PROJECT["version"])


def test_direct_tool_resource_deferred_write_guard_and_correlation_headers():
    sent: list[tuple[str, dict[str, str]]] = []
    blocked: list[str] = []
    stale: list[dict[str, object]] = []

    class Receipt:
        def classify(self, ctx, result):
            return WriteEvidence("completed", "return", business_reference=result["id"])

    write_op = WriteOperation(
        identify=lambda ctx: OperationKey("reserve_res", ctx.arguments["number"]),
        confirmation="direct",
        low_risk=True,
        receipt=Receipt(),
    )

    def register_resources(registry):
        async def handler(request: httpx.Request) -> httpx.Response:
            sent.append((
                request.url.path,
                {
                    "run": request.headers.get("X-Agent-Run-ID", ""),
                    "inv": request.headers.get("X-Agent-Invocation-ID", ""),
                },
            ))
            return httpx.Response(200, json={"ok": True})

        registry.register(
            "mes.http",
            factory=lambda: HttpClient(
                "https://mes.internal",
                policy=registry.execution,
                transport=httpx.MockTransport(handler),
                propagate_correlation=True,
                name="mes.http",
            ),
            required=True,
        )
        registry.register(
            "other.http",
            factory=lambda: HttpClient(
                "https://other.internal",
                policy=registry.execution,
                transport=httpx.MockTransport(lambda req: httpx.Response(200)),
                name="other.http",
            ),
            required=True,
        )

    @direct_tool(resource="mes.http", operation=write_op)
    async def reserve(client, /, number: str):
        # Cannot sneak request through a different managed HttpClient
        other = current_resource("other.http")
        with pytest.raises(DirectCallError) as other_err:
            await other.post("/sneak", extensions=write_request_extensions())
        assert other_err.value.kind == "denied"
        blocked.append("other_client")

        # Stale marker from previous invocation rejected
        if not stale:
            stale.append(write_request_extensions())
        else:
            with pytest.raises(DirectCallError) as stale_err:
                await client.post("/stale", extensions=stale[0])
            assert stale_err.value.kind == "denied"
            blocked.append("stale")

        # Unmarked request rejected on write tool
        with pytest.raises(DirectCallError) as unmarked_err:
            await client.post("/unmarked")
        assert unmarked_err.value.kind == "denied"
        blocked.append("unmarked")

        # Preflight read allowed without claiming write
        resp_check = await client.get("/check", extensions=read_request_extensions())
        assert resp_check.status_code == 200

        # Single marked write allowed
        resp_write = await client.post("/write", json={"number": number}, extensions=write_request_extensions())
        assert resp_write.status_code == 200

        # Second write / post-write request rejected
        with pytest.raises(DirectCallError) as again_err:
            await client.post("/again", extensions=write_request_extensions())
        assert again_err.value.kind == "denied"
        blocked.append("again")
        return {"id": number}

    @direct_tool(resource="mes.http", operation=write_op)
    async def preflight_only(client, /, number: str):
        await client.get("/only-check", extensions=read_request_extensions())
        return {"id": number}

    outcomes: list[object] = []

    def bind(run):
        async def saved(answer):
            outcomes.append(await run.call_direct(reserve, number="first"))
            outcomes.append(await run.call_direct(reserve, number="second"))
            with pytest.raises(DirectCallError) as no_write:
                await run.call_direct(preflight_only, number="third")
            outcomes.append(("preflight_only", no_write.value.kind))

        return RunHooks(after_saved=saved)

    access = TestAccess()
    business = replace(application, access=access.policy, resources=register_resources, bind=bind)
    with with_model(_finish, business=business, AGENT_AUTH_MODE="required") as client:
        client.headers.update(access.headers("alice"))
        run = _execute(client)
        rows = audit_rows(client)

    assert run["status"] == "completed", run
    assert outcomes == [{"id": "first"}, {"id": "second"}, ("preflight_only", "failed")]
    assert [path for path, _ in sent] == ["/check", "/write", "/check", "/write", "/only-check"]
    assert all(hdrs["run"] == run["run_id"] and hdrs["inv"] for _, hdrs in sent)
    assert blocked == ["other_client", "unmarked", "again", "other_client", "stale", "unmarked", "again"]

    # Third call (preflight_only) did not dispatch a write
    preflight_row = [r for r in rows if r["tool_name"] == "preflight_only"][0]
    assert (preflight_row["dispatch"], preflight_row["outcome"]) == ("not_sent", "not_executed")
    assert preflight_row["upstream_state"] is None


def test_gateway_tool_lightweight_guard_and_business_router_share_http_client():
    router_seen: list[tuple[str, str]] = []
    tool_blocked: list[str] = []

    def register_resources(registry):
        async def handler(request: httpx.Request) -> httpx.Response:
            router_seen.append((request.url.path, request.headers.get("X-Agent-Run-ID", "")))
            return httpx.Response(200, json={"path": request.url.path})

        registry.register(
            "mes.http",
            factory=lambda: HttpClient(
                "https://mes.internal",
                policy=registry.execution,
                transport=httpx.MockTransport(handler),
                propagate_correlation=True,
                name="mes.http",
            ),
            required=True,
        )
        registry.register(
            "mes.runner",
            factory=lambda: _RunnerResource(registry.execution),
            required=True,
        )

    class _RunnerResource:
        def __init__(self, policy):
            self.runner = CallRunner(policy, name="mes.runner")

        def start(self):
            return None

        async def close(self):
            await self.runner.finish_with(lambda: None)

    router = APIRouter()

    @router.get("/direct-ping")
    async def ping(request: Request):
        http = resource_for(request, "mes.http")
        resp = await http.get("/from-router")
        return resp.json()

    @tool_policy(ReadOnly())
    async def gateway_read(code: str):
        http = current_resource("mes.http")
        ok = await http.get(f"/items/{code}", extensions=read_request_extensions())
        # Read-only tool must be blocked from sending write_request_extensions()
        with pytest.raises(DirectCallError) as write_err:
            await http.post("/forbidden-write", extensions=write_request_extensions())
        assert write_err.value.kind == "denied"
        tool_blocked.append("http_write_marker")

        # Read-only tool must also be blocked from CallRunner(..., write=True)
        runner_res = current_resource("mes.runner")
        with pytest.raises(DirectCallError) as runner_err:
            await runner_res.runner.run_async(lambda: asyncio.sleep(0), write=True)
        assert runner_err.value.kind == "denied"
        tool_blocked.append("runner_write")
        return ok.json()

    access = TestAccess()

    @direct_tool(operation=ReadOnly(), public_result=str)
    async def revoked_mid_call():
        http = current_resource("mes.http")
        # Revoke user tool access mid-call -> lightweight before_http guard must deny before sending
        access.denied.add(("alice", "tool"))
        await http.get("/should-not-send")
        return "unreachable"

    results: list[object] = []

    def bind(run):
        async def saved(answer):
            if run.input == "gateway":
                results.append(await run.call_local(gateway_read, code="EQ-1"))
            elif run.input == "revoked":
                await run.call_direct(revoked_mid_call)

        return RunHooks(after_saved=saved)

    business = replace(
        application,
        access=access.policy,
        resources=register_resources,
        router=router,
        local_tools=(gateway_read, revoked_mid_call),
        bind=bind,
    )
    with with_model(_finish, business=business, AGENT_AUTH_MODE="required") as client:
        client.headers.update(access.headers("alice"))
        # 1. Ordinary business.router calls the same HttpClient cleanly without tool context
        route_resp = client.get("/api/business/direct-ping")
        assert route_resp.status_code == 200
        assert route_resp.json() == {"path": "/from-router"}

        # 2. Agent run executes Gateway local tool cleanly and blocks write markers/runner writes
        run_ok = _execute(client, text="gateway")
        assert run_ok["status"] == "completed", run_ok

        # 3. Revoking access mid-call causes lightweight before_http guard to deny before transport
        run_revoked = _execute(client, text="revoked")
        assert run_revoked["status"] == "failed", run_revoked
        rows = audit_rows(client)

    assert results == [{"path": "/items/EQ-1"}]
    assert tool_blocked == ["http_write_marker", "runner_write"]
    # Router call had no run_id header; tool call propagated run_id; revoked call never reached transport
    assert router_seen == [("/from-router", ""), ("/items/EQ-1", run_ok["run_id"])]
    revoked_row = [r for r in rows if r["tool_name"] == "revoked_mid_call"][0]
    assert revoked_row["authorization"] == "denied"
    assert revoked_row["reason"] == "denied"


def test_result_meta_request_id_alignment_subtask_revocation_and_shared_budget():
    class DeviceItem(BaseModel):
        id: str

    leaked_error: list[str] = []
    spawned: list[asyncio.Task[None]] = []
    tool_done = asyncio.Event()

    @direct_tool(
        operation=ReadOnly(),
        result=ToolResultRule(
            model=lambda run, raw: raw.model_dump(mode="json"),
            public="same",
        ),
    )
    async def list_devices() -> ListResult[DeviceItem]:
        """List devices."""
        meta = build_result_meta(
            sources=[ResultSource(code="MES", name="制造执行系统")],
            data_time=datetime(2026, 6, 1, 8, 0, tzinfo=UTC),
        )

        async def late_subtask():
            await tool_done.wait()
            try:
                build_result_meta(
                    sources=[ResultSource(code="MES", name="制造执行系统")],
                    data_time=None,
                )
            except RuntimeError as exc:
                leaked_error.append(type(exc).__name__)

        spawned.append(asyncio.create_task(late_subtask()))
        return ListResult[DeviceItem](
            items=[DeviceItem(id="D1")],
            count=1,
            total=1,
            truncated=False,
            result_meta=meta,
        )

    class _SlowRunnerResource:
        def __init__(self, policy):
            # Policy timeout is 10s, but @direct_tool(timeout=0.15) shrinks the shared execution_budget
            self.runner = CallRunner(policy.with_overrides(timeout_seconds=10.0), name="slow")

        def start(self):
            return None

        async def close(self):
            await self.runner.finish_with(lambda: None)

    observed_remaining: list[float] = []

    @direct_tool(timeout=0.15, operation=ReadOnly(), public_result=str)
    async def budget_bounded():
        """Bounded call."""
        res = current_resource("slow.runner")
        observed_remaining.append(res.runner.remaining_budget())
        with res.runner.budget(0.05):
            await res.runner.run_async(lambda: asyncio.sleep(2.0))
        return "too-late"

    def register_resources(registry):
        registry.register("slow.runner", factory=lambda: _SlowRunnerResource(registry.execution), required=True)

    messages: list[list[dict]] = []

    @find_first("list_devices")
    def respond(request):
        messages.append(json.loads(request.content)["messages"])
        if len(messages) == 1:
            call = {
                "index": 0,
                "id": "call-list",
                "type": "function",
                "function": {"name": "list_devices", "arguments": "{}"},
            }
            return model_stream({"role": "assistant", "tool_calls": [call]}, "tool_calls")
        return _finish(request)

    budget_err: list[tuple[str, str | None, str | None]] = []

    def bind(run):
        async def saved(answer):
            tool_done.set()
            if spawned:
                await asyncio.gather(*spawned)
            with pytest.raises(DirectCallError) as exc_info:
                await run.call_direct(budget_bounded)
            budget_err.append((exc_info.value.kind, exc_info.value.code, exc_info.value.execution_state))

        return RunHooks(after_saved=saved)

    business = replace(
        application,
        resources=register_resources,
        local_tools=(list_devices, budget_bounded),
        bind=bind,
    )
    with with_model(respond, business=business) as client:
        run = _execute(client)
        rows = audit_rows(client)

    assert run["status"] == "completed", run
    assert leaked_error == ["RuntimeError"]

    tool_entry = run["tools"][0]
    returned_request_id = tool_entry["output"]["result_meta"]["request_id"]
    assert len(returned_request_id) == 32
    list_row = [r for r in rows if r["tool_name"] == "list_devices"][0]
    assert list_row["request_id"] == returned_request_id
    assert list_row["outcome"] == "success"

    assert observed_remaining and observed_remaining[0] <= 0.16
    assert budget_err == [("timeout", "DEPENDENCY_TIMEOUT", "unknown")]
    budget_row = [r for r in rows if r["tool_name"] == "budget_bounded"][0]
    assert budget_row["reason"] == "dependency_timeout"
    assert budget_row["upstream_state"] == "unknown"


def test_integration_errors_map_to_audit_and_sanitized_model_feedback():
    def register_resources(registry):
        registry.register(
            "secret.disabled_pool",
            factory=_DummyManaged,
            required=False,
            enabled=False,
        )

    @direct_tool(operation=ReadOnly(), public_result=str)
    async def err_scope():
        """Scope denied."""
        raise DependencyError(
            DependencyErrorCode.QUERY_SCOPE_DENIED,
            UpstreamExecutionState.NOT_SENT,
            "无权查询该厂区设备数据。",
        )

    @direct_tool(operation=ReadOnly(), public_result=str)
    async def err_timeout_unknown():
        """Timeout unknown."""
        raise DependencyError(
            DependencyErrorCode.DEPENDENCY_TIMEOUT,
            UpstreamExecutionState.UNKNOWN,
            "MES 接口查询超时。",
        )

    @tool_policy(ReadOnly())
    async def err_concurrency():
        """Concurrency exceeded."""
        raise DependencyError(
            DependencyErrorCode.CONCURRENCY_EXCEEDED,
            UpstreamExecutionState.NOT_SENT,
            "下游并发已满，请稍后再试。",
        )

    @tool_policy(ReadOnly())
    async def err_business():
        """Business error."""
        raise BusinessError(
            business_code="EQUIPMENT_LOCKED",
            public_message="设备当前已锁定，禁止查询明细。",
            execution_state=UpstreamExecutionState.REJECTED,
        )

    @direct_tool(resource="secret.disabled_pool", operation=ReadOnly(), public_result=str)
    async def err_capability(client, /):
        """Disabled resource."""
        return "unreachable"

    script = [
        lambda: find_response("err_scope", "err_timeout_unknown", "err_concurrency"),
        lambda: model_stream({"role": "assistant", "tool_calls": [{"index": 0, "id": "c1", "type": "function", "function": {"name": "err_scope", "arguments": "{}"}}]}, "tool_calls"),
        lambda: model_stream({"role": "assistant", "tool_calls": [{"index": 0, "id": "c2", "type": "function", "function": {"name": "err_timeout_unknown", "arguments": "{}"}}]}, "tool_calls"),
        lambda: model_stream({"role": "assistant", "tool_calls": [{"index": 0, "id": "c3", "type": "function", "function": {"name": "err_concurrency", "arguments": "{}"}}]}, "tool_calls"),
        lambda: find_response("err_business", "err_capability"),
        lambda: model_stream({"role": "assistant", "tool_calls": [{"index": 0, "id": "c4", "type": "function", "function": {"name": "err_business", "arguments": "{}"}}]}, "tool_calls"),
        lambda: model_stream({"role": "assistant", "tool_calls": [{"index": 0, "id": "c5", "type": "function", "function": {"name": "err_capability", "arguments": "{}"}}]}, "tool_calls"),
    ]
    step = 0
    seen_tool_messages: list[str] = []

    def respond(request):
        nonlocal step
        body = json.loads(request.content)
        for msg in body["messages"]:
            if msg.get("role") == "tool":
                seen_tool_messages.append(msg.get("content", ""))
        if step < len(script):
            action = script[step]
            step += 1
            return action()
        return _finish(request)

    business = replace(
        application,
        resources=register_resources,
        local_tools=(err_scope, err_timeout_unknown, err_concurrency, err_business, err_capability),
    )
    with with_model(respond, business=business) as client:
        run = _execute(client)
        rows = {r["tool_name"]: r for r in audit_rows(client)}

    assert run["status"] == "completed", run
    joined_feedback = "\n".join(seen_tool_messages)

    # 1. QUERY_SCOPE_DENIED (dispatched non-deferred @direct_tool -> not_executed, never unknown)
    assert rows["err_scope"]["authorization"] == "denied"
    assert rows["err_scope"]["reason"] == "access_denied"
    assert rows["err_scope"]["upstream_state"] == "not_sent"
    assert rows["err_scope"]["outcome"] == "not_executed"
    assert rows["err_scope"]["request_id"]
    assert "无权查询该厂区设备数据。" in joined_feedback

    # 2. DEPENDENCY_TIMEOUT (UNKNOWN) -> includes unknown retry warning
    assert rows["err_timeout_unknown"]["reason"] == "dependency_timeout"
    assert rows["err_timeout_unknown"]["upstream_state"] == "unknown"
    assert rows["err_timeout_unknown"]["outcome"] == "unknown"
    assert "MES 接口查询超时。执行结果未知，请勿自动重试。" in joined_feedback

    # 3. CONCURRENCY_EXCEEDED (via plain @tool_policy local tool -> dispatched failure with not_sent)
    assert rows["err_concurrency"]["reason"] == "concurrency_exceeded"
    assert rows["err_concurrency"]["upstream_state"] == "not_sent"
    assert rows["err_concurrency"]["outcome"] == "failed"
    assert rows["err_concurrency"]["request_id"]
    assert "下游并发已满，请稍后再试。" in joined_feedback

    # 4. BusinessError (via plain @tool_policy local tool -> failed)
    assert rows["err_business"]["reason"] == "business_error"
    assert rows["err_business"]["upstream_state"] == "rejected"
    assert rows["err_business"]["outcome"] == "failed"
    assert "设备当前已锁定，禁止查询明细。" in joined_feedback

    # 5. CapabilityDisabledError via @direct_tool(resource=...) -> generic message, never leaks resource name
    assert rows["err_capability"]["reason"] == "capability_unavailable"
    assert rows["err_capability"]["upstream_state"] == "not_sent"
    assert rows["err_capability"]["dispatch"] == "not_sent"
    assert rows["err_capability"]["outcome"] == "not_executed"
    assert "依赖暂不可用，无法完成本次操作。" in joined_feedback
    assert "secret.disabled_pool" not in joined_feedback
    assert "secret.disabled_pool" not in str(rows)


@pytest.mark.parametrize("scenario", ["unknown_blocks", "unknown_restores", "not_sent_allows_next", "rejected_allows_next"])
def test_write_tool_integration_errors_settle_ledger_confirmation_and_reconciliation(scenario):
    lookup_calls: list[str] = []
    follow_up_outcomes: list[object] = []

    class Receipt:
        def classify(self, ctx, result):
            return WriteEvidence("completed", "return", business_reference=result["id"])

        async def lookup(self, subject, operation_id):
            lookup_calls.append(operation_id)
            if scenario == "unknown_restores":
                return WriteEvidence("completed", "lookup", value={"id": "restored-from-receipt"})
            return None

        def restore(self, ctx, evidence):
            return evidence.value

    def register_resources(registry):
        async def handler(request: httpx.Request) -> httpx.Response:
            if request.url.path == "/write-timeout":
                raise httpx.ReadTimeout("upstream read timeout secret-host")
            if request.url.path == "/write-connect-fail":
                raise httpx.ConnectError("connection refused secret-host")
            if request.url.path == "/write-ok":
                return httpx.Response(200, json={"id": "second-ok"})
            return httpx.Response(200, json={"id": "ok"})

        registry.register(
            "mes.http",
            factory=lambda: HttpClient(
                "https://mes.internal",
                policy=registry.execution,
                transport=httpx.MockTransport(handler),
                name="mes.http",
            ),
            required=True,
        )

    write_first = WriteOperation(
        identify=lambda ctx: OperationKey("ticket", ctx.arguments["ticket"]),
        describe=lambda ctx: Preview("submit", ctx.arguments["ticket"], {}, "submit workorder"),
        confirmation="confirm",
        receipt=Receipt(),
    )
    write_second = WriteOperation(
        identify=lambda ctx: OperationKey("ticket", ctx.arguments["ticket"]),
        confirmation="direct",
        low_risk=True,
        receipt=Receipt(),
    )

    @direct_tool(resource="mes.http", operation=write_first, public_result=str)
    async def submit_first(client, /, ticket: str):
        if scenario in ("unknown_blocks", "unknown_restores"):
            await client.post("/write-timeout", json={"ticket": ticket}, extensions=write_request_extensions())
        elif scenario == "not_sent_allows_next":
            await client.post("/write-connect-fail", json={"ticket": ticket}, extensions=write_request_extensions())
        elif scenario == "rejected_allows_next":
            await client.post("/write-ok", json={"ticket": ticket}, extensions=write_request_extensions())
            raise BusinessError(
                business_code="TICKET_REJECTED",
                public_message="工单已被 MES 明确拒绝。",
                execution_state=UpstreamExecutionState.REJECTED,
            )
        return {"id": ticket}

    @direct_tool(resource="mes.http", operation=write_second, public_result=str)
    async def submit_second(client, /, ticket: str):
        resp = await client.post("/write-ok", json={"ticket": ticket}, extensions=write_request_extensions())
        return resp.json()

    def bind(run):
        async def saved(answer):
            try:
                res1 = await run.call_direct(submit_first, ticket="T-1")
                follow_up_outcomes.append(("first_ok", res1))
            except OperationNotExecuted as exc:
                follow_up_outcomes.append(("first_op_not_exec", exc.kind))
            except DirectCallError as exc:
                follow_up_outcomes.append(("first_direct_err", exc.kind, exc.code, exc.execution_state, str(exc)))

            try:
                res2 = await run.call_direct(submit_second, ticket="T-2")
                follow_up_outcomes.append(("second_ok", res2))
            except OperationNotExecuted as exc:
                follow_up_outcomes.append(("second_op_not_exec", exc.kind))

        return RunHooks(after_saved=saved)

    business = replace(
        application,
        resources=register_resources,
        local_tools=(submit_first, submit_second),
        bind=bind,
    )
    with with_model(_finish, business=business) as client:
        rid = client.post("/api/runs", json={"input": "submit"}).json()["run_id"]
        cid = wait_confirmation(client, rid)["confirmation_id"]
        client.post(f"/api/runs/{rid}/confirmations/{cid}", json={"decision": "approve"}).raise_for_status()
        run = wait_run(client, rid)
        audits = audit_rows(client)
        write_rows = _table_rows(client, writes)
        conf_rows = _table_rows(client, confirmations)

    assert run["status"] == "completed", run
    first_audit = [r for r in audits if r["tool_name"] == "submit_first"][0]
    first_write = [r for r in write_rows if r["operation_id"] == first_audit["operation_id"]][0]
    first_conf = conf_rows[0]

    assert first_audit["request_id"]
    assert "secret-host" not in str((audits, follow_up_outcomes))

    if scenario == "unknown_blocks":
        assert first_audit["reason"] == "dependency_timeout"
        assert first_audit["upstream_state"] == "unknown"
        assert first_audit["outcome"] == "unknown"
        assert len(lookup_calls) == 1
        assert first_write["state"] == "unknown"
        assert first_conf["execution"] == "unknown"
        assert follow_up_outcomes == [
            ("first_op_not_exec", "unknown"),
            ("second_op_not_exec", "write_blocked"),
        ]
    elif scenario == "unknown_restores":
        assert first_audit["reason"] == "dependency_timeout"
        assert first_audit["upstream_state"] == "unknown"
        assert first_audit["outcome"] == "unknown"
        assert len(lookup_calls) == 1
        assert first_write["state"] == "completed"
        assert first_conf["execution"] == "completed"
        assert follow_up_outcomes == [
            ("first_ok", {"id": "restored-from-receipt"}),
            ("second_ok", {"id": "second-ok"}),
        ]
    elif scenario == "not_sent_allows_next":
        assert first_audit["reason"] == "dependency_unavailable"
        assert first_audit["upstream_state"] == "not_sent"
        assert first_audit["outcome"] == "failed"
        assert lookup_calls == []
        assert first_write["state"] == "unsent"
        assert first_conf["execution"] == "not_sent"
        assert follow_up_outcomes[0][:4] == ("first_direct_err", "failed", "DEPENDENCY_UNAVAILABLE", "not_sent")
        assert follow_up_outcomes[1] == ("second_ok", {"id": "second-ok"})
    elif scenario == "rejected_allows_next":
        assert first_audit["reason"] == "business_error"
        assert first_audit["upstream_state"] == "rejected"
        assert first_audit["outcome"] == "failed"
        assert lookup_calls == []
        assert first_write["state"] == "rejected"
        assert first_conf["execution"] == "rejected"
        assert follow_up_outcomes[0] == (
            "first_direct_err",
            "failed",
            "BUSINESS_ERROR",
            "rejected",
            "工单已被 MES 明确拒绝。",
        )
        assert follow_up_outcomes[1] == ("second_ok", {"id": "second-ok"})


def test_direct_tool_resource_rejects_non_http_client_and_keeps_legacy_tools_compatible():
    def register_resources(registry):
        registry.register("plain.client", factory=_DummyManaged, required=True)

    @direct_tool(resource="plain.client", operation=ReadOnly(), public_result=str)
    async def wrong_type(client, /):
        return "unreachable"

    def legacy_http_factory():
        return httpx.AsyncClient(
            base_url="https://legacy.test",
            transport=httpx.MockTransport(lambda req: httpx.Response(200, json={"legacy": req.url.path})),
        )

    @direct_tool(
        http=legacy_http_factory,
        operation=ReadOnly(),
        result=ToolResultRule(model=lambda run, raw: raw, public="same"),
    )
    async def legacy_http(client, /, path: str):
        resp = await client.get(path)
        return resp.json()

    @tool_policy(ReadOnly())
    def plain_sync_tool(value: int) -> dict[str, int]:
        return {"doubled": value * 2}

    seen: list[object] = []

    def bind(run):
        async def saved(answer):
            with pytest.raises(DirectCallError) as bad_type:
                await run.call_direct(wrong_type)
            seen.append(("wrong_type", bad_type.value.kind))
            seen.append(await run.call_direct(legacy_http, path="/ok"))
            seen.append(await run.call_local(plain_sync_tool, value=21))

        return RunHooks(after_saved=saved)

    business = replace(
        application,
        resources=register_resources,
        local_tools=(wrong_type, legacy_http, plain_sync_tool),
        bind=bind,
    )
    with with_model(_finish, business=business) as client:
        run = _execute(client)

    assert run["status"] == "completed", run
    assert seen == [("wrong_type", "failed"), {"legacy": "/ok"}, {"doubled": 42}]


def test_direct_tool_resource_slow_access_recheck_pauses_timeout_and_preserves_not_sent():
    slow_access_active = False
    slow_access_count = 0

    class _SlowRecheckAccess(TestAccess):
        async def decide(self, login, target):
            nonlocal slow_access_count
            if slow_access_active and target.kind == "tool":
                slow_access_count += 1
                await asyncio.sleep(0.25)
            return await super().decide(login, target)

    access = _SlowRecheckAccess()

    def register_resources(registry):
        tight_policy = registry.execution.with_overrides(timeout_seconds=0.15, http_max_concurrency=1)

        async def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, json={"ok": True, "path": request.url.path})

        registry.register(
            "mes.http",
            factory=lambda: HttpClient(
                "https://mes.internal",
                policy=tight_policy,
                transport=httpx.MockTransport(handler),
                name="mes.http",
            ),
            required=True,
        )

    @direct_tool(resource="mes.http", timeout=0.15, operation=ReadOnly(), public_result=str)
    async def guarded_read(client, /):
        nonlocal slow_access_active
        slow_access_active = True
        try:
            resp = await client.get("/fast-upstream", extensions=read_request_extensions())
        finally:
            slow_access_active = False
        return resp.json()

    @direct_tool(resource="mes.http", timeout=0.2, operation=ReadOnly(), public_result=str)
    async def pre_send_expired(client, /):
        with client._runner.budget(0.03):
            await asyncio.sleep(0.05)
            await client.get("/never-sent", extensions=read_request_extensions())
        return {"ok": True}

    results: list[object] = []

    def bind(run):
        async def saved(answer):
            results.append(await run.call_direct(guarded_read))
            with pytest.raises(DirectCallError) as expired_err:
                await run.call_direct(pre_send_expired)
            results.append((
                "expired",
                expired_err.value.kind,
                expired_err.value.code,
                expired_err.value.execution_state,
            ))

        return RunHooks(after_saved=saved)

    business = replace(
        application,
        access=access.policy,
        resources=register_resources,
        local_tools=(guarded_read, pre_send_expired),
        bind=bind,
    )
    with with_model(_finish, business=business, AGENT_AUTH_MODE="required") as client:
        client.headers.update(access.headers("alice"))
        run = _execute(client)
        rows = {r["tool_name"]: r for r in audit_rows(client)}

    assert run["status"] == "completed", run
    assert slow_access_count >= 1
    assert results == [
        {"ok": True, "path": "/fast-upstream"},
        ("expired", "timeout", "DEPENDENCY_TIMEOUT", "not_sent"),
    ]
    assert rows["guarded_read"]["outcome"] == "success"
    assert rows["pre_send_expired"]["upstream_state"] == "not_sent"
    assert rows["pre_send_expired"]["outcome"] == "not_executed"


def test_lookup_receipt_provides_integration_context_correlation_read_guard_and_run_budget():
    observed_lookup: dict[str, object] = {}
    receipt_http_headers: list[dict[str, str]] = []

    class Receipt:
        def classify(self, ctx, result):
            return WriteEvidence("completed", "return", business_reference=result["id"])

        async def lookup(self, subject, operation_id):
            client = current_resource("mes.http")
            observed_lookup["remaining_budget"] = client._runner.remaining_budget()
            meta = build_result_meta(
                sources=[ResultSource(code="MES", name="MES")],
                data_time=datetime(2026, 6, 1, 8, 0, tzinfo=UTC),
                source_ref=f"GET /receipts/{operation_id}",
            )
            observed_lookup["meta_request_id"] = meta.request_id

            # Write extensions must be blocked inside read-only lookup_receipt
            with pytest.raises(DirectCallError) as write_err:
                await client.post("/forbidden-write", extensions=write_request_extensions())
            observed_lookup["write_blocked"] = write_err.value.kind

            resp = await client.get(f"/receipts/{operation_id}")
            assert resp.status_code == 200
            return WriteEvidence(
                "completed",
                "lookup",
                value={"id": operation_id, "request_id": meta.request_id},
            )

        def restore(self, ctx, evidence):
            return evidence.value

    def register_resources(registry):
        policy = registry.execution.with_overrides(timeout_seconds=60.0)

        async def handler(request: httpx.Request) -> httpx.Response:
            if request.url.path == "/write-timeout":
                raise httpx.ReadTimeout("upstream read timeout")
            if request.url.path.startswith("/receipts/"):
                receipt_http_headers.append({
                    "run": request.headers.get("X-Agent-Run-ID", ""),
                    "inv": request.headers.get("X-Agent-Invocation-ID", ""),
                })
                return httpx.Response(200, json={"status": "completed"})
            return httpx.Response(200, json={"ok": True})

        registry.register(
            "mes.http",
            factory=lambda: HttpClient(
                "https://mes.internal",
                policy=policy,
                transport=httpx.MockTransport(handler),
                propagate_correlation=True,
                name="mes.http",
            ),
            required=True,
        )

    write_op = WriteOperation(
        identify=lambda ctx: OperationKey("ticket", ctx.arguments["ticket"]),
        describe=lambda ctx: Preview("submit", ctx.arguments["ticket"], {}, "submit workorder"),
        confirmation="confirm",
        receipt=Receipt(),
    )

    @direct_tool(resource="mes.http", operation=write_op, public_result=str)
    async def submit_ticket(client, /, ticket: str):
        await client.post("/write-timeout", json={"ticket": ticket}, extensions=write_request_extensions())
        return {"id": ticket}

    restored_values: list[object] = []

    def bind(run):
        async def saved(answer):
            restored_values.append(await run.call_direct(submit_ticket, ticket="T-9"))

        return RunHooks(after_saved=saved)

    business = replace(
        application,
        resources=register_resources,
        local_tools=(submit_ticket,),
        bind=bind,
    )
    with with_model(_finish, business=business, RUN_TIMEOUT_SECONDS="30") as client:
        rid = client.post("/api/runs", json={"input": "submit"}).json()["run_id"]
        cid = wait_confirmation(client, rid)["confirmation_id"]
        client.post(f"/api/runs/{rid}/confirmations/{cid}", json={"decision": "approve"}).raise_for_status()
        run = wait_run(client, rid)
        rows = audit_rows(client)

    assert run["status"] == "completed", run
    assert restored_values and isinstance(restored_values[0], dict)
    assert observed_lookup["write_blocked"] == "denied"
    # Policy timeout is 60s, but RUN_TIMEOUT_SECONDS=30 must shrink remaining_budget to <= 30s
    assert 0.0 < float(observed_lookup["remaining_budget"]) <= 30.0  # type: ignore[arg-type]

    write_row = [r for r in rows if r["tool_name"] == "submit_ticket"][0]
    receipt_row = [r for r in rows if r["tool_name"] == "lookup_receipt"][0]
    assert observed_lookup["meta_request_id"] == receipt_row["request_id"]
    assert receipt_row["request_id"] != write_row["request_id"]
    assert receipt_http_headers == [{"run": run["run_id"], "inv": receipt_row["invocation_id"]}]


@pytest.mark.parametrize(
    ("queue_max_size", "queue_timeout_ms"),
    [(0, 0), (1, 40)],
    ids=["concurrency_full", "queue_timeout"],
)
def test_confirmed_write_concurrency_full_and_queue_timeout_preserve_confirmation_and_unsent_state(
    queue_max_size: int,
    queue_timeout_ms: int,
):
    slot_held = asyncio.Event()
    slot_release = asyncio.Event()
    write_wire_hits: list[str] = []
    call_errors: list[tuple[str, str | None, str | None]] = []

    class _BlockingTransport(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
            if request.url.path == "/hold":
                slot_held.set()
                await slot_release.wait()
                return httpx.Response(200, json={"held": True})
            write_wire_hits.append(request.url.path)
            return httpx.Response(200, json={"id": "should-never-happen"})

    def register_resources(registry):
        tight_policy = registry.execution.with_overrides(
            http_max_concurrency=1,
            queue_max_size=queue_max_size,
            queue_timeout_ms=queue_timeout_ms,
        )
        registry.register(
            "mes.http",
            factory=lambda: HttpClient(
                "https://mes.internal",
                policy=tight_policy,
                transport=_BlockingTransport(),
                name="mes.http",
            ),
            required=True,
        )

    write_op = WriteOperation(
        identify=lambda ctx: OperationKey("ticket", ctx.arguments["ticket"]),
        describe=lambda ctx: Preview("submit", ctx.arguments["ticket"], {}, "submit workorder"),
        confirmation="confirm",
    )

    @direct_tool(resource="mes.http", operation=write_op, public_result=str)
    async def submit_ticket(client, /, ticket: str):
        await client.post("/submit", json={"ticket": ticket}, extensions=write_request_extensions())
        return {"id": ticket}

    def bind(run):
        async def saved(answer):
            holder_client = run.resource("mes.http")
            holder = asyncio.create_task(holder_client.get("/hold"))
            try:
                await slot_held.wait()
                with pytest.raises(DirectCallError) as exc_info:
                    await run.call_direct(submit_ticket, ticket="T-CONC")
                call_errors.append((exc_info.value.kind, exc_info.value.code, exc_info.value.execution_state))
            finally:
                slot_release.set()
                await holder

        return RunHooks(after_saved=saved)

    business = replace(
        application,
        resources=register_resources,
        local_tools=(submit_ticket,),
        bind=bind,
    )
    with with_model(_finish, business=business) as client:
        rid = client.post("/api/runs", json={"input": "submit"}).json()["run_id"]
        cid = wait_confirmation(client, rid)["confirmation_id"]
        client.post(f"/api/runs/{rid}/confirmations/{cid}", json={"decision": "approve"}).raise_for_status()
        run = wait_run(client, rid)
        audits = [r for r in audit_rows(client) if r["tool_name"] == "submit_ticket"]
        writes_rows = _table_rows(client, writes)
        confirmations_rows = _table_rows(client, confirmations)

    assert run["status"] == "completed", run
    assert call_errors == [("failed", "CONCURRENCY_EXCEEDED", "not_sent")]
    assert write_wire_hits == []
    assert len(audits) == 1
    assert audits[0]["dispatch"] == "not_sent"
    assert audits[0]["outcome"] == "not_executed"
    assert audits[0]["upstream_state"] == "not_sent"
    assert audits[0]["reason"] == "concurrency_exceeded"
    assert len(writes_rows) == 1
    assert writes_rows[0]["state"] == "unsent"
    assert len(confirmations_rows) == 1
    assert confirmations_rows[0]["consumed_at"] is None


def test_queued_http_request_rechecks_access_after_slot_acquired_and_blocks_revoked_user():
    slot_held = asyncio.Event()
    slot_release = asyncio.Event()
    wire_paths: list[str] = []
    queued_outcome: list[str] = []

    access = TestAccess()

    class _BlockingTransport(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
            wire_paths.append(request.url.path)
            if request.url.path == "/hold":
                slot_held.set()
                await slot_release.wait()
            return httpx.Response(200, json={"path": request.url.path})

    def register_resources(registry):
        policy = registry.execution.with_overrides(
            http_max_concurrency=1,
            queue_max_size=2,
            queue_timeout_ms=2000,
        )
        registry.register(
            "mes.http",
            factory=lambda: HttpClient(
                "https://mes.internal",
                policy=policy,
                transport=_BlockingTransport(),
                name="mes.http",
            ),
            required=True,
        )

    @direct_tool(resource="mes.http", operation=ReadOnly(), public_result=str)
    async def read_mes(client, /):
        resp = await client.get("/secret-read", extensions=read_request_extensions())
        return resp.json()

    def bind(run):
        async def saved(answer):
            holder_client = run.resource("mes.http")
            holder = asyncio.create_task(holder_client.get("/hold"))
            await slot_held.wait()

            async def call_queued():
                try:
                    await run.call_direct(read_mes)
                except BaseException as exc:
                    queued_outcome.append(type(exc).__name__)
                    raise

            queued_task = asyncio.create_task(call_queued())
            # Wait until queued_task has entered the HTTP concurrency queue
            for _ in range(50):
                if len(holder_client._runner._async_pool.waiters) == 1:
                    break
                await asyncio.sleep(0.01)
            assert len(holder_client._runner._async_pool.waiters) == 1

            # Revoke user's tool access while queued, then release the slot
            access.denied.add(("alice", "tool"))
            slot_release.set()
            await holder
            await queued_task

        return RunHooks(after_saved=saved)

    business = replace(
        application,
        access=access.policy,
        resources=register_resources,
        local_tools=(read_mes,),
        bind=bind,
    )
    with with_model(_finish, business=business, AGENT_AUTH_MODE="required") as client:
        client.headers.update(access.headers("alice"))
        run = _execute(client)
        audits = [r for r in audit_rows(client) if r["tool_name"] == "read_mes"]

    assert (run["status"], run["error_code"]) == ("failed", "access_revoked"), run
    assert queued_outcome == ["CancelledError"]
    assert wire_paths == ["/hold"]
    assert len(audits) == 1
    assert audits[0]["dispatch"] == "not_sent"
    assert audits[0]["outcome"] == "not_executed"
    assert audits[0]["reason"] == "denied"

