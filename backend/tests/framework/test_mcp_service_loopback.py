"""In-repo dual-instance loopback integration suite: Agent A (outbound) <-> Agent B (inbound /mcp)."""
from __future__ import annotations

import asyncio
import json
import logging
import re
import socket
import tempfile
import threading
import time
from contextlib import asynccontextmanager, contextmanager
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import httpx
import jwt
import pytest
import sqlalchemy as sa
from pydantic import BaseModel, ConfigDict
from sqlalchemy.ext.asyncio import create_async_engine

from app.bootstrap import application, create_app
from app.extensions import (
    AccessPolicy,
    BusinessError,
    CapabilityUnavailableError,
    DependencyError,
    DependencyErrorCode,
    ExposedMCPTool,
    HttpClient,
    Login,
    MCPAccessContext,
    MCPAccessDecision,
    MCPPrincipal,
    OperationConflictError,
    OperationKey,
    OperationNotExecuted,
    OperationReceipt,
    Permit,
    Preview,
    Principal,
    PublicErrorCode,
    ReadOnly,
    ResourceRegistry,
    ResultMeta,
    ResultSource,
    RunHooks,
    SubjectKind,
    ToolAdapterSet,
    UpstreamExecutionState,
    WriteOperation,
    build_result_meta,
    current_mcp_access_context,
    direct_tool,
    read_request_extensions,
    tool_policy,
    write_request_extensions,
)
from app.framework.agentscope.schema import sdk_schema
from app.framework.config.settings import service_identity
from app.framework.db.schema import audits, writes
from app.framework.db.sqlite import sqlite_database
from app.framework.mcp_service.credentials import arguments_digest
from app.framework.tools.mcp_transport import MCPTransport, ToolCallError, record_receipt
from app.framework.tools.nacos import Endpoint
from app.serve import AgentServer
from support.runs import model_environment, model_stream, wait_confirmation, wait_run, with_model
from support.tool_audit import audit_rows

SECRET = "loopback-shared-secret-0123456789abcdef"
BEARER = "loopback-bearer-token-0123456789abcdef"
SERVICE_NAME = "equipment-provider"


class AlarmView(BaseModel):
    model_config = ConfigDict(extra="forbid")
    alarm_id: str
    site: str
    status: str
    result_meta: ResultMeta


class AckView(BaseModel):
    model_config = ConfigDict(extra="forbid")
    alarm_id: str
    status: str
    business_reference: str
    result_meta: ResultMeta


class ProbeView(BaseModel):
    model_config = ConfigDict(extra="forbid")
    payload: str
    result_meta: ResultMeta


class _MockDeviceState:
    """In-memory idempotent upstream device + receipt ledger for Provider Instance B."""

    def __init__(self) -> None:
        self.writes: list[dict[str, Any]] = []
        self.fingerprints: dict[tuple[str, SubjectKind, str, str], tuple[str, str]] = {}
        self.receipts: dict[tuple[str, SubjectKind, str, str], OperationReceipt] = {}

    def record_write(
        self,
        *,
        principal: MCPPrincipal,
        operation_id: str,
        tool_name: str,
        args_digest: str,
        alarm_id: str,
        ref_prefix: str = "ACK",
    ) -> str:
        owner_key = (principal.application_id, principal.subject_kind, principal.subject_id, operation_id)
        existing = self.fingerprints.get(owner_key)
        if existing is not None:
            if existing != (tool_name, args_digest):
                raise OperationConflictError("operation_id reused with different arguments", business_code="OP_CONFLICT")
            existing_receipt = self.receipts[owner_key]
            return existing_receipt.business_reference or f"{ref_prefix}-{alarm_id}"
        self.fingerprints[owner_key] = (tool_name, args_digest)
        ref = f"{ref_prefix}-{alarm_id}-{len(self.writes) + 1}"
        self.writes.append(
            {
                "alarm_id": alarm_id,
                "operation_id": operation_id,
                "subject": principal.subject_id,
                "app": principal.application_id,
                "tool": tool_name,
                "reference": ref,
            }
        )
        self.receipts[owner_key] = OperationReceipt(
            operation_id=operation_id,
            execution_state=UpstreamExecutionState.COMPLETED,
            recorded_at=datetime(2026, 12, 25, 10, 30, tzinfo=UTC),
            public_message=f"{ref_prefix} completed",
            business_reference=ref,
        )
        return ref


def _make_provider_business(device: _MockDeviceState):
    """Build Provider Instance B BusinessApp exposing read, confirm-write, low-risk write, error probe, and auto receipt."""
    source = ResultSource(code="mes", name="MES")

    def register_resources(registry: ResourceRegistry) -> None:
        def handler(req: httpx.Request) -> httpx.Response:
            parts = req.url.path.strip("/").split("/")
            alarm_id = parts[1] if len(parts) >= 2 else "unknown"
            if req.method == "GET":
                return httpx.Response(200, json={"alarm_id": alarm_id, "site": "FAB1", "status": "open"})
            return httpx.Response(200, json={"alarm_id": alarm_id, "status": "acked"})

        registry.register(
            "equipment.http",
            factory=lambda: HttpClient(
                "http://mes.invalid",
                policy=registry.execution,
                name="equipment.http",
                transport=httpx.MockTransport(handler),
            ),
            required=True,
        )

    def authorize_alarm(ctx: MCPAccessContext) -> MCPAccessDecision:
        if ctx.principal.subject_id == "bob":
            return MCPAccessDecision(allowed=False, business_code="SITE_FORBIDDEN")
        return MCPAccessDecision(allowed=True, result_scope={"site": "FAB1"})

    @direct_tool(resource="equipment.http", operation=ReadOnly())
    async def get_alarm(client: HttpClient, /, alarm_id: str) -> AlarmView:
        """Read one alarm from managed equipment HTTP resource."""
        resp = await client.get(f"/alarms/{alarm_id}", extensions=read_request_extensions())
        data = resp.json()
        return AlarmView(
            alarm_id=data["alarm_id"],
            site=data["site"],
            status=data["status"],
            result_meta=build_result_meta(sources=[source], data_time=datetime(2026, 12, 25, 10, 0, tzinfo=UTC)),
        )

    ack_op = WriteOperation(
        identify=lambda ctx: OperationKey("alarm.ack", str(ctx.arguments["alarm_id"])),
        describe=lambda ctx: Preview("确认报警", str(ctx.arguments["alarm_id"]), {}, "更新设备报警状态"),
    )

    @direct_tool(resource="equipment.http", operation=ack_op)
    async def acknowledge_alarm(
        client: HttpClient,
        /,
        alarm_id: str,
        note: str | None = None,
        simulate_loss: bool = False,
    ) -> AckView:
        """Acknowledge an equipment alarm (confirm-mode write)."""
        ctx = current_mcp_access_context()
        assert ctx is not None and ctx.operation_id is not None and ctx.args_digest is not None
        # Check idempotency / fingerprint conflict before dispatching write.
        owner_key = (ctx.principal.application_id, ctx.principal.subject_kind, ctx.principal.subject_id, ctx.operation_id)
        existing = device.fingerprints.get(owner_key)
        if existing is not None and existing != (ctx.tool_name, ctx.args_digest):
            raise OperationConflictError("operation_id fingerprint conflict", business_code="OP_CONFLICT")
        resp = await client.post(
            f"/alarms/{alarm_id}/ack",
            json={"note": note},
            headers={"Idempotency-Key": ctx.operation_id},
            extensions=write_request_extensions(),
        )
        data = resp.json()
        ref = device.record_write(
            principal=ctx.principal,
            operation_id=ctx.operation_id,
            tool_name=ctx.tool_name,
            args_digest=ctx.args_digest,
            alarm_id=alarm_id,
            ref_prefix="ACK",
        )
        if simulate_loss:
            raise DependencyError(
                DependencyErrorCode.DEPENDENCY_TIMEOUT,
                UpstreamExecutionState.UNKNOWN,
                "写入后响应丢失，执行结果未知。",
            )
        return AckView(
            alarm_id=data["alarm_id"],
            status=data["status"],
            business_reference=ref,
            result_meta=build_result_meta(sources=[source], data_time=datetime(2026, 12, 25, 10, 30, tzinfo=UTC)),
        )

    tag_op = WriteOperation(
        identify=lambda ctx: OperationKey("alarm.tag", str(ctx.arguments["alarm_id"])),
        confirmation="direct",
        low_risk=True,
    )

    @direct_tool(resource="equipment.http", operation=tag_op)
    async def tag_alarm(client: HttpClient, /, alarm_id: str, tag: str = "checked") -> AckView:
        """Tag an equipment alarm (low-risk direct write without confirmation)."""
        ctx = current_mcp_access_context()
        assert ctx is not None and ctx.operation_id is not None and ctx.args_digest is not None
        await client.post(
            f"/alarms/{alarm_id}/tag",
            json={"tag": tag},
            headers={"Idempotency-Key": ctx.operation_id},
            extensions=write_request_extensions(),
        )
        ref = device.record_write(
            principal=ctx.principal,
            operation_id=ctx.operation_id,
            tool_name=ctx.tool_name,
            args_digest=ctx.args_digest,
            alarm_id=alarm_id,
            ref_prefix="TAG",
        )
        return AckView(
            alarm_id=alarm_id,
            status=f"tagged:{tag}",
            business_reference=ref,
            result_meta=build_result_meta(sources=[source], data_time=datetime(2026, 12, 25, 10, 31, tzinfo=UTC)),
        )

    @tool_policy(ReadOnly())
    async def probe_error(case: str) -> ProbeView:
        """Trigger deterministic error classes for end-to-end 15-code mapping verification."""
        if case == "limit":
            raise DependencyError(DependencyErrorCode.QUERY_LIMIT_EXCEEDED, UpstreamExecutionState.NOT_SENT, "超出查询限制")
        if case == "concurrency":
            raise DependencyError(DependencyErrorCode.CONCURRENCY_EXCEEDED, UpstreamExecutionState.NOT_SENT, "并发繁忙")
        if case == "timeout":
            raise DependencyError(DependencyErrorCode.DEPENDENCY_TIMEOUT, UpstreamExecutionState.UNKNOWN, "依赖超时")
        if case == "unavailable":
            raise CapabilityUnavailableError("mes", public_message="依赖暂不可用")
        if case == "rejected":
            raise DependencyError(DependencyErrorCode.DEPENDENCY_REJECTED, UpstreamExecutionState.REJECTED, "上游拒绝")
        if case == "invalid_response":
            raise DependencyError(
                DependencyErrorCode.DEPENDENCY_INVALID_RESPONSE, UpstreamExecutionState.UNKNOWN, "上游响应非法"
            )
        if case == "business":
            raise BusinessError(
                business_code="ALARM_CLOSED",
                public_message="报警已关闭",
                execution_state=UpstreamExecutionState.REJECTED,
            )
        if case == "internal":
            raise RuntimeError("unexpected-internal-boom")
        if case == "too_large":
            return ProbeView(
                payload="X" * 2000,
                result_meta=build_result_meta(sources=[source], data_time=datetime(2026, 12, 25, 10, 0, tzinfo=UTC)),
            )
        return ProbeView(
            payload="ok",
            result_meta=build_result_meta(sources=[source], data_time=datetime(2026, 12, 25, 10, 0, tzinfo=UTC)),
        )

    class DeviceReceiptProvider:
        def __init__(self) -> None:
            self.source = source

        def authorize(self, context: MCPAccessContext) -> MCPAccessDecision:
            return MCPAccessDecision(allowed=True)

        async def lookup(self, operation_id: str, *, principal: MCPPrincipal) -> OperationReceipt | None:
            return device.receipts.get((principal.application_id, principal.subject_kind, principal.subject_id, operation_id))

    async def provider_resolve(request):
        return None

    async def provider_decide(login, target):
        return Permit()

    return replace(
        application,
        access=AccessPolicy(resolve=provider_resolve, decide=provider_decide),
        resources=register_resources,
        exposed_mcp_tools=(
            ExposedMCPTool(get_alarm, required_scopes=("equipment.read",), authorize=authorize_alarm),
            ExposedMCPTool(acknowledge_alarm, required_scopes=("equipment.write",), authorize=authorize_alarm),
            ExposedMCPTool(tag_alarm, required_scopes=("equipment.write",), authorize=authorize_alarm),
            ExposedMCPTool(probe_error, authorize=lambda ctx: MCPAccessDecision(allowed=True), max_output_bytes=512),
        ),
        mcp_receipt_provider=DeviceReceiptProvider(),
    )


class _BackgroundProvider:
    """Run Provider Instance B on a dedicated thread/event-loop so Instance A talks over real HTTP."""

    def __init__(self, business, db_factory) -> None:
        self._business = business
        self._db_factory = db_factory
        self._ready = threading.Event()
        self._error: BaseException | None = None
        self.app: Any = None
        self.port: int = 0
        self._loop: asyncio.AbstractEventLoop | None = None
        self._server: AgentServer | None = None
        self._thread: threading.Thread | None = None

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}/mcp"

    @property
    def origin(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def start(self) -> None:
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.bind(("127.0.0.1", 0))
        sock.listen(64)
        self.port = sock.getsockname()[1]

        def _runner() -> None:
            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)
            self._loop = loop

            async def _serve() -> None:
                try:
                    self.app = create_app(business=self._business, database=self._db_factory)
                    server = AgentServer(self.app, host="127.0.0.1", port=self.port)
                    self._server = server

                    async def _signal_when_started() -> None:
                        while not server.started:
                            await asyncio.sleep(0.01)
                        self._ready.set()

                    watcher = asyncio.create_task(_signal_when_started())
                    try:
                        await server.serve(sockets=[sock])
                    finally:
                        watcher.cancel()
                        sock.close()
                except BaseException as exc:
                    self._error = exc
                    self._ready.set()

            try:
                loop.run_until_complete(_serve())
            finally:
                loop.close()

        self._thread = threading.Thread(target=_runner, daemon=True)
        self._thread.start()
        assert self._ready.wait(timeout=15.0), "Provider Instance B failed to start"
        if self._error is not None:
            raise self._error

    def stop(self) -> None:
        if self._server is not None and self._loop is not None and not self._loop.is_closed():
            def _trigger() -> None:
                assert self._server is not None
                self._server.should_exit = True

            self._loop.call_soon_threadsafe(_trigger)
        if self._thread is not None:
            self._thread.join(timeout=15.0)

    def audit_rows(self, db_path: Path) -> list[dict[str, Any]]:
        engine = sa.create_engine(f"sqlite:///{db_path.as_posix()}")
        try:
            with engine.connect() as conn:
                rows = conn.execute(
                    sa.text("SELECT * FROM log_tool_audit ORDER BY id ASC")
                ).mappings().all()
                return [dict(r) for r in rows]
        finally:
            engine.dispose()

    def write_operation_count(self, db_path: Path) -> int:
        engine = sa.create_engine(f"sqlite:///{db_path.as_posix()}")
        try:
            with engine.connect() as conn:
                return int(conn.execute(sa.text("SELECT count(*) FROM t_write_operation")).scalar_one())
        finally:
            engine.dispose()


@contextmanager
def _start_provider(device: _MockDeviceState, db_path: Path):
    @asynccontextmanager
    async def db_factory():
        async with sqlite_database(sdk_schema().metadata, db_path) as pair:
            yield pair

    env = {
        "APP_ENV": "local",
        "AGENT_MCP_SERVICE_ENABLED": "true",
        "AGENT_MCP_SERVICE_NAME": SERVICE_NAME,
        "AGENT_MCP_CONTRACT_VERSION": "1.0.0",
        "AGENT_MCP_BEARER_TOKEN": BEARER,
        "AGENT_MCP_DELEGATION_SECRET": SECRET,
        "AGENT_MCP_ALLOWED_ISSUERS": "agent-service-template",
        "AGENT_MCP_ALLOWED_HOSTS": "127.0.0.1,127.0.0.1:*,localhost,localhost:*",
    }
    business = _make_provider_business(device)
    with model_environment(None, **env):
        provider = _BackgroundProvider(business, db_factory)
        provider.start()
        try:
            yield provider
        finally:
            provider.stop()


def _sign_delegation(
    *,
    subject: str,
    app_id: str,
    scopes: list[str] | None = None,
    secret: str = SECRET,
    aud: str = SERVICE_NAME,
    iss: str = "agent-service-template",
) -> str:
    now = int(time.time())
    return jwt.encode(
        {
            "typ": "delegation",
            "iss": iss,
            "aud": aud,
            "sub": subject,
            "sub_type": "user",
            "app": app_id,
            "scopes": list(scopes or ()),
            "iat": now - 5,
            "exp": now + 120,
        },
        secret,
        algorithm="HS256",
    )


def test_dual_instance_loopback_permissions_writes_receipts_reconciliation_and_audit(caplog):
    """Full dual-instance loopback: Instance A (outbound RunTools) <-> Instance B (inbound /mcp)."""
    device = _MockDeviceState()
    with tempfile.TemporaryDirectory() as tmpdir:
        tmp = Path(tmpdir)
        provider_db = tmp / "provider_b.sqlite3"
        static_file = tmp / "static-mcp.json"

        with caplog.at_level(logging.INFO), _start_provider(device, provider_db) as provider_b:
            static_file.write_text(
                json.dumps(
                    {
                        SERVICE_NAME: {
                            "url": provider_b.url,
                            "transport": "streamable_http",
                            "tools": [
                                "get_alarm",
                                "acknowledge_alarm",
                                "tag_alarm",
                                "probe_error",
                                "get_operation_receipt",
                            ],
                            "modelTools": ["get_alarm"],
                            "policies": {
                                "get_alarm": {"operation": "read"},
                                "probe_error": {"operation": "read"},
                                "get_operation_receipt": {"operation": "read"},
                                "acknowledge_alarm": {
                                    "operation": "ack",
                                    "writeContract": "mcp-05",
                                    "audience": SERVICE_NAME,
                                    "receiptTool": "get_operation_receipt",
                                },
                                "tag_alarm": {
                                    "operation": "tag",
                                    "writeContract": "mcp-05",
                                    "audience": SERVICE_NAME,
                                    "receiptTool": "get_operation_receipt",
                                },
                            },
                            "headersFromEnv": {"Authorization": "MCP_SERVICE_AUTH_VALUE"},
                            "credentialOrigin": provider_b.origin,
                        }
                    }
                ),
                encoding="utf-8",
            )

            scenario_state: dict[str, Any] = {
                "action": None,
                "results": {},
                "errors": {},
                "tokens": set(),
            }

            async def consumer_resolve(request):
                auth = request.headers.get("Authorization", "")
                if auth == "Bearer tok-alice":
                    return Login(principal=Principal(user_id="alice"))
                if auth == "Bearer tok-bob":
                    return Login(principal=Principal(user_id="bob"))
                return None

            async def consumer_decide(login, target):
                if target.kind != "tool":
                    return Permit()
                # Match Consumer Instance A's real owner app_id derived by service_identity().
                app_id = service_identity()[1]
                tok = _sign_delegation(
                    subject=login.principal.user_id,
                    app_id=app_id,
                    scopes=["equipment.read", "equipment.write"],
                )
                scenario_state["tokens"].add(tok)
                return Permit(scope_ref="loopback", delegation=tok)

            ack_policy = WriteOperation(
                identify=lambda ctx: OperationKey("alarm.ack", str(ctx.arguments["alarm_id"])),
                describe=lambda ctx: Preview("确认报警", str(ctx.arguments["alarm_id"]), {}, "更新报警状态"),
            )
            tag_policy = WriteOperation(
                identify=lambda ctx: OperationKey("alarm.tag", str(ctx.arguments["alarm_id"])),
                confirmation="direct",
                low_risk=True,
            )

            def consumer_bind(run):
                async def after_result(_result):
                    action = scenario_state["action"]
                    try:
                        if action == "read":
                            res = await run.call_mcp(SERVICE_NAME, "get_alarm", {"alarm_id": "ALM-1"})
                            scenario_state["results"][run.run_id] = res
                        elif action == "ack_approve":
                            res = await run.call_mcp(SERVICE_NAME, "acknowledge_alarm", {"alarm_id": "ALM-10"})
                            scenario_state["results"][run.run_id] = res
                        elif action == "ack_reject":
                            res = await run.call_mcp(SERVICE_NAME, "acknowledge_alarm", {"alarm_id": "ALM-11"})
                            scenario_state["results"][run.run_id] = res
                        elif action == "ack_lost":
                            res = await run.call_mcp(
                                SERVICE_NAME,
                                "acknowledge_alarm",
                                {"alarm_id": "ALM-LOST", "simulate_loss": True},
                            )
                            scenario_state["results"][run.run_id] = res
                        elif action == "tag_direct":
                            res = await run.call_mcp(
                                SERVICE_NAME,
                                "tag_alarm",
                                {"alarm_id": "ALM-LOW", "tag": "triage"},
                            )
                            scenario_state["results"][run.run_id] = res
                        elif action == "cross_receipt":
                            res = await run.call_mcp(
                                SERVICE_NAME,
                                "get_operation_receipt",
                                {"operation_id": scenario_state["target_op_id"]},
                            )
                            scenario_state["results"][run.run_id] = res
                    except (ToolCallError, OperationNotExecuted) as exc:
                        scenario_state["errors"][run.run_id] = exc

                return RunHooks(after_result=after_result)

            consumer_business = replace(
                application,
                access=AccessPolicy(resolve=consumer_resolve, decide=consumer_decide),
                tool_adapters=(
                    ToolAdapterSet(operations={"read": ReadOnly(), "ack": ack_policy, "tag": tag_policy}),
                ),
                bind=consumer_bind,
            )

            with with_model(
                lambda request: model_stream({"content": "ok"}, "stop"),
                business=consumer_business,
                AGENT_MCP_SERVICE_ENABLED="false",
                AGENT_STATIC_MCP_FILE=str(static_file),
                AGENT_AUTH_MODE="required",
                MCP_DELEGATION_SECRET=SECRET,
                MCP_SERVICE_AUTH_VALUE=f"Bearer {BEARER}",
            ) as client_a:
                # 1. Interleaved two-user read permissions (alice allowed, bob denied by Provider B).
                scenario_state["action"] = "read"
                client_a.headers["Authorization"] = "Bearer tok-alice"
                rid_alice_read = client_a.post("/api/runs", json={"input": "read"}).json()["run_id"]
                assert wait_run(client_a, rid_alice_read)["status"] == "completed"
                alice_res = scenario_state["results"][rid_alice_read]
                assert alice_res.is_error is False
                assert alice_res.structured_content["alarm_id"] == "ALM-1"

                client_a.headers["Authorization"] = "Bearer tok-bob"
                rid_bob_read = client_a.post("/api/runs", json={"input": "read"}).json()["run_id"]
                assert wait_run(client_a, rid_bob_read)["status"] == "completed"
                assert isinstance(scenario_state["errors"][rid_bob_read], ToolCallError)
                bob_a_row = next(r for r in audit_rows(client_a) if r["run_no"] == rid_bob_read)
                assert bob_a_row["reason"] == "mcp_access_denied"
                assert bob_a_row["upstream_state"] == "not_sent"

                # 2. Confirm-mode write APPROVED -> StandardSigner signs app/confirmation -> Provider B consumes JTI and writes once.
                client_a.headers["Authorization"] = "Bearer tok-alice"
                scenario_state["action"] = "ack_approve"
                rid_ack = client_a.post("/api/runs", json={"input": "ack"}).json()["run_id"]
                cid_ack = wait_confirmation(client_a, rid_ack)["confirmation_id"]
                client_a.post(
                    f"/api/runs/{rid_ack}/confirmations/{cid_ack}",
                    json={"decision": "approve"},
                ).raise_for_status()
                run_ack = wait_run(client_a, rid_ack)
                assert run_ack["status"] == "completed"
                assert run_ack["confirmations"][0]["resolution"] == "approved"
                assert run_ack["confirmations"][0]["execution"] == "completed"
                ack_a_row = next(r for r in audit_rows(client_a) if r["run_no"] == rid_ack and r["tool_name"] == "acknowledge_alarm")
                assert ack_a_row["operation_id"]
                assert ack_a_row["request_id"]
                assert ack_a_row["upstream_state"] == "completed"
                assert len(device.writes) == 1
                assert device.writes[0]["alarm_id"] == "ALM-10"
                assert device.writes[0]["operation_id"] == ack_a_row["operation_id"]

                # 3. Confirm-mode write REJECTED -> never sent to Provider B, zero additional upstream writes.
                scenario_state["action"] = "ack_reject"
                rid_rej = client_a.post("/api/runs", json={"input": "rej"}).json()["run_id"]
                cid_rej = wait_confirmation(client_a, rid_rej)["confirmation_id"]
                client_a.post(
                    f"/api/runs/{rid_rej}/confirmations/{cid_rej}",
                    json={"decision": "reject"},
                ).raise_for_status()
                run_rej = wait_run(client_a, rid_rej)
                assert run_rej["status"] == "completed"
                assert run_rej["confirmations"][0]["resolution"] == "rejected"
                assert run_rej["confirmations"][0]["execution"] == "not_sent"
                assert len(device.writes) == 1

                # 4. Low-risk direct write -> sends app/operation_id WITHOUT app/confirmation -> succeeds!
                scenario_state["action"] = "tag_direct"
                rid_tag = client_a.post("/api/runs", json={"input": "tag"}).json()["run_id"]
                run_tag = wait_run(client_a, rid_tag)
                assert run_tag["status"] == "completed"
                assert run_tag["confirmations"] == []
                tag_res = scenario_state["results"][rid_tag]
                assert tag_res.is_error is False
                assert tag_res.structured_content["status"] == "tagged:triage"
                assert len(device.writes) == 2

                # 5. Simulated response loss after upstream write -> Instance A automatically calls get_operation_receipt and recovers!
                scenario_state["action"] = "ack_lost"
                rid_lost = client_a.post("/api/runs", json={"input": "lost"}).json()["run_id"]
                cid_lost = wait_confirmation(client_a, rid_lost)["confirmation_id"]
                client_a.post(
                    f"/api/runs/{rid_lost}/confirmations/{cid_lost}",
                    json={"decision": "approve"},
                ).raise_for_status()
                run_lost = wait_run(client_a, rid_lost)
                assert run_lost["status"] == "completed"
                assert run_lost["confirmations"][0]["execution"] == "completed"
                assert len(device.writes) == 3
                lost_rows = [r for r in audit_rows(client_a) if r["run_no"] == rid_lost]
                lost_write_row = next(r for r in lost_rows if r["tool_name"] == "acknowledge_alarm")
                lost_receipt_row = next(r for r in lost_rows if r["tool_name"] == "get_operation_receipt")
                assert lost_receipt_row["operation_id"] == lost_write_row["operation_id"]
                assert lost_receipt_row["related_invocation_id"] == lost_write_row["invocation_id"]
                assert lost_receipt_row["outcome"] == "success"
                assert lost_receipt_row["upstream_state"] == "completed"

                # Retrying the lost run restores via receipt without re-dispatching the write!
                rid_retry = client_a.post(f"/api/runs/{rid_lost}/retry").json()["run_id"]
                run_retry = wait_run(client_a, rid_retry)
                assert run_retry["status"] == "completed"
                assert len(device.writes) == 3

                # 6. Cross-user receipt isolation: bob querying alice's operation_id gets found=False, receipt=None.
                client_a.headers["Authorization"] = "Bearer tok-bob"
                scenario_state["action"] = "cross_receipt"
                scenario_state["target_op_id"] = ack_a_row["operation_id"]
                rid_cross = client_a.post("/api/runs", json={"input": "cross"}).json()["run_id"]
                assert wait_run(client_a, rid_cross)["status"] == "completed"
                cross_res = scenario_state["results"][rid_cross]
                assert cross_res.is_error is False
                assert cross_res.structured_content["found"] is False
                assert cross_res.structured_content["receipt"] is None

                a_audits = audit_rows(client_a)

            # 7. Dual-side log_tool_audit reconciliation & zero t_write_operation on Provider B & zero JWT leaks.
            b_audits = provider_b.audit_rows(provider_db)
            assert provider_b.write_operation_count(provider_db) == 0

            b_by_related = {row["related_invocation_id"]: row for row in b_audits if row["related_invocation_id"]}
            dispatched_a = [row for row in a_audits if row["dispatch"] == "dispatched"]
            assert len(dispatched_a) >= 6
            for a_row in dispatched_a:
                b_row = b_by_related.get(a_row["invocation_id"])
                assert b_row is not None, f"Missing Provider B audit for {a_row['tool_name']} ({a_row['invocation_id']})"
                assert b_row["source"] == "mcp_inbound"
                assert b_row["run_no"] == a_row["run_no"]
                assert b_row["tool_name"] == a_row["tool_name"]
                if a_row["request_id"]:
                    assert b_row["request_id"] == a_row["request_id"]
                if a_row["operation_id"]:
                    assert b_row["operation_id"] == a_row["operation_id"]

            # Ensure zero JWT or Bearer token leaked into audit rows or logs.
            combined_material = str(a_audits) + str(b_audits) + caplog.text
            assert not re.search(r"eyJ[\w-]+\.eyJ[\w-]+\.[\w-]+", combined_material)
            assert BEARER not in combined_material
            assert SECRET not in combined_material


def test_dual_instance_loopback_all_15_error_codes_conflict_tamper_and_shared_db_replay():
    """Verify all 15 PublicErrorCode values map through real /mcp -> MCPTransport -> record_receipt,
    plus tampered args, OperationConflictError, and shared-DB two-provider-instance JTI replay."""

    class _Inv:
        def __init__(self) -> None:
            self.status: str | None = None
            self.reason: str | None = None
            self.upstream_state: str | None = None
            self.request_id: str | None = None

        def record(self, status: str, *, reason: str | None = None) -> None:
            self.status = status
            self.reason = reason

    device = _MockDeviceState()

    async def scenario():
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            shared_db = tmp / "shared_provider.sqlite3"
            env = {
                "APP_ENV": "local",
                "AGENT_MCP_SERVICE_ENABLED": "true",
                "AGENT_MCP_SERVICE_NAME": SERVICE_NAME,
                "AGENT_MCP_CONTRACT_VERSION": "1.0.0",
                "AGENT_MCP_BEARER_TOKEN": BEARER,
                "AGENT_MCP_DELEGATION_SECRET": SECRET,
                "AGENT_MCP_ALLOWED_ISSUERS": "agent-service-template",
                "AGENT_MCP_ALLOWED_HOSTS": "127.0.0.1,127.0.0.1:*,localhost,localhost:*",
            }
            with model_environment(None, **env):
                async with sqlite_database(sdk_schema().metadata, shared_db) as (engine1, url):
                    engine2 = create_async_engine(
                        url,
                        connect_args={"timeout": 5},
                        execution_options={"schema_translate_map": {"agent_app": None}},
                    )
                    try:
                        @asynccontextmanager
                        async def db1():
                            yield engine1, url

                        @asynccontextmanager
                        async def db2():
                            yield engine2, url

                        app_b1 = create_app(business=_make_provider_business(device), database=db1)
                        app_b2 = create_app(business=_make_provider_business(device), database=db2)

                        sock1 = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                        sock1.bind(("127.0.0.1", 0))
                        sock1.listen(64)
                        port1 = sock1.getsockname()[1]
                        srv1 = AgentServer(app_b1, host="127.0.0.1", port=port1)

                        sock2 = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                        sock2.bind(("127.0.0.1", 0))
                        sock2.listen(64)
                        port2 = sock2.getsockname()[1]
                        srv2 = AgentServer(app_b2, host="127.0.0.1", port=port2)

                        async def _serve(srv, sock):
                            try:
                                await srv.serve(sockets=[sock])
                            finally:
                                sock.close()

                        task1 = asyncio.create_task(_serve(srv1, sock1))
                        while not srv1.started:
                            await asyncio.sleep(0.01)
                        task2 = asyncio.create_task(_serve(srv2, sock2))
                        while not srv2.started:
                            await asyncio.sleep(0.01)

                        transport = MCPTransport()
                        try:
                            # Discover live schemas from Provider B1 to construct real outbound Endpoints.
                            raw_ep1 = Endpoint(
                                url=f"http://127.0.0.1:{port1}/mcp",
                                transport="streamable_http",
                                headers={"Authorization": f"Bearer {BEARER}"},
                                schemas={},
                            )
                            live_tools = await transport.list_tools(raw_ep1)
                            schemas = {t.name: dict(t.input_schema) for t in live_tools}
                            assert "get_operation_receipt" in schemas

                            ep1 = Endpoint(
                                url=f"http://127.0.0.1:{port1}/mcp",
                                transport="streamable_http",
                                headers={"Authorization": f"Bearer {BEARER}"},
                                schemas=schemas,
                            )
                            ep2 = Endpoint(
                                url=f"http://127.0.0.1:{port2}/mcp",
                                transport="streamable_http",
                                headers={"Authorization": f"Bearer {BEARER}"},
                                schemas=schemas,
                            )

                            alice_del = _sign_delegation(
                                subject="alice",
                                app_id="caller-a",
                                scopes=["equipment.read", "equipment.write"],
                            )
                            bob_del = _sign_delegation(
                                subject="bob",
                                app_id="caller-a",
                                scopes=["equipment.read", "equipment.write"],
                            )
                            bad_del = _sign_delegation(
                                subject="alice",
                                app_id="caller-a",
                                scopes=["equipment.read"],
                                secret="wrong-secret-0123456789abcdefghij",
                            )

                            def make_conf(op_id: str, args: dict[str, Any], *, jti: str | None = None) -> str:
                                now = int(time.time())
                                return jwt.encode(
                                    {
                                        "typ": "confirmation",
                                        "iss": "agent-service-template",
                                        "aud": SERVICE_NAME,
                                        "sub": "alice",
                                        "app": "caller-a",
                                        "tool": "acknowledge_alarm",
                                        "operation_id": op_id,
                                        "args_digest": arguments_digest(args),
                                        "jti": jti or uuid4().hex,
                                        "decision": "approved",
                                        "iat": now - 5,
                                        "exp": now + 120,
                                    },
                                    SECRET,
                                    algorithm="HS256",
                                )

                            async def call_and_record(ep: Endpoint, tool_name: str, args: dict[str, Any], meta: dict[str, Any]):
                                async def _before_send():
                                    return meta

                                inv = _Inv()

                                def _received(res):
                                    record_receipt(inv, res, "result_meta")

                                result = await transport.call(
                                    ep,
                                    tool_name,
                                    args,
                                    before_send=_before_send,
                                    received=_received,
                                )
                                return result, inv

                            # Seed one successful write on B1 to prepare conflict & shared-DB replay checks.
                            seed_args = {"alarm_id": "ALM-SEED"}
                            seed_conf = make_conf("op-seed-1", seed_args)
                            res_seed, inv_seed = await call_and_record(
                                ep1,
                                "acknowledge_alarm",
                                seed_args,
                                {"app/delegation": alice_del, "app/operation_id": "op-seed-1", "app/confirmation": seed_conf},
                            )
                            assert res_seed.is_error is False
                            assert inv_seed.status == "success"
                            assert inv_seed.request_id == res_seed.structured_content["result_meta"]["request_id"]

                            # Shared-DB replay on B2 with the EXACT same confirmation JWT -> CONFIRMATION_INVALID / not_sent!
                            res_b2_replay, inv_b2_replay = await call_and_record(
                                ep2,
                                "acknowledge_alarm",
                                seed_args,
                                {"app/delegation": alice_del, "app/operation_id": "op-seed-1", "app/confirmation": seed_conf},
                            )
                            assert res_b2_replay.is_error is True
                            assert inv_b2_replay.reason == "mcp_confirmation_invalid"
                            assert inv_b2_replay.upstream_state == "not_sent"

                            # Exercise ALL 15 PublicErrorCode mappings end-to-end through record_receipt!
                            tampered_conf = make_conf("op-tamper-1", {"alarm_id": "ALM-ORIG"})
                            conflict_args = {"alarm_id": "ALM-DIFFERENT"}
                            conflict_conf = make_conf("op-seed-1", conflict_args)

                            cases: list[tuple[PublicErrorCode, str, dict[str, Any], dict[str, Any], str]] = [
                                (PublicErrorCode.UNAUTHENTICATED, "get_alarm", {"alarm_id": "A1"}, {"app/delegation": bad_del}, "not_sent"),
                                (PublicErrorCode.ACCESS_DENIED, "get_alarm", {"alarm_id": "A1"}, {"app/delegation": bob_del}, "not_sent"),
                                (PublicErrorCode.INVALID_ARGUMENT, "acknowledge_alarm", {"alarm_id": "A1"}, {"app/delegation": alice_del}, "not_sent"),
                                (
                                    PublicErrorCode.CONFIRMATION_REQUIRED,
                                    "acknowledge_alarm",
                                    {"alarm_id": "A1"},
                                    {"app/delegation": alice_del, "app/operation_id": "op-need-conf"},
                                    "not_sent",
                                ),
                                (
                                    PublicErrorCode.CONFIRMATION_INVALID,
                                    "acknowledge_alarm",
                                    {"alarm_id": "ALM-TAMPERED"},
                                    {"app/delegation": alice_del, "app/operation_id": "op-tamper-1", "app/confirmation": tampered_conf},
                                    "not_sent",
                                ),
                                (
                                    PublicErrorCode.OPERATION_CONFLICT,
                                    "acknowledge_alarm",
                                    conflict_args,
                                    {"app/delegation": alice_del, "app/operation_id": "op-seed-1", "app/confirmation": conflict_conf},
                                    "not_sent",
                                ),
                                (PublicErrorCode.LIMIT_EXCEEDED, "probe_error", {"case": "limit"}, {"app/delegation": alice_del}, "not_sent"),
                                (PublicErrorCode.CONCURRENCY_EXCEEDED, "probe_error", {"case": "concurrency"}, {"app/delegation": alice_del}, "not_sent"),
                                (PublicErrorCode.DEPENDENCY_TIMEOUT, "probe_error", {"case": "timeout"}, {"app/delegation": alice_del}, "unknown"),
                                (PublicErrorCode.DEPENDENCY_UNAVAILABLE, "probe_error", {"case": "unavailable"}, {"app/delegation": alice_del}, "not_sent"),
                                (PublicErrorCode.DEPENDENCY_REJECTED, "probe_error", {"case": "rejected"}, {"app/delegation": alice_del}, "rejected"),
                                (PublicErrorCode.DEPENDENCY_INVALID_RESPONSE, "probe_error", {"case": "invalid_response"}, {"app/delegation": alice_del}, "unknown"),
                                (PublicErrorCode.OUTPUT_TOO_LARGE, "probe_error", {"case": "too_large"}, {"app/delegation": alice_del}, "completed"),
                                (PublicErrorCode.BUSINESS_ERROR, "probe_error", {"case": "business"}, {"app/delegation": alice_del}, "rejected"),
                                (PublicErrorCode.INTERNAL_ERROR, "probe_error", {"case": "internal"}, {"app/delegation": alice_del}, "unknown"),
                            ]

                            seen_codes: set[PublicErrorCode] = set()
                            for expected_code, tool_name, args, meta, expected_state in cases:
                                res, inv = await call_and_record(ep1, tool_name, args, meta)
                                assert res.is_error is True, f"Expected error for {expected_code}"
                                assert inv.status == "failed"
                                assert inv.reason == f"mcp_{expected_code.value.lower()}"
                                assert inv.upstream_state == expected_state
                                assert inv.request_id == res.meta["app/tool_error"]["request_id"]
                                seen_codes.add(expected_code)

                            assert seen_codes == set(PublicErrorCode)
                            assert len(seen_codes) == 15
                        finally:
                            await transport.aclose()
                            srv1.should_exit = True
                            srv2.should_exit = True
                            await asyncio.gather(task1, task2)
                    finally:
                        await engine2.dispose()

    asyncio.run(scenario())
