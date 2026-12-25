"""Integration tests for embedded /mcp server security, isolation, 7-stage read-only pipeline, audit, and shutdown."""
from __future__ import annotations

import asyncio
import logging
import socket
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
            "scopes": list(scopes or ()),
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

