"""Integration tests for embedded /mcp server security, isolation, 7-stage read-only pipeline, audit, and shutdown."""
from __future__ import annotations

import asyncio
import logging
import socket
import tempfile
import time
from dataclasses import replace
from datetime import UTC, datetime
from typing import Any

import httpx
import httpx2
import jwt
import pytest
import sqlalchemy as sa
from fastapi.testclient import TestClient
from mcp import Client
from mcp.client.streamable_http import streamable_http_client
from pydantic import BaseModel, ConfigDict

from app.bootstrap import application, create_app
from app.extensions import (
    ExposedMCPTool,
    HttpClient,
    ListResult,
    MCPAccessDecision,
    MCPPrincipal,
    PageInfo,
    PublicErrorCode,
    QueryLimits,
    ReadOnly,
    ResourceRegistry,
    ResultMeta,
    ResultSource,
    SubjectKind,
    UpstreamExecutionState,
    build_result_meta,
    current_mcp_access_context,
    direct_tool,
    read_request_extensions,
    tool_policy,
    write_request_extensions,
)
from app.framework.db.schema import audits, writes
from app.serve import AgentServer
from support.access import TestAccess
from support.runs import model_environment

SECRET = "s" * 32
BEARER = "service-bearer-token-0123456789"


class AlarmRow(BaseModel):
    model_config = ConfigDict(extra="forbid")
    alarm_id: str
    site: str
    detail: str | None = None


class AlarmSingle(BaseModel):
    model_config = ConfigDict(extra="forbid")
    alarm: AlarmRow
    result_meta: ResultMeta


def _make_delegation(
    *,
    secret: str = SECRET,
    iss: str = "agent-service-template",
    aud: str = "agent-service-template-backend",
    sub: str = "alice",
    sub_type: str = "user",
    app_name: str = "caller-agent",
    scopes: list[str] | None = None,
    ttl: int = 120,
    iat_offset: int = -5,
) -> str:
    now = int(time.time())
    return jwt.encode(
        {
            "typ": "delegation",
            "iss": iss,
            "aud": aud,
            "sub": sub,
            "sub_type": sub_type,
            "app": app_name,
            "scope": list(scopes or ()),
            "iat": now + iat_offset,
            "exp": now + iat_offset + ttl,
        },
        secret,
        algorithm="HS256",
    )


def _build_demo_business(
    access: TestAccess,
    *,
    upstream_handler=None,
    verifier=None,
    slow_gate: asyncio.Event | None = None,
    slow_started: asyncio.Event | None = None,
):
    def register_resources(registry: ResourceRegistry) -> None:
        handler = upstream_handler or (
            lambda req: httpx.Response(
                200,
                json={"alarm_id": req.url.path.split("/")[-1], "site": "FAB1", "detail": "internal-note"},
            )
        )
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

    @direct_tool(resource="equipment.http", operation=ReadOnly())
    async def get_alarm(client: HttpClient, /, alarm_id: str, force_write_mark: bool = False) -> AlarmSingle:
        """Read one alarm via managed equipment.http resource."""
        exts = write_request_extensions() if force_write_mark else read_request_extensions()
        resp = await client.get(f"/alarms/{alarm_id}", extensions=exts)
        data = resp.json()
        return AlarmSingle(
            alarm=AlarmRow(**data),
            result_meta=build_result_meta(
                sources=[ResultSource(code="mes", name="MES")],
                data_time=datetime(2026, 12, 25, 10, 0, tzinfo=UTC),
            ),
        )

    @tool_policy(ReadOnly())
    async def list_alarms(site: str, count: int = 3, paginated: bool = False) -> ListResult[AlarmRow]:
        """List alarms for a site."""
        if slow_started is not None and slow_gate is not None:
            slow_started.set()
            await slow_gate.wait()
        rows = [AlarmRow(alarm_id=f"{site}-{i}", site=site, detail="D" * 40) for i in range(1, count + 1)]
        return ListResult[AlarmRow](
            items=rows,
            count=len(rows),
            total=len(rows) if not paginated else 100,
            truncated=paginated,
            truncation_reason="pagination" if paginated else None,
            page_info=PageInfo(has_next=True, next_cursor="c-2") if paginated else None,
            result_meta=build_result_meta(
                sources=[ResultSource(code="mes", name="MES")],
                data_time=datetime(2026, 12, 25, 10, 0, tzinfo=UTC),
            ),
        )

    def public_authorize(ctx):
        if ctx.principal.subject_kind is SubjectKind.SERVICE:
            if ctx.arguments["site"] == "PUBLIC":
                return MCPAccessDecision(allowed=True, result_scope={"public_only": True})
            return MCPAccessDecision(allowed=True, result_scope={"public_only": False})
        if ctx.principal.subject_id == "bob":
            return MCPAccessDecision(allowed=False, business_code="BOB_BLOCKED")
        return MCPAccessDecision(allowed=True, result_scope={"site": ctx.arguments["site"]})

    return replace(
        application,
        access=access.policy,
        resources=register_resources,
        local_tools=(list_alarms,),
        exposed_mcp_tools=(
            ExposedMCPTool(get_alarm, required_scopes=("alarm.read",)),
            ExposedMCPTool(
                list_alarms,
                authorize=public_authorize,
                query_limits=QueryLimits(max_rows=50, overflow_mode="truncate"),
                summary_builder=lambda res: f"site={res.items[0].site} count={res.count}",
            ),
        ),
        mcp_delegation_verifier=verifier,
    )


def _run_uvicorn_in_background(app) -> tuple[AgentServer, int, asyncio.Task[None]]:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    sock.listen(64)
    port = sock.getsockname()[1]
    server = AgentServer(app, host="127.0.0.1", port=port)

    async def _serve():
        try:
            await server.serve(sockets=[sock])
        finally:
            sock.close()

    task = asyncio.create_task(_serve())
    return server, port, task


async def _wait_server_started(server: AgentServer, timeout: float = 10.0) -> None:
    deadline = time.monotonic() + timeout
    while not server.started:
        if time.monotonic() > deadline:
            raise TimeoutError("AgentServer did not start in time")
        await asyncio.sleep(0.02)


def test_default_disabled_health_reports_mcp_service_disabled():
    with model_environment(None) as database, TestClient(create_app(database=database)) as client:
        resp = client.get("/api/health")
        assert resp.status_code == 200
        body = resp.json()
        assert body["mcp_service"] == {
            "enabled": False,
            "ready": False,
            "nacos_status": "disabled",
        }
        assert client.post("/mcp", json={}).status_code == 404


def test_mcp_path_isolation_bearer_cookie_host_origin_and_request_id():
    access = TestAccess()
    business = _build_demo_business(access)
    env = {
        "AGENT_MCP_SERVICE_ENABLED": "true",
        "AGENT_MCP_SERVICE_NAME": "equip-svc",
        "AGENT_MCP_BEARER_TOKEN": BEARER,
        "AGENT_MCP_DELEGATION_SECRET": SECRET,
        "AGENT_MCP_ALLOWED_HOSTS": "127.0.0.1,127.0.0.1:*,localhost,localhost:*",
        "AGENT_MCP_ALLOWED_ORIGINS": "http://127.0.0.1,http://127.0.0.1:*",
    }
    with model_environment(None, **env) as database, TestClient(
        create_app(business=business, database=database),
        base_url="http://127.0.0.1",
    ) as client:
        # Health reports enabled & ready.
        health = client.get("/api/health")
        assert health.status_code == 200
        assert health.json()["mcp_service"] == {
            "enabled": True,
            "ready": True,
            "nacos_status": "disabled",
        }

        # Missing Bearer -> 401 + WWW-Authenticate: Bearer, even with browser Cookie or X-Chat-Viewer!
        for method in ("POST", "GET", "DELETE"):
            resp = client.request(
                method,
                "/mcp",
                headers={"Cookie": "session=browser-cookie", "X-Chat-Viewer": "viewer"},
                follow_redirects=False,
            )
            assert resp.status_code == 401
            assert resp.headers.get("www-authenticate") == "Bearer"
            assert "x-request-id" in resp.headers

        # Wrong Bearer -> 401.
        wrong = client.post(
            "/mcp",
            headers={"Authorization": "Bearer wrong-token-0123456789", "Content-Type": "application/json"},
            json={},
            follow_redirects=False,
        )
        assert wrong.status_code == 401
        assert wrong.headers.get("www-authenticate") == "Bearer"

        # Unmatched /mcp/ and /mcp/subpath -> 404 (ZERO 307 redirects!).
        auth_headers = {"Authorization": f"Bearer {BEARER}"}
        assert client.post("/mcp/", headers=auth_headers, json={}, follow_redirects=False).status_code == 404
        assert client.get("/mcp/extra", headers=auth_headers, follow_redirects=False).status_code == 404

        # Invalid Host -> 421.
        bad_host = client.post(
            "/mcp",
            headers={**auth_headers, "Host": "evil.example", "Content-Type": "application/json"},
            json={"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
            follow_redirects=False,
        )
        assert bad_host.status_code == 421

        # Invalid Origin -> 403.
        bad_origin = client.post(
            "/mcp",
            headers={**auth_headers, "Origin": "http://evil.example", "Content-Type": "application/json"},
            json={"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
            follow_redirects=False,
        )
        assert bad_origin.status_code == 403

        # HTTP X-Request-ID is echoed back safely (and invalid ones replaced).
        echoed = client.delete(
            "/mcp",
            headers={**auth_headers, "X-Request-ID": "http-req-123"},
            follow_redirects=False,
        )
        assert echoed.status_code != 307
        assert echoed.headers["x-request-id"] == "http-req-123"


def test_mcp_streamable_http_end_to_end_security_auth_audit_and_zero_jwt_log_leak(caplog):
    async def scenario():
        access = TestAccess()
        business = _build_demo_business(access)
        env = {
            "APP_ENV": "local",
            "AGENT_AUTH_MODE": "development",
            "AGENT_MCP_SERVICE_ENABLED": "true",
            "AGENT_MCP_SERVICE_NAME": "equip-svc",
            "AGENT_MCP_ALLOWED_ISSUERS": "iss-one,iss-two",
            # Omit AGENT_MCP_BEARER_TOKEN on local loopback; fallback to MCP_DELEGATION_SECRET!
            "MCP_DELEGATION_SECRET": SECRET,
            "AGENT_MCP_MAX_OUTPUT_BYTES": "65536",
        }
        with model_environment(None, **env) as database:
            app = create_app(business=business, database=database)
            server, port, serve_task = _run_uvicorn_in_background(app)
            await _wait_server_started(server)
            try:
                url = f"http://127.0.0.1:{port}/mcp"
                http_req_id = "outer-http-trace-999"
                caplog.set_level(logging.DEBUG)
                sent_tokens: list[str] = []

                async with httpx2.AsyncClient(headers={"X-Request-ID": http_req_id}, trust_env=False) as http:
                    async with Client(streamable_http_client(url, http_client=http), mode="auto") as client:
                        # 1. tools/list works without user delegation and exposes stripped schemas & annotations.
                        listed = await client.list_tools()
                        by_name = {t.name: t for t in listed.tools}
                        assert set(by_name) == {"get_alarm", "list_alarms"}
                        assert "client" not in by_name["get_alarm"].input_schema["properties"]
                        assert by_name["get_alarm"].input_schema["additionalProperties"] is False
                        assert by_name["get_alarm"].annotations.read_only_hint is True

                        # 2. Even in local+development without Bearer, missing/bad delegation JWT -> UNAUTHENTICATED!
                        res_missing = await client.session.call_tool("get_alarm", {"alarm_id": "A-1"})
                        assert res_missing.is_error is True
                        assert res_missing.meta["app/tool_error"]["code"] == PublicErrorCode.UNAUTHENTICATED.value
                        assert res_missing.meta["app/tool_error"]["execution_state"] == "not_sent"
                        assert res_missing.meta["app/tool_error"]["request_id"] != http_req_id

                        bad_issuer_tok = _make_delegation(iss="rogue-iss", aud="equip-svc", scopes=["alarm.read"])
                        bad_aud_tok = _make_delegation(iss="iss-one", aud="wrong-svc", scopes=["alarm.read"])
                        expired_tok = _make_delegation(iss="iss-one", aud="equip-svc", scopes=["alarm.read"], ttl=10, iat_offset=-120)
                        tampered_tok = _make_delegation(secret="z" * 32, iss="iss-one", aud="equip-svc", scopes=["alarm.read"])
                        for bad_tok in (bad_issuer_tok, bad_aud_tok, expired_tok, tampered_tok):
                            sent_tokens.append(bad_tok)
                            r = await client.session.call_tool(
                                "get_alarm",
                                {"alarm_id": "A-1"},
                                meta={"app/delegation": bad_tok},
                            )
                            assert r.is_error is True
                            assert r.meta["app/tool_error"]["code"] == PublicErrorCode.UNAUTHENTICATED.value

                        # 3. Valid multi-issuer token succeeds via AccessPolicy.decide + managed HttpClient injection!
                        alice_tok = _make_delegation(iss="iss-two", aud="equip-svc", sub="alice", scopes=["alarm.read"])
                        sent_tokens.append(alice_tok)
                        res_ok = await client.session.call_tool(
                            "get_alarm",
                            {"alarm_id": "ALM-42"},
                            meta={
                                "app/delegation": alice_tok,
                                "app/run_id": "caller-run-1",
                                "app/invocation_id": "caller-inv-1",
                            },
                        )
                        assert res_ok.is_error is False
                        assert res_ok.structured_content["alarm"]["alarm_id"] == "ALM-42"
                        tool_req_id = res_ok.structured_content["result_meta"]["request_id"]
                        # X-Request-ID strictly separated from tool result_meta.request_id!
                        assert tool_req_id != http_req_id

                        # 4. Tool-level authorize overrides AccessPolicy (bob blocked by tool authorize).
                        bob_tok = _make_delegation(iss="iss-one", aud="equip-svc", sub="bob")
                        sent_tokens.append(bob_tok)
                        res_bob = await client.session.call_tool(
                            "list_alarms",
                            {"site": "FAB1"},
                            meta={"app/delegation": bob_tok},
                        )
                        assert res_bob.is_error is True
                        assert res_bob.meta["app/tool_error"]["code"] == PublicErrorCode.ACCESS_DENIED.value
                        assert res_bob.meta["app/tool_error"]["business_code"] == "BOB_BLOCKED"

                        # 5. Service account allowed ONLY when public_only=True.
                        svc_tok = _make_delegation(iss="iss-one", aud="equip-svc", sub="svc-job", sub_type="service")
                        sent_tokens.append(svc_tok)
                        res_svc_ok = await client.session.call_tool(
                            "list_alarms",
                            {"site": "PUBLIC", "count": 2},
                            meta={"app/delegation": svc_tok},
                        )
                        assert res_svc_ok.is_error is False
                        assert res_svc_ok.content[0].text == "site=PUBLIC count=2"

                        res_svc_deny = await client.session.call_tool(
                            "list_alarms",
                            {"site": "PRIVATE"},
                            meta={"app/delegation": svc_tok},
                        )
                        assert res_svc_deny.is_error is True
                        assert res_svc_deny.meta["app/tool_error"]["code"] == PublicErrorCode.ACCESS_DENIED.value

                        # 6. Read-only before_http anti-write guard blocks write_request_extensions().
                        res_guard = await client.session.call_tool(
                            "get_alarm",
                            {"alarm_id": "ALM-42", "force_write_mark": True},
                            meta={"app/delegation": alice_tok},
                        )
                        assert res_guard.is_error is True
                        assert res_guard.meta["app/tool_error"]["code"] == PublicErrorCode.ACCESS_DENIED.value

                # 7. Verify log_tool_audit persistence in SQLite & zero JWT leakage in DB or logs.
                async with database() as (engine, _):
                    async with engine.connect() as conn:
                        rows = (
                            await conn.execute(
                                sa.select(audits).where(audits.c.source == "mcp_inbound").order_by(audits.c.id)
                            )
                        ).mappings().all()
                        write_rows = (await conn.execute(sa.select(sa.func.count()).select_from(writes))).scalar_one()

                assert write_rows == 0
                assert len(rows) >= 9
                ok_row = next(r for r in rows if r["request_id"] == tool_req_id)
                assert ok_row["run_no"] == "caller-run-1"
                assert ok_row["related_invocation_id"] == "caller-inv-1"
                assert ok_row["invocation_id"].startswith("mcp:")
                assert ok_row["owner_kind"] == "user"
                assert ok_row["owner_id"] == "alice"
                assert ok_row["service_name"] == "caller-agent"
                assert ok_row["outcome"] == "success"
                assert ok_row["upstream_state"] == "completed"

                # Verify server log sanitizer scrubs JWTs & Bearer tokens even if SDK logs them.
                logging.getLogger("mcp.server.streamable_http").warning(
                    "Simulated frame error Bearer %s token=%s", BEARER, alice_tok
                )

                # Zero compact JWT or Bearer leakage in server-side logs or DB audit rows!
                server_log_text = "\n".join(
                    rec.getMessage() for rec in caplog.records if not rec.name.startswith("mcp.client")
                )
                assert BEARER not in server_log_text
                full_db_text = str(rows)
                for tok in sent_tokens:
                    assert tok not in server_log_text
                    assert tok not in full_db_text
            finally:
                server.should_exit = True
                await serve_task

    asyncio.run(scenario())


def test_mcp_custom_delegation_verifier_without_shared_secret():
    async def scenario():
        access = TestAccess()

        class CustomVerifier:
            async def verify(self, token: str) -> MCPPrincipal:
                if token != "custom-opaque-token":
                    raise ValueError("bad")
                return MCPPrincipal(
                    subject_kind=SubjectKind.USER,
                    subject_id="alice",
                    application_id="custom-caller",
                    scopes=frozenset({"alarm.read"}),
                )

        business = _build_demo_business(access, verifier=CustomVerifier())
        env = {
            "APP_ENV": "local",
            "AGENT_MCP_SERVICE_ENABLED": "true",
            "AGENT_MCP_SERVICE_NAME": "equip-svc",
        }
        with model_environment(None, **env) as database:
            app = create_app(business=business, database=database)
            server, port, serve_task = _run_uvicorn_in_background(app)
            await _wait_server_started(server)
            try:
                async with httpx2.AsyncClient(trust_env=False) as http:
                    async with Client(
                        streamable_http_client(f"http://127.0.0.1:{port}/mcp", http_client=http),
                        mode="auto",
                    ) as client:
                        ok = await client.session.call_tool(
                            "get_alarm",
                            {"alarm_id": "A-7"},
                            meta={"app/delegation": "custom-opaque-token"},
                        )
                        assert ok.is_error is False
                        assert ok.structured_content["alarm"]["alarm_id"] == "A-7"

                        denied = await client.session.call_tool(
                            "get_alarm",
                            {"alarm_id": "A-7"},
                            meta={"app/delegation": "bad-token"},
                        )
                        assert denied.is_error is True
                        assert denied.meta["app/tool_error"]["code"] == PublicErrorCode.UNAUTHENTICATED.value
            finally:
                server.should_exit = True
                await serve_task

    asyncio.run(scenario())


def test_mcp_shutdown_returns_503_rejects_new_calls_and_drains_in_flight_within_budget():
    async def scenario():
        access = TestAccess()
        slow_started = asyncio.Event()
        slow_gate = asyncio.Event()
        business = _build_demo_business(access, slow_gate=slow_gate, slow_started=slow_started)
        env = {
            "APP_ENV": "local",
            "AGENT_MCP_SERVICE_ENABLED": "true",
            "AGENT_MCP_SERVICE_NAME": "equip-svc",
            "AGENT_MCP_BEARER_TOKEN": BEARER,
            "AGENT_MCP_DELEGATION_SECRET": SECRET,
            "AGENT_SHUTDOWN_TIMEOUT_SECONDS": "3",
        }
        with model_environment(None, **env) as database:
            app = create_app(business=business, database=database)
            server, port, serve_task = _run_uvicorn_in_background(app)
            await _wait_server_started(server)
            try:
                url = f"http://127.0.0.1:{port}/mcp"
                alice_tok = _make_delegation(aud="equip-svc", sub="alice")
                headers = {"Authorization": f"Bearer {BEARER}"}
                drained_result = None

                try:
                    async with httpx2.AsyncClient(headers=headers, trust_env=False) as http:
                        async with Client(
                            streamable_http_client(url, http_client=http, terminate_on_close=False),
                            mode="auto",
                        ) as client:
                            await client.list_tools()
                            # Start an in-flight slow /mcp call.
                            in_flight = asyncio.create_task(
                                client.session.call_tool(
                                    "list_alarms",
                                    {"site": "FAB1", "count": 1},
                                    meta={"app/delegation": alice_tok},
                                )
                            )
                            await asyncio.wait_for(slow_started.wait(), timeout=5.0)

                            # Trigger shutdown while in-flight call is active.
                            server.should_exit = True
                            deadline = time.monotonic() + 2.0
                            while not getattr(app.state, "shutting_down", False):
                                assert time.monotonic() < deadline
                                await asyncio.sleep(0.01)

                            # /api/health immediately reports 503 during shutdown drain, and new /mcp requests get 503.
                            async with httpx.AsyncClient(
                                transport=httpx.ASGITransport(app=app),
                                base_url="http://127.0.0.1",
                            ) as probe:
                                h = await probe.get("/api/health")
                                assert h.status_code == 503
                                assert h.json()["mcp_service"]["ready"] is False
                                new_req = await probe.post("/mcp", headers=headers, json={})
                                assert new_req.status_code == 503

                            # Release the in-flight tool -> drains cleanly and returns its result!
                            slow_gate.set()
                            drained_result = await asyncio.wait_for(in_flight, timeout=5.0)
                except* httpx2.ConnectError:
                    # Server already completed graceful shutdown right after draining the in-flight response.
                    pass

                assert drained_result is not None
                assert drained_result.is_error is False
                assert drained_result.structured_content["count"] == 1
            finally:
                slow_gate.set()
                server.should_exit = True
                await asyncio.wait_for(serve_task, timeout=5.0)

    asyncio.run(scenario())


def test_startup_rejects_legacy_direct_tool_http_and_missing_auth_policy():
    @direct_tool(http=lambda: None, operation=ReadOnly())
    async def legacy_http_tool(client, /, alarm_id: str) -> AlarmSingle:
        """Legacy tool using http= factory."""
        raise NotImplementedError

    @tool_policy(ReadOnly())
    async def unprotected_tool(alarm_id: str) -> AlarmSingle:
        """Tool without authorize when BusinessApp.access is None."""
        raise NotImplementedError

    access = TestAccess()
    with pytest.raises(ValueError, match="resource"):
        create_app(business=replace(application, access=access.policy, exposed_mcp_tools=(legacy_http_tool,)))

    with pytest.raises(ValueError, match="authorize|access"):
        create_app(business=replace(application, access=None, exposed_mcp_tools=(unprotected_tool,)))


def test_mcp_strict_input_and_list_truncation_over_streamable_http():
    async def scenario():
        access = TestAccess()
        business = _build_demo_business(access)
        env = {
            "APP_ENV": "local",
            "AGENT_MCP_SERVICE_ENABLED": "true",
            "AGENT_MCP_SERVICE_NAME": "equip-svc",
            "AGENT_MCP_DELEGATION_SECRET": SECRET,
            "AGENT_MCP_MAX_OUTPUT_BYTES": "650",
        }
        with model_environment(None, **env) as database:
            app = create_app(business=business, database=database)
            server, port, serve_task = _run_uvicorn_in_background(app)
            await _wait_server_started(server)
            try:
                alice_tok = _make_delegation(aud="equip-svc", sub="alice", scopes=["alarm.read"])
                async with httpx2.AsyncClient(trust_env=False) as http:
                    async with Client(
                        streamable_http_client(f"http://127.0.0.1:{port}/mcp", http_client=http),
                        mode="auto",
                    ) as client:
                        # Unknown top-level key & primitive type mismatch -> INVALID_ARGUMENT without echoing secret value.
                        bad_unknown = await client.session.call_tool(
                            "list_alarms",
                            {"site": "FAB1", "unknown_extra": "SECRET_INPUT_VALUE"},
                            meta={"app/delegation": alice_tok},
                        )
                        assert bad_unknown.is_error is True
                        assert bad_unknown.meta["app/tool_error"]["code"] == PublicErrorCode.INVALID_ARGUMENT.value
                        assert "unknown_extra" not in bad_unknown.content[0].text
                        assert "SECRET_INPUT_VALUE" not in bad_unknown.content[0].text

                        bad_type = await client.session.call_tool(
                            "list_alarms",
                            {"site": "FAB1", "count": True},
                            meta={"app/delegation": alice_tok},
                        )
                        assert bad_type.is_error is True
                        assert bad_type.meta["app/tool_error"]["code"] == PublicErrorCode.INVALID_ARGUMENT.value

                        # Non-paginated list truncation keeps page_info=None and original total.
                        trunc_non_pag = await client.session.call_tool(
                            "list_alarms",
                            {"site": "FAB1", "count": 10, "paginated": False},
                            meta={"app/delegation": alice_tok},
                        )
                        assert trunc_non_pag.is_error is False
                        sc1 = trunc_non_pag.structured_content
                        assert sc1["truncated"] is True
                        assert sc1["truncation_reason"] == "size_limit"
                        assert 1 <= sc1["count"] < 10
                        assert sc1["total"] == 10
                        assert sc1["page_info"] is None

                        # Paginated list truncation resets unsafe cursor to PageInfo(has_next=True, next_cursor=None).
                        trunc_pag = await client.session.call_tool(
                            "list_alarms",
                            {"site": "FAB1", "count": 10, "paginated": True},
                            meta={"app/delegation": alice_tok},
                        )
                        assert trunc_pag.is_error is False
                        sc2 = trunc_pag.structured_content
                        assert sc2["truncated"] is True
                        assert sc2["truncation_reason"] == "size_limit"
                        assert sc2["total"] == 100
                        assert sc2["page_info"] == {"has_next": True, "next_cursor": None}
            finally:
                server.should_exit = True
                await serve_task

    asyncio.run(scenario())


class WriteAckResult(BaseModel):
    model_config = ConfigDict(extra="forbid")
    alarm_id: str
    status: str
    result_meta: ResultMeta


def _make_confirmation(
    *,
    secret: str = SECRET,
    iss: str = "agent-service-template",
    aud: str = "equip-svc",
    sub: str = "alice",
    app_name: str = "caller-agent",
    tool: str = "ack_alarm",
    operation_id: str = "op-001",
    arguments: dict[str, Any] | None = None,
    jti: str | None = None,
    decision: str = "approved",
    ttl: int = 120,
    iat_offset: int = -5,
) -> str:
    from uuid import uuid4
    from app.framework.mcp_service.credentials import arguments_digest

    now = int(time.time())
    return jwt.encode(
        {
            "typ": "confirmation",
            "iss": iss,
            "aud": aud,
            "sub": sub,
            "app": app_name,
            "tool": tool,
            "operation_id": operation_id,
            "args_digest": arguments_digest(arguments or {}),
            "jti": jti or uuid4().hex,
            "decision": decision,
            "iat": now + iat_offset,
            "exp": now + iat_offset + ttl,
        },
        secret,
        algorithm="HS256",
    )


def _build_write_business(
    access: TestAccess,
    *,
    slow_started: asyncio.Event | None = None,
    slow_gate: asyncio.Event | None = None,
):
    from app.extensions import (
        CallRunner,
        MCPAccessContext,
        OperationConflictError,
        OperationKey,
        OperationReceipt,
        Preview,
        WriteOperation,
    )
    from app.framework.integrations import ExecutionPolicy

    receipts: dict[tuple[str, SubjectKind, str, str], OperationReceipt] = {}
    upstream_writes: list[tuple[str, str | None]] = []

    def register_resources(registry: ResourceRegistry) -> None:
        def handler(req: httpx.Request) -> httpx.Response:
            op = req.headers.get("Idempotency-Key")
            alarm_id = req.url.path.split("/")[-2]
            upstream_writes.append((alarm_id, op))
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

    confirm_op = WriteOperation(
        identify=lambda ctx: OperationKey("alarm.ack", str(ctx.arguments["alarm_id"])),
        describe=lambda ctx: Preview("确认报警", str(ctx.arguments["alarm_id"]), {}, "确认报警"),
    )
    direct_low_risk_op = WriteOperation(
        identify=lambda ctx: OperationKey("alarm.tag", str(ctx.arguments["alarm_id"])),
        confirmation="direct",
        low_risk=True,
    )

    @direct_tool(resource="equipment.http", operation=confirm_op)
    async def ack_alarm(
        client: HttpClient,
        /,
        alarm_id: str,
        note: str | None = None,
        mode: str = "ok",
    ) -> WriteAckResult:
        """Acknowledge an equipment alarm via managed HTTP client."""
        ctx = current_mcp_access_context()
        assert ctx is not None and ctx.operation_id is not None
        if mode == "conflict":
            raise OperationConflictError("operation fingerprint mismatch", business_code="OP_DUP")
        if mode == "no_write":
            return WriteAckResult(
                alarm_id=alarm_id,
                status="skipped",
                result_meta=build_result_meta(
                    sources=[ResultSource(code="mes", name="MES")],
                    data_time=datetime(2026, 12, 25, 10, 0, tzinfo=UTC),
                ),
            )
        if mode == "no_mark":
            await client.post(f"/alarms/{alarm_id}/ack", json={"note": note})
            raise AssertionError("unreachable")
        if mode == "slow" and slow_started is not None and slow_gate is not None:
            slow_started.set()
            await slow_gate.wait()

        headers = {"Idempotency-Key": ctx.operation_id}
        resp = await client.post(
            f"/alarms/{alarm_id}/ack",
            json={"note": note},
            headers=headers,
            extensions=write_request_extensions(),
        )
        if mode == "double_write":
            await client.post(
                f"/alarms/{alarm_id}/ack",
                json={"note": "second"},
                headers=headers,
                extensions=write_request_extensions(),
            )
        if mode == "fail_after_dispatch":
            raise RuntimeError("boom-after-write")
        data = resp.json()
        key = (ctx.principal.application_id, ctx.principal.subject_kind, ctx.principal.subject_id, ctx.operation_id)
        receipts[key] = OperationReceipt(
            operation_id=ctx.operation_id,
            execution_state=UpstreamExecutionState.COMPLETED,
            recorded_at=datetime(2026, 12, 25, 10, 0, tzinfo=UTC),
            public_message="报警已确认",
            business_reference=f"ACK-{alarm_id}",
        )
        return WriteAckResult(
            alarm_id=data["alarm_id"],
            status=data["status"],
            result_meta=build_result_meta(
                sources=[ResultSource(code="mes", name="MES")],
                data_time=datetime(2026, 12, 25, 10, 0, tzinfo=UTC),
            ),
        )

    runner = CallRunner(ExecutionPolicy(), name="tag_writer")

    @tool_policy(direct_low_risk_op)
    async def tag_alarm(alarm_id: str, double_write: bool = False) -> WriteAckResult:
        """Tag an alarm using a low-risk direct write operation."""
        ctx = current_mcp_access_context()
        assert ctx is not None and ctx.operation_id is not None

        async def do_write() -> str:
            upstream_writes.append((f"tag:{alarm_id}", ctx.operation_id))
            return "tagged"

        status = await runner.run_async(do_write, write=True)
        if double_write:
            await runner.run_async(do_write, write=True)
        key = (ctx.principal.application_id, ctx.principal.subject_kind, ctx.principal.subject_id, ctx.operation_id)
        receipts[key] = OperationReceipt(
            operation_id=ctx.operation_id,
            execution_state=UpstreamExecutionState.COMPLETED,
            recorded_at=datetime(2026, 12, 25, 10, 1, tzinfo=UTC),
            business_reference=f"TAG-{alarm_id}",
        )
        return WriteAckResult(
            alarm_id=alarm_id,
            status=status,
            result_meta=build_result_meta(
                sources=[ResultSource(code="mes", name="MES")],
                data_time=datetime(2026, 12, 25, 10, 1, tzinfo=UTC),
            ),
        )

    class ReceiptProvider:
        source = ResultSource(code="mes", name="MES")

        def authorize(self, context: MCPAccessContext) -> MCPAccessDecision:
            return MCPAccessDecision(allowed=True)

        async def lookup(self, operation_id: str, *, principal: MCPPrincipal) -> OperationReceipt | None:
            return receipts.get((principal.application_id, principal.subject_kind, principal.subject_id, operation_id))

    business = replace(
        application,
        access=access.policy,
        resources=register_resources,
        exposed_mcp_tools=(ExposedMCPTool(ack_alarm), ExposedMCPTool(tag_alarm)),
        mcp_receipt_provider=ReceiptProvider(),
    )
    return business, upstream_writes, receipts


def test_mcp_write_confirmation_guards_conflict_direct_write_and_audit(caplog):
    async def scenario():
        access = TestAccess()
        business, upstream_writes, _receipts = _build_write_business(access)
        env = {
            "APP_ENV": "local",
            "AGENT_MCP_SERVICE_ENABLED": "true",
            "AGENT_MCP_SERVICE_NAME": "equip-svc",
            "AGENT_MCP_BEARER_TOKEN": BEARER,
            "AGENT_MCP_DELEGATION_SECRET": SECRET,
            "AGENT_MCP_ALLOWED_HOSTS": "127.0.0.1,127.0.0.1:*,localhost,localhost:*",
        }
        with caplog.at_level(logging.DEBUG), model_environment(None, **env) as database:
            app = create_app(business=business, database=database)
            server, port, serve_task = _run_uvicorn_in_background(app)
            await _wait_server_started(server)
            try:
                url = f"http://127.0.0.1:{port}/mcp"
                headers = {"Authorization": f"Bearer {BEARER}"}
                alice_tok = _make_delegation(aud="equip-svc", sub="alice")
                bob_tok = _make_delegation(aud="equip-svc", sub="bob")
                svc_tok = _make_delegation(aud="equip-svc", sub="svc-bot", sub_type="service")

                async with httpx2.AsyncClient(headers=headers, trust_env=False) as http:
                    async with Client(
                        streamable_http_client(url, http_client=http),
                        mode="auto",
                    ) as client:
                        # 1. tools/list auto-registers get_operation_receipt with read-only annotations.
                        listed = await client.list_tools()
                        names = [t.name for t in listed.tools]
                        assert names == ["ack_alarm", "tag_alarm", "get_operation_receipt"]
                        receipt_def = listed.tools[2]
                        assert receipt_def.annotations.read_only_hint is True
                        assert receipt_def.output_schema is not None

                        # 2. Service account calling any write tool -> ACCESS_DENIED / not_sent.
                        for tool_name in ("ack_alarm", "tag_alarm"):
                            svc_res = await client.session.call_tool(
                                tool_name,
                                {"alarm_id": "A-1"},
                                meta={"app/delegation": svc_tok, "app/operation_id": "op-svc-1"},
                            )
                            assert svc_res.is_error is True
                            assert svc_res.meta["app/tool_error"]["code"] == PublicErrorCode.ACCESS_DENIED.value
                            assert svc_res.meta["app/tool_error"]["execution_state"] == "not_sent"

                        # 3. Missing or invalid app/operation_id -> INVALID_ARGUMENT / not_sent.
                        for bad_op in (None, "", "   ", "../evil", "op with space"):
                            meta = {"app/delegation": alice_tok}
                            if bad_op is not None:
                                meta["app/operation_id"] = bad_op
                            bad_op_res = await client.session.call_tool("ack_alarm", {"alarm_id": "A-1"}, meta=meta)
                            assert bad_op_res.is_error is True
                            assert bad_op_res.meta["app/tool_error"]["code"] == PublicErrorCode.INVALID_ARGUMENT.value
                            assert bad_op_res.meta["app/tool_error"]["execution_state"] == "not_sent"

                        # 4. Missing app/confirmation on confirm write -> CONFIRMATION_REQUIRED / not_sent.
                        req_res = await client.session.call_tool(
                            "ack_alarm",
                            {"alarm_id": "A-1"},
                            meta={"app/delegation": alice_tok, "app/operation_id": "op-req-1"},
                        )
                        assert req_res.is_error is True
                        assert req_res.meta["app/tool_error"]["code"] == PublicErrorCode.CONFIRMATION_REQUIRED.value
                        assert req_res.meta["app/tool_error"]["execution_state"] == "not_sent"

                        # 5. Tampered args (including omitted vs null), wrong aud, expired -> CONFIRMATION_INVALID / not_sent.
                        tampered_conf = _make_confirmation(operation_id="op-tamp-1", arguments={"alarm_id": "A-1", "note": None})
                        tamp_res = await client.session.call_tool(
                            "ack_alarm",
                            {"alarm_id": "A-1"},
                            meta={"app/delegation": alice_tok, "app/operation_id": "op-tamp-1", "app/confirmation": tampered_conf},
                        )
                        assert tamp_res.is_error is True
                        assert tamp_res.meta["app/tool_error"]["code"] == PublicErrorCode.CONFIRMATION_INVALID.value
                        assert tamp_res.meta["app/tool_error"]["execution_state"] == "not_sent"

                        wrong_aud = _make_confirmation(aud="other-svc", operation_id="op-aud-1", arguments={"alarm_id": "A-1"})
                        aud_res = await client.session.call_tool(
                            "ack_alarm",
                            {"alarm_id": "A-1"},
                            meta={"app/delegation": alice_tok, "app/operation_id": "op-aud-1", "app/confirmation": wrong_aud},
                        )
                        assert aud_res.is_error is True
                        assert aud_res.meta["app/tool_error"]["code"] == PublicErrorCode.CONFIRMATION_INVALID.value

                        expired_conf = _make_confirmation(operation_id="op-exp-1", arguments={"alarm_id": "A-1"}, iat_offset=-200, ttl=60)
                        exp_res = await client.session.call_tool(
                            "ack_alarm",
                            {"alarm_id": "A-1"},
                            meta={"app/delegation": alice_tok, "app/operation_id": "op-exp-1", "app/confirmation": expired_conf},
                        )
                        assert exp_res.is_error is True
                        assert exp_res.meta["app/tool_error"]["code"] == PublicErrorCode.CONFIRMATION_INVALID.value

                        # 6. Valid confirmation -> succeeds once, exact replay -> CONFIRMATION_INVALID / not_sent.
                        valid_conf = _make_confirmation(operation_id="op-ok-1", arguments={"alarm_id": "A-100"})
                        ok_res = await client.session.call_tool(
                            "ack_alarm",
                            {"alarm_id": "A-100"},
                            meta={"app/delegation": alice_tok, "app/operation_id": "op-ok-1", "app/confirmation": valid_conf},
                        )
                        assert ok_res.is_error is False
                        assert ok_res.structured_content["status"] == "acked"
                        assert ("A-100", "op-ok-1") in upstream_writes

                        replay_res = await client.session.call_tool(
                            "ack_alarm",
                            {"alarm_id": "A-100"},
                            meta={"app/delegation": alice_tok, "app/operation_id": "op-ok-1", "app/confirmation": valid_conf},
                        )
                        assert replay_res.is_error is True
                        assert replay_res.meta["app/tool_error"]["code"] == PublicErrorCode.CONFIRMATION_INVALID.value
                        assert replay_res.meta["app/tool_error"]["execution_state"] == "not_sent"

                        # 7. Downstream failure AFTER dispatch -> INTERNAL_ERROR / unknown AND jti NOT rolled back!
                        fail_args = {"alarm_id": "A-200", "mode": "fail_after_dispatch"}
                        fail_conf = _make_confirmation(operation_id="op-fail-1", arguments=fail_args)
                        fail_res = await client.session.call_tool(
                            "ack_alarm",
                            fail_args,
                            meta={"app/delegation": alice_tok, "app/operation_id": "op-fail-1", "app/confirmation": fail_conf},
                        )
                        assert fail_res.is_error is True
                        assert fail_res.meta["app/tool_error"]["code"] == PublicErrorCode.INTERNAL_ERROR.value
                        assert fail_res.meta["app/tool_error"]["execution_state"] == "unknown"
                        replay_after_fail = await client.session.call_tool(
                            "ack_alarm",
                            fail_args,
                            meta={"app/delegation": alice_tok, "app/operation_id": "op-fail-1", "app/confirmation": fail_conf},
                        )
                        assert replay_after_fail.is_error is True
                        assert replay_after_fail.meta["app/tool_error"]["code"] == PublicErrorCode.CONFIRMATION_INVALID.value

                        # 8. OperationConflictError -> OPERATION_CONFLICT / not_sent with business_code.
                        conflict_args = {"alarm_id": "A-300", "mode": "conflict"}
                        conflict_conf = _make_confirmation(operation_id="op-conf-1", arguments=conflict_args)
                        conf_res = await client.session.call_tool(
                            "ack_alarm",
                            conflict_args,
                            meta={"app/delegation": alice_tok, "app/operation_id": "op-conf-1", "app/confirmation": conflict_conf},
                        )
                        assert conf_res.is_error is True
                        assert conf_res.meta["app/tool_error"]["code"] == PublicErrorCode.OPERATION_CONFLICT.value
                        assert conf_res.meta["app/tool_error"]["execution_state"] == "not_sent"
                        assert conf_res.meta["app/tool_error"]["business_code"] == "OP_DUP"

                        # 9. before_http write guards: unmarked HTTP -> ACCESS_DENIED / not_sent; double HTTP write -> ACCESS_DENIED / unknown; no write dispatched -> INTERNAL_ERROR / not_sent.
                        no_mark_args = {"alarm_id": "A-301", "mode": "no_mark"}
                        no_mark_res = await client.session.call_tool(
                            "ack_alarm",
                            no_mark_args,
                            meta={
                                "app/delegation": alice_tok,
                                "app/operation_id": "op-nm-1",
                                "app/confirmation": _make_confirmation(operation_id="op-nm-1", arguments=no_mark_args),
                            },
                        )
                        assert no_mark_res.is_error is True
                        assert no_mark_res.meta["app/tool_error"]["code"] == PublicErrorCode.ACCESS_DENIED.value
                        assert no_mark_res.meta["app/tool_error"]["execution_state"] == "not_sent"

                        dbl_args = {"alarm_id": "A-302", "mode": "double_write"}
                        dbl_res = await client.session.call_tool(
                            "ack_alarm",
                            dbl_args,
                            meta={
                                "app/delegation": alice_tok,
                                "app/operation_id": "op-dbl-1",
                                "app/confirmation": _make_confirmation(operation_id="op-dbl-1", arguments=dbl_args),
                            },
                        )
                        assert dbl_res.is_error is True
                        assert dbl_res.meta["app/tool_error"]["code"] == PublicErrorCode.ACCESS_DENIED.value
                        assert dbl_res.meta["app/tool_error"]["execution_state"] == "unknown"

                        no_write_args = {"alarm_id": "A-303", "mode": "no_write"}
                        no_write_res = await client.session.call_tool(
                            "ack_alarm",
                            no_write_args,
                            meta={
                                "app/delegation": alice_tok,
                                "app/operation_id": "op-nw-1",
                                "app/confirmation": _make_confirmation(operation_id="op-nw-1", arguments=no_write_args),
                            },
                        )
                        assert no_write_res.is_error is True
                        assert no_write_res.meta["app/tool_error"]["code"] == PublicErrorCode.INTERNAL_ERROR.value
                        assert no_write_res.meta["app/tool_error"]["execution_state"] == "not_sent"

                        # 10. Low-risk direct write: requires app/operation_id, NO app/confirmation required, on_write_dispatch single-write guard active!
                        direct_missing_op = await client.session.call_tool(
                            "tag_alarm",
                            {"alarm_id": "A-400"},
                            meta={"app/delegation": alice_tok},
                        )
                        assert direct_missing_op.is_error is True
                        assert direct_missing_op.meta["app/tool_error"]["code"] == PublicErrorCode.INVALID_ARGUMENT.value

                        direct_ok = await client.session.call_tool(
                            "tag_alarm",
                            {"alarm_id": "A-400"},
                            meta={"app/delegation": alice_tok, "app/operation_id": "op-tag-1"},
                        )
                        assert direct_ok.is_error is False
                        assert direct_ok.structured_content["status"] == "tagged"

                        direct_dbl = await client.session.call_tool(
                            "tag_alarm",
                            {"alarm_id": "A-401", "double_write": True},
                            meta={"app/delegation": alice_tok, "app/operation_id": "op-tag-2"},
                        )
                        assert direct_dbl.is_error is True
                        assert direct_dbl.meta["app/tool_error"]["code"] == PublicErrorCode.ACCESS_DENIED.value
                        assert direct_dbl.meta["app/tool_error"]["execution_state"] == "unknown"

                        # 11. Auto-registered get_operation_receipt: owner hit vs cross-user miss.
                        rcpt_hit = await client.session.call_tool(
                            "get_operation_receipt",
                            {"operation_id": "op-ok-1"},
                            meta={"app/delegation": alice_tok},
                        )
                        assert rcpt_hit.is_error is False
                        assert rcpt_hit.structured_content["found"] is True
                        assert rcpt_hit.structured_content["receipt"]["business_reference"] == "ACK-A-100"

                        rcpt_bob = await client.session.call_tool(
                            "get_operation_receipt",
                            {"operation_id": "op-ok-1"},
                            meta={"app/delegation": bob_tok},
                        )
                        assert rcpt_bob.is_error is False
                        assert rcpt_bob.structured_content["found"] is False
                        assert rcpt_bob.structured_content["receipt"] is None

                # 12. Audit table verification: log_tool_audit populated, t_write_operation empty, zero JWT leaks.
                async with app.state.business_transaction() as conn:
                    audit_rows = [dict(row._mapping) for row in (await conn.execute(sa.select(audits))).fetchall()]
                    write_rows = (await conn.execute(sa.select(writes))).fetchall()
                assert write_rows == []
                assert any(
                    r["source"] == "mcp_inbound"
                    and r["tool_name"] == "ack_alarm"
                    and r["effect"] == "write"
                    and r["confirmation_mode"] == "confirm"
                    and r["operation_id"] == "op-ok-1"
                    and r["outcome"] == "success"
                    and r["upstream_state"] == "completed"
                    for r in audit_rows
                )
                assert any(
                    r["source"] == "mcp_inbound"
                    and r["tool_name"] == "tag_alarm"
                    and r["effect"] == "write"
                    and r["confirmation_mode"] == "direct"
                    and r["operation_id"] == "op-tag-1"
                    and r["outcome"] == "success"
                    for r in audit_rows
                )
                assert any(
                    r["source"] == "mcp_inbound"
                    and r["tool_name"] == "get_operation_receipt"
                    and r["effect"] == "read"
                    and r["operation_id"] == "op-ok-1"
                    and r["outcome"] == "success"
                    for r in audit_rows
                )
                server_logs = "\n".join(
                    rec.getMessage() for rec in caplog.records if not rec.name.startswith("mcp.client.")
                )
                serialized = str(audit_rows) + server_logs
                assert "eyJ" not in serialized
                assert BEARER not in serialized
            finally:
                server.should_exit = True
                await serve_task

    asyncio.run(scenario())


def test_mcp_confirmation_jti_replay_across_two_app_instances_and_cancellation():
    from contextlib import asynccontextmanager
    from pathlib import Path
    import tempfile
    from sqlalchemy.ext.asyncio import create_async_engine
    from app.framework.agentscope.schema import sdk_schema
    from app.framework.db.sqlite import sqlite_database

    async def scenario():
        access = TestAccess()
        slow_started = asyncio.Event()
        slow_gate = asyncio.Event()
        business1, _, _ = _build_write_business(access, slow_started=slow_started, slow_gate=slow_gate)
        business2, _, _ = _build_write_business(access)
        env = {
            "APP_ENV": "local",
            "AGENT_MCP_SERVICE_ENABLED": "true",
            "AGENT_MCP_SERVICE_NAME": "equip-svc",
            "AGENT_MCP_BEARER_TOKEN": BEARER,
            "AGENT_MCP_DELEGATION_SECRET": SECRET,
            "AGENT_MCP_ALLOWED_HOSTS": "127.0.0.1,127.0.0.1:*,localhost,localhost:*",
        }
        with tempfile.TemporaryDirectory() as tmpdir, model_environment(None, **env):
            db_path = Path(tmpdir) / "shared.sqlite3"
            async with sqlite_database(sdk_schema().metadata, db_path) as (engine1, url):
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

                    app1 = create_app(business=business1, database=db1)
                    app2 = create_app(business=business2, database=db2)
                    server1, port1, task1 = _run_uvicorn_in_background(app1)
                    await _wait_server_started(server1)
                    server2, port2, task2 = _run_uvicorn_in_background(app2)
                    await _wait_server_started(server2)
                    try:
                        headers = {"Authorization": f"Bearer {BEARER}"}
                        alice_tok = _make_delegation(aud="equip-svc", sub="alice")

                        # 1. Consume confirmation token on instance 1, replay on instance 2 sharing the same SQLite DB!
                        shared_conf = _make_confirmation(operation_id="op-shared-1", arguments={"alarm_id": "A-500"})
                        async with httpx2.AsyncClient(headers=headers, trust_env=False) as http1:
                            async with Client(
                                streamable_http_client(f"http://127.0.0.1:{port1}/mcp", http_client=http1),
                                mode="auto",
                            ) as c1:
                                r1 = await c1.session.call_tool(
                                    "ack_alarm",
                                    {"alarm_id": "A-500"},
                                    meta={"app/delegation": alice_tok, "app/operation_id": "op-shared-1", "app/confirmation": shared_conf},
                                )
                                assert r1.is_error is False

                        async with httpx2.AsyncClient(headers=headers, trust_env=False) as http2:
                            async with Client(
                                streamable_http_client(f"http://127.0.0.1:{port2}/mcp", http_client=http2),
                                mode="auto",
                            ) as c2:
                                r2 = await c2.session.call_tool(
                                    "ack_alarm",
                                    {"alarm_id": "A-500"},
                                    meta={"app/delegation": alice_tok, "app/operation_id": "op-shared-1", "app/confirmation": shared_conf},
                                )
                                assert r2.is_error is True
                                assert r2.meta["app/tool_error"]["code"] == PublicErrorCode.CONFIRMATION_INVALID.value
                                assert r2.meta["app/tool_error"]["execution_state"] == "not_sent"

                        # 2. Cancel an in-flight write on instance 1 after JTI consumption -> JTI stays consumed on instance 2!
                        cancel_args = {"alarm_id": "A-501", "mode": "slow"}
                        cancel_conf = _make_confirmation(operation_id="op-cancel-1", arguments=cancel_args)
                        async with httpx2.AsyncClient(headers=headers, trust_env=False) as http1:
                            async with Client(
                                streamable_http_client(f"http://127.0.0.1:{port1}/mcp", http_client=http1),
                                mode="auto",
                            ) as c1:
                                call_task = asyncio.create_task(
                                    c1.session.call_tool(
                                        "ack_alarm",
                                        cancel_args,
                                        meta={"app/delegation": alice_tok, "app/operation_id": "op-cancel-1", "app/confirmation": cancel_conf},
                                    )
                                )
                                await asyncio.wait_for(slow_started.wait(), timeout=5.0)
                                call_task.cancel()
                                with pytest.raises(asyncio.CancelledError):
                                    await call_task
                        slow_gate.set()

                        async with httpx2.AsyncClient(headers=headers, trust_env=False) as http2:
                            async with Client(
                                streamable_http_client(f"http://127.0.0.1:{port2}/mcp", http_client=http2),
                                mode="auto",
                            ) as c2:
                                r_replay = await c2.session.call_tool(
                                    "ack_alarm",
                                    cancel_args,
                                    meta={"app/delegation": alice_tok, "app/operation_id": "op-cancel-1", "app/confirmation": cancel_conf},
                                )
                                assert r_replay.is_error is True
                                assert r_replay.meta["app/tool_error"]["code"] == PublicErrorCode.CONFIRMATION_INVALID.value
                    finally:
                        slow_gate.set()
                        server1.should_exit = True
                        server2.should_exit = True
                        await asyncio.gather(task1, task2)
                finally:
                    await engine2.dispose()

    asyncio.run(scenario())


def test_check_production_and_custom_verifier_enforce_receipt_provider_and_confirmation_secret(monkeypatch):
    from app.bootstrap import check_production
    from app.extensions import OperationKey, Preview, WriteOperation
    from app.framework.config.health import CheckError
    from app.framework.config.settings import PROJECT
    from app.framework.mcp_service.config import load_mcp_service_settings

    write_op = WriteOperation(
        identify=lambda ctx: OperationKey("alarm.ack", str(ctx.arguments["alarm_id"])),
        describe=lambda ctx: Preview("确认报警", str(ctx.arguments["alarm_id"]), {}, "确认报警"),
    )

    @tool_policy(write_op)
    async def prod_write(alarm_id: str) -> WriteAckResult:
        """Write tool for production preflight check."""
        raise NotImplementedError

    access = TestAccess()
    bad_business = replace(application, access=access.policy, exposed_mcp_tools=(prod_write,), mcp_receipt_provider=None)
    monkeypatch.setattr("app.bootstrap.application", bad_business)
    monkeypatch.setattr("app.bootstrap.settings.APP_ENV", "production")
    monkeypatch.setenv("AGENT_AUTH_MODE", "required")
    with pytest.raises(CheckError, match="invalid app.business.application"):
        check_production(PROJECT["name"], PROJECT["version"])

    # Custom delegation verifier still requires AGENT_MCP_DELEGATION_SECRET when confirm-mode write tools are exposed.
    with pytest.raises(ValueError, match="AGENT_MCP_DELEGATION_SECRET"):
        load_mcp_service_settings(
            {"AGENT_MCP_SERVICE_ENABLED": "true"},
            app_env="local",
            app_name="equip-svc",
            api_prefix="/api",
            has_custom_verifier=True,
            requires_confirmation_secret=True,
        )


def test_serve_cli_non_loopback_host_enforces_bearer_and_allowed_hosts_in_local(monkeypatch):
    """R03: Passing --host 0.0.0.0 in APP_ENV=local (without SERVER_HOST env) must enforce Bearer and Allowed Hosts."""
    from app.bootstrap import create_app

    secret = "s" * 32
    access = TestAccess()
    business = _build_demo_business(access)
    monkeypatch.setattr("app.bootstrap.settings.APP_ENV", "local")
    monkeypatch.delenv("SERVER_HOST", raising=False)
    monkeypatch.delenv("SERVER_PORT", raising=False)
    monkeypatch.setenv("AGENT_MCP_SERVICE_ENABLED", "true")
    monkeypatch.setenv("AGENT_MCP_DELEGATION_SECRET", secret)
    monkeypatch.delenv("AGENT_MCP_BEARER_TOKEN", raising=False)
    monkeypatch.delenv("AGENT_MCP_ALLOWED_HOSTS", raising=False)

    # Missing Bearer on explicit server_host="0.0.0.0" must fail startup even in local env.
    with pytest.raises(ValueError, match="AGENT_MCP_BEARER_TOKEN"):
        with TestClient(create_app(business=business, server_host="0.0.0.0", server_port=8000)):
            pass

    # Setting Bearer but still missing AGENT_MCP_ALLOWED_HOSTS on 0.0.0.0 must also fail.
    monkeypatch.setenv("AGENT_MCP_BEARER_TOKEN", "strong-bearer-token-1234")
    with pytest.raises(ValueError, match="AGENT_MCP_ALLOWED_HOSTS"):
        with TestClient(create_app(business=business, server_host="0.0.0.0", server_port=8000)):
            pass


def test_mcp_server_access_policy_bridge_rejects_bare_permit_and_handles_permission_error_and_timeout():
    """R02: End-to-end /mcp check for bare Permit(), PermissionError, invalid Permit, and access timeout."""
    from app.extensions import AccessPolicy, Permit

    secret = "t" * 32
    bearer = "server-bearer-token-9999"

    @tool_policy(ReadOnly())
    async def bridged_read(code: str) -> AlarmSingle:
        """Read tool relying on BusinessApp.access.decide."""
        return AlarmSingle(
            alarm=AlarmRow(alarm_id=code, site="plant-a"),
            result_meta=build_result_meta(sources=[ResultSource(code="mes", name="MES")], data_time=None),
        )

    mode = {"value": "bare"}

    async def decide(_login, _target):
        val = mode["value"]
        if val == "bare":
            return Permit()
        if val == "permission_error":
            raise PermissionError("denied")
        if val == "invalid":
            return Permit(public=True, scope_ref="conflict")
        if val == "timeout":
            await asyncio.sleep(0.5)
            return Permit(public=True)
        return Permit(scope_ref="plant-a")

    async def resolve(_req):
        return None

    business = replace(
        application,
        access=AccessPolicy(resolve=resolve, decide=decide),
        exposed_mcp_tools=(bridged_read,),
    )

    async def scenario():
        with model_environment(
            None,
            AGENT_MCP_SERVICE_ENABLED="true",
            AGENT_MCP_BEARER_TOKEN=bearer,
            AGENT_MCP_DELEGATION_SECRET=secret,
            AGENT_ACCESS_TIMEOUT_SECONDS="0.05",
        ) as database:
            app = create_app(business=business, database=database)
            server, port, serve_task = _run_uvicorn_in_background(app)
            try:
                await _wait_server_started(server)
                headers = {"Authorization": f"Bearer {bearer}"}
                tok = _make_delegation(secret=secret, sub="alice")
                async with httpx2.AsyncClient(headers=headers, trust_env=False) as http_client:
                    async with Client(
                        streamable_http_client(f"http://127.0.0.1:{port}/mcp", http_client=http_client),
                        mode="auto",
                    ) as client:
                        mode["value"] = "bare"
                        r_bare = await client.session.call_tool("bridged_read", {"code": "A-1"}, meta={"app/delegation": tok})
                        assert r_bare.is_error is True
                        assert r_bare.meta["app/tool_error"]["code"] == PublicErrorCode.ACCESS_DENIED.value

                        mode["value"] = "permission_error"
                        r_perm = await client.session.call_tool("bridged_read", {"code": "A-1"}, meta={"app/delegation": tok})
                        assert r_perm.is_error is True
                        assert r_perm.meta["app/tool_error"]["code"] == PublicErrorCode.ACCESS_DENIED.value

                        mode["value"] = "invalid"
                        r_inv = await client.session.call_tool("bridged_read", {"code": "A-1"}, meta={"app/delegation": tok})
                        assert r_inv.is_error is True
                        assert r_inv.meta["app/tool_error"]["code"] == PublicErrorCode.INTERNAL_ERROR.value

                        mode["value"] = "timeout"
                        r_to = await client.session.call_tool("bridged_read", {"code": "A-1"}, meta={"app/delegation": tok})
                        assert r_to.is_error is True
                        assert r_to.meta["app/tool_error"]["code"] == PublicErrorCode.DEPENDENCY_TIMEOUT.value

                        mode["value"] = "ok"
                        r_ok = await client.session.call_tool("bridged_read", {"code": "A-1"}, meta={"app/delegation": tok})
                        assert r_ok.is_error is False
                        assert r_ok.structured_content["alarm"]["alarm_id"] == "A-1"
            finally:
                server.should_exit = True
                await serve_task

    asyncio.run(scenario())


