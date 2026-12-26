"""Tests for unified Nacos MCP publishing, protocol round-trip, conflict protection, and degradation."""
from __future__ import annotations

import asyncio
import os
import time
import unittest
from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import UTC, datetime
from typing import Literal
from unittest.mock import AsyncMock, Mock, patch

import httpx2
import jwt
from mcp import Client
from mcp.client.streamable_http import streamable_http_client
from pydantic import BaseModel, ConfigDict
from v2.nacos import NacosException
from v2.nacos.ai.model.mcp.mcp import (
    McpEndpointInfo,
    McpServerDetailInfo,
    McpToolMeta,
)
from v2.nacos.common.nacos_exception import NOT_FOUND

from app.bootstrap import application, create_app
from app.framework.config.settings import NacosSettings
from app.framework.extensions import (
    AccessPolicy,
    Branding,
    BusinessApp,
    ReadOnly,
    ResultMeta,
    ResultSource,
    build_result_meta,
    tool_policy,
)
from app.framework.mcp_service import compile_exposed_tools, load_mcp_service_settings
from app.framework.mcp_service.nacos_publisher import MCPNacosPublisher, MCPNacosRegistrationError
from app.framework.tools.mcp_transport import contracts_match
from app.framework.tools.nacos import Binding, NacosRegistry
from app.serve import AgentServer
from support.access import TestAccess
from support.runs import model_environment


class _AlarmFilter(BaseModel):
    model_config = ConfigDict(extra="forbid")
    severity: Literal["high", "medium", "low"]
    line_code: str


class _ChangedAlarmFilter(BaseModel):
    model_config = ConfigDict(extra="forbid")
    severity: Literal["critical", "high", "medium", "low"]
    line_code: str


class _AlarmItem(BaseModel):
    model_config = ConfigDict(extra="forbid")
    alarm_id: str
    severity: Literal["high", "medium", "low"]


class _AlarmResult(BaseModel):
    model_config = ConfigDict(extra="forbid")
    items: list[_AlarmItem]
    result_meta: ResultMeta


@tool_policy(ReadOnly())
async def query_alarms(filters: _AlarmFilter, limit: int = 10) -> _AlarmResult:
    """Query active equipment alarms by nested filter."""
    return _AlarmResult(
        items=[_AlarmItem(alarm_id="A-1", severity=filters.severity)],
        result_meta=build_result_meta(
            sources=[ResultSource(code="equipment", name="Equipment")],
            data_time=datetime(2026, 12, 25, 10, 0, tzinfo=UTC),
        ),
    )


@tool_policy(ReadOnly())
async def ping_equipment(unit_id: str) -> _AlarmResult:
    """Ping one equipment unit."""
    return _AlarmResult(
        items=[_AlarmItem(alarm_id=unit_id, severity="low")],
        result_meta=build_result_meta(
            sources=[ResultSource(code="equipment", name="Equipment")],
            data_time=datetime(2026, 12, 25, 10, 0, tzinfo=UTC),
        ),
    )


class InMemoryNacosAIHub:
    """In-memory Nacos 3.x AI server simulating release, endpoint registration, query, and deregister."""

    def __init__(self) -> None:
        self.records: dict[tuple[str, str, str], dict] = {}
        self.endpoints: dict[tuple[str, str, str], list[tuple[str, int]]] = {}
        self.release_calls: list[tuple[str, str, str]] = []
        self.register_calls: list[tuple[str, str, str, int]] = []
        self.deregister_calls: list[tuple[str, str, str, int]] = []
        self.closed_clients: int = 0
        self.redo_closed: int = 0
        self.deregister_error: Exception | None = None
        self.shutdown_error: Exception | None = None
        self.get_error: Exception | None = None
        self.start_error: Exception | None = None
        self.created_configs: list = []

    def client_factory(self):
        hub = self

        def factory(config):
            hub.created_configs.append(config)
            return _FakeNacosAIClient(hub, config)

        return factory

    def build_detail(self, namespace: str, name: str, version: str) -> McpServerDetailInfo:
        entry = self.records[(namespace, name, version)]
        server_spec = entry["server_spec"]
        tool_spec = entry["tool_spec"]
        remote_cfg = server_spec.remoteServerConfig
        export_path = remote_cfg.exportPath if remote_cfg and remote_cfg.exportPath else "/mcp"
        scheme = "http"
        if remote_cfg and remote_cfg.frontEndpointConfigList:
            first = remote_cfg.frontEndpointConfigList[0]
            if first.protocol:
                scheme = first.protocol
            if first.path:
                export_path = first.path
        eps = [
            McpEndpointInfo(protocol=scheme, address=host, port=port, path=export_path)
            for host, port in self.endpoints.get((namespace, name, version), [])
        ]
        return McpServerDetailInfo(
            name=server_spec.name,
            namespaceId=namespace,
            protocol=server_spec.protocol,
            frontProtocol=server_spec.frontProtocol,
            description=server_spec.description,
            versionDetail=server_spec.versionDetail,
            version=server_spec.versionDetail.version if server_spec.versionDetail else version,
            remoteServerConfig=remote_cfg,
            enabled=server_spec.enabled,
            status=server_spec.status,
            toolSpec=tool_spec,
            frontendEndpoints=eps,
            backendEndpoints=eps,
        )


class _FakeRedoService:
    def __init__(self, hub: InMemoryNacosAIHub) -> None:
        self._hub = hub

    async def start_redo_task(self) -> None:
        return None

    async def close_client(self) -> None:
        self._hub.redo_closed += 1


class _FakeGrpcProxy:
    def __init__(self, hub: InMemoryNacosAIHub, namespace: str) -> None:
        self._hub = hub
        self._namespace = namespace
        self.redo_service = _FakeRedoService(hub)
        self.rpc_client = Mock()
        self.rpc_client.is_running = Mock(return_value=True)
        self.rpc_client.register_connection_listener = AsyncMock()
        self.nacos_server_connector = Mock()
        self.nacos_server_connector.auth_client = Mock(http_agent=Mock())

    async def deregister_mcp_server_endpoint(self, mcp_name: str, address: str, port: int) -> None:
        if self._hub.deregister_error is not None:
            raise self._hub.deregister_error
        self._hub.deregister_calls.append((self._namespace, mcp_name, address, port))
        for key, items in list(self._hub.endpoints.items()):
            ns, name, _ver = key
            if ns == self._namespace and name == mcp_name:
                self._hub.endpoints[key] = [ep for ep in items if ep != (address, port)]


class _FakeNacosAIClient:
    def __init__(self, hub: InMemoryNacosAIHub, config) -> None:
        self._hub = hub
        self.config = config
        self.namespace_id = config.namespace_id or "public"
        self.grpc_client_proxy = _FakeGrpcProxy(hub, self.namespace_id)

    async def start(self) -> None:
        if self._hub.start_error is not None:
            raise self._hub.start_error

    async def shutdown(self) -> None:
        self._hub.closed_clients += 1
        if self._hub.shutdown_error is not None:
            raise self._hub.shutdown_error

    async def get_mcp_server(self, param) -> McpServerDetailInfo:
        if self._hub.get_error is not None:
            raise self._hub.get_error
        key = (self.namespace_id, param.mcp_name, param.version)
        if key not in self._hub.records:
            raise NacosException(NOT_FOUND, "mcp server not found")
        return self._hub.build_detail(self.namespace_id, param.mcp_name, param.version)

    async def release_mcp_server(self, param) -> str:
        name = param.server_spec.name
        version = param.server_spec.versionDetail.version
        key = (self.namespace_id, name, version)
        self._hub.records[key] = {
            "server_spec": param.server_spec.model_copy(deep=True),
            "tool_spec": param.tool_spec.model_copy(deep=True),
            "endpoint_spec": param.mcp_endpoint_spec.model_copy(deep=True) if param.mcp_endpoint_spec else None,
        }
        self._hub.release_calls.append(key)
        return f"mcp-{name}-{version}"

    async def register_mcp_server_endpoint(self, param) -> None:
        key = (self.namespace_id, param.mcp_name, param.version)
        self._hub.register_calls.append((self.namespace_id, param.mcp_name, param.address, param.port))
        eps = self._hub.endpoints.setdefault(key, [])
        if (param.address, param.port) not in eps:
            eps.append((param.address, param.port))

    async def subscribe_mcp_server(self, param) -> McpServerDetailInfo:
        return await self.get_mcp_server(param)

    async def unsubscribe_mcp_server(self, param) -> None:
        return None


def _base_env(**overrides: str) -> dict[str, str]:
    env = {
        "NACOS_BASE_URL": "http://nacos.internal:8848/nacos",
        "NACOS_NAMESPACE_ID": "fab-prod",
        "NACOS_AUTH_MODE": "none",
        "AGENT_MCP_SERVICE_ENABLED": "true",
        "AGENT_MCP_SERVICE_NAME": "equipment-mcp",
        "AGENT_MCP_CONTRACT_VERSION": "2.4.0",
        "AGENT_MCP_DELEGATION_SECRET": "s" * 32,
        "AGENT_MCP_NACOS_ENABLED": "true",
        "AGENT_MCP_NACOS_REQUIRED": "false",
        "AGENT_MCP_NACOS_PUBLIC_HOST": "10.20.30.40",
        "AGENT_MCP_NACOS_ENDPOINT_PORT": "9100",
        "AGENT_MCP_NACOS_ENDPOINT_SCHEME": "https",
        "AGENT_MCP_ALLOWED_HOSTS": "10.20.30.40:*,127.0.0.1:*,localhost:*",
    }
    env.update(overrides)
    return env


def _compile_tools(*fns):
    from agentscope.app.storage import AgentData

    async def _resolve(_request):
        return None

    async def _decide(_login, _target):
        return None

    business = BusinessApp(
        AgentData(name="demo"),
        branding=Branding(name="demo", welcome="hello"),
        access=AccessPolicy(resolve=_resolve, decide=_decide),
        exposed_mcp_tools=tuple(fns),
    )
    return compile_exposed_tools(business)


class MCPNacosPublisherTests(unittest.IsolatedAsyncioTestCase):
    async def test_publish_and_consume_protocol_round_trip_decoupled_from_app_version(self):
        hub = InMemoryNacosAIHub()
        env = _base_env()
        compiled = _compile_tools(query_alarms)
        settings = load_mcp_service_settings(
            env,
            app_env="local",
            app_name="business-app-v9",
            api_prefix="/api",
            server_host="127.0.0.1",
            server_port=8000,
        )
        with patch.dict(os.environ, env, clear=True):
            nacos_settings = NacosSettings()
            publisher = MCPNacosPublisher(
                settings=settings,
                compiled_tools=compiled,
                nacos_settings=nacos_settings,
                ai_service_factory=hub.client_factory(),
            )
            status = await publisher.start()
            self.assertEqual(status, "ready")
            self.assertEqual(hub.release_calls, [("fab-prod", "equipment-mcp", "2.4.0")])
            self.assertEqual(hub.register_calls, [("fab-prod", "equipment-mcp", "10.20.30.40", 9100)])

            # Consume the exact stored record via outbound NacosRegistry.resolve()
            with patch("app.framework.tools.nacos.NacosAIService", side_effect=hub.client_factory()):
                async with NacosRegistry(nacos_settings) as registry:
                    await registry.watch_service(("fab-prod", "equipment-mcp", "2.4.0"), AsyncMock())
                    binding = Binding(
                        name="equipment-mcp",
                        version="2.4.0",
                        tools=frozenset({"query_alarms"}),
                        model_tools=frozenset({"query_alarms"}),
                        description="equipment",
                    )
                    endpoints = await registry.resolve(binding)
            self.assertEqual(len(endpoints), 1)
            endpoint = endpoints[0]
            self.assertEqual(endpoint.url, "https://10.20.30.40:9100/mcp")
            self.assertEqual(endpoint.transport, "streamable_http")
            self.assertIn("query_alarms", endpoint.schemas)
            self.assertTrue(contracts_match(endpoint.schemas["query_alarms"], compiled[0].to_mcp_tool().input_schema))

            # Verify Nacos client config reused NACOS_BASE_URL / NACOS_NAMESPACE_ID
            pub_config = hub.created_configs[0]
            self.assertEqual(pub_config.server_list, ["nacos.internal:8848"])
            self.assertEqual(pub_config.context_path, "/nacos")
            self.assertEqual(pub_config.namespace_id, "fab-prod")

            await publisher.close()
            self.assertEqual(hub.deregister_calls, [("fab-prod", "equipment-mcp", "10.20.30.40", 9100)])
            self.assertGreaterEqual(hub.redo_closed, 1)

    async def test_idempotent_same_version_registers_endpoint_without_re_releasing(self):
        hub = InMemoryNacosAIHub()
        env = _base_env()
        compiled = _compile_tools(query_alarms)
        settings_a = load_mcp_service_settings(
            env,
            app_env="local",
            app_name="app-a",
            api_prefix="/api",
            server_host="127.0.0.1",
            server_port=8000,
        )
        env_b = _base_env(
            AGENT_MCP_NACOS_PUBLIC_HOST="10.20.30.41",
            AGENT_MCP_NACOS_ENDPOINT_PORT="9101",
            AGENT_MCP_ALLOWED_HOSTS="10.20.30.41:9101,127.0.0.1:*,localhost:*",
        )
        settings_b = load_mcp_service_settings(
            env_b,
            app_env="local",
            app_name="app-a",
            api_prefix="/api",
            server_host="127.0.0.1",
            server_port=8000,
        )
        with patch.dict(os.environ, env, clear=True):
            nacos_settings = NacosSettings()
        pub_a = MCPNacosPublisher(
            settings=settings_a,
            compiled_tools=compiled,
            nacos_settings=nacos_settings,
            ai_service_factory=hub.client_factory(),
        )
        pub_b = MCPNacosPublisher(
            settings=settings_b,
            compiled_tools=compiled,
            nacos_settings=nacos_settings,
            ai_service_factory=hub.client_factory(),
        )
        self.assertEqual(await pub_a.start(), "ready")
        self.assertEqual(len(hub.release_calls), 1)
        self.assertEqual(await pub_b.start(), "ready")
        # Must NOT overwrite remote definition when contract matches
        self.assertEqual(len(hub.release_calls), 1)
        self.assertEqual(
            hub.endpoints[("fab-prod", "equipment-mcp", "2.4.0")],
            [("10.20.30.40", 9100), ("10.20.30.41", 9101)],
        )
        await pub_a.close()
        await pub_b.close()

    async def test_conflict_protection_never_overwrites_on_protocol_path_or_schema_mismatch(self):
        base_compiled = _compile_tools(query_alarms)
        env = _base_env()
        settings = load_mcp_service_settings(
            env,
            app_env="local",
            app_name="app",
            api_prefix="/api",
            server_host="127.0.0.1",
            server_port=8000,
        )
        with patch.dict(os.environ, env, clear=True):
            nacos_settings = NacosSettings()

        @tool_policy(ReadOnly())
        async def query_alarms_changed(filters: _ChangedAlarmFilter, limit: int = 10) -> _AlarmResult:
            """Query active equipment alarms with altered enum."""
            return _AlarmResult(
                items=[],
                result_meta=ResultMeta(
                    request_id="req-2",
                    source=ResultSource(system="equipment", endpoint="alarms"),
                ),
            )

        query_alarms_changed.__name__ = "query_alarms"
        changed_compiled = _compile_tools(query_alarms_changed)

        scenarios = ("protocol", "frontProtocol", "exportPath", "nested_enum")
        for scenario in scenarios:
            with self.subTest(scenario=scenario):
                hub = InMemoryNacosAIHub()
                first = MCPNacosPublisher(
                    settings=settings,
                    compiled_tools=base_compiled,
                    nacos_settings=nacos_settings,
                    ai_service_factory=hub.client_factory(),
                )
                self.assertEqual(await first.start(), "ready")
                await first.close()

                key = ("fab-prod", "equipment-mcp", "2.4.0")
                if scenario == "protocol":
                    hub.records[key]["server_spec"].protocol = "mcp-sse"
                elif scenario == "frontProtocol":
                    hub.records[key]["server_spec"].frontProtocol = "mcp-sse"
                elif scenario == "exportPath":
                    hub.records[key]["server_spec"].remoteServerConfig.exportPath = "/sse"
                    hub.records[key]["server_spec"].remoteServerConfig.frontEndpointConfigList[0].path = "/sse"

                snapshot_before = hub.records[key]["server_spec"].model_dump(), hub.records[key]["tool_spec"].model_dump()
                releases_before = len(hub.release_calls)
                registers_before = len(hub.register_calls)

                second = MCPNacosPublisher(
                    settings=settings,
                    compiled_tools=changed_compiled if scenario == "nested_enum" else base_compiled,
                    nacos_settings=nacos_settings,
                    ai_service_factory=hub.client_factory(),
                )
                status = await second.start()
                self.assertEqual(status, "conflict")
                self.assertEqual(len(hub.release_calls), releases_before)
                self.assertEqual(len(hub.register_calls), registers_before)
                self.assertEqual(
                    (hub.records[key]["server_spec"].model_dump(), hub.records[key]["tool_spec"].model_dump()),
                    snapshot_before,
                )
                await second.close()

    async def test_conflict_on_added_removed_or_disabled_tools_never_overwrites(self):
        env = _base_env()
        settings = load_mcp_service_settings(
            env,
            app_env="local",
            app_name="app",
            api_prefix="/api",
            server_host="127.0.0.1",
            server_port=8000,
        )
        with patch.dict(os.environ, env, clear=True):
            nacos_settings = NacosSettings()

        one_tool = _compile_tools(query_alarms)
        two_tools = _compile_tools(query_alarms, ping_equipment)

        for scenario in ("added_local_tool", "removed_local_tool", "remote_tool_disabled"):
            with self.subTest(scenario=scenario):
                hub = InMemoryNacosAIHub()
                initial = two_tools if scenario == "removed_local_tool" else one_tool
                first = MCPNacosPublisher(
                    settings=settings,
                    compiled_tools=initial,
                    nacos_settings=nacos_settings,
                    ai_service_factory=hub.client_factory(),
                )
                self.assertEqual(await first.start(), "ready")
                await first.close()

                key = ("fab-prod", "equipment-mcp", "2.4.0")
                if scenario == "remote_tool_disabled":
                    hub.records[key]["tool_spec"].toolsMeta["query_alarms"] = McpToolMeta(enabled=False)

                candidate = two_tools if scenario == "added_local_tool" else one_tool
                releases_before = len(hub.release_calls)
                registers_before = len(hub.register_calls)
                second = MCPNacosPublisher(
                    settings=settings,
                    compiled_tools=candidate,
                    nacos_settings=nacos_settings,
                    ai_service_factory=hub.client_factory(),
                )
                self.assertEqual(await second.start(), "conflict")
                self.assertEqual(len(hub.release_calls), releases_before)
                self.assertEqual(len(hub.register_calls), registers_before)
                await second.close()


def _make_delegation_token(*, secret: str, aud: str, sub: str = "alice") -> str:
    now = int(time.time())
    return jwt.encode(
        {
            "typ": "delegation",
            "iss": "agent-service-template",
            "aud": aud,
            "sub": sub,
            "sub_type": "user",
            "app": "caller-agent",
            "scope": [],
            "iat": now - 5,
            "exp": now + 120,
        },
        secret,
        algorithm="HS256",
    )


def _demo_business_with_tools(access: TestAccess, *fns) -> BusinessApp:
    return replace(
        application,
        access=access.policy,
        exposed_mcp_tools=tuple(fns),
    )


class MCPServiceNacosAppIntegrationTests(unittest.IsolatedAsyncioTestCase):
    async def test_app_degrades_on_nacos_error_and_conflict_while_serving_direct_mcp_calls(self):
        import socket

        for scenario, expected_status in (("error", "error"), ("conflict", "conflict")):
            with self.subTest(scenario=scenario):
                hub = InMemoryNacosAIHub()
                env = _base_env(
                    AGENT_AUTH_MODE="development",
                    AGENT_MCP_BEARER_TOKEN="service-bearer-token-0123456789",
                    AGENT_MCP_NACOS_REQUIRED="false",
                )
                if scenario == "error":
                    hub.start_error = ConnectionError("nacos unreachable")
                else:
                    # Pre-populate conflicting contract under the same (service_name, contract_version)
                    with patch.dict(os.environ, env, clear=True):
                        pre_settings = load_mcp_service_settings(
                            env,
                            app_env="local",
                            app_name="demo",
                            api_prefix="/api",
                            server_host="127.0.0.1",
                            server_port=8000,
                        )
                        pre = MCPNacosPublisher(
                            settings=pre_settings,
                            compiled_tools=_compile_tools(ping_equipment),
                            nacos_settings=NacosSettings(),
                            ai_service_factory=hub.client_factory(),
                        )
                        self.assertEqual(await pre.start(), "ready")
                        await pre.close()

                access = TestAccess()
                business = _demo_business_with_tools(access, query_alarms)

                with (
                    model_environment(None, **env) as database,
                    patch("app.framework.tools.nacos_sdk.NacosAIService", side_effect=hub.client_factory()),
                ):
                    app = create_app(business=business, database=database)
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

                    serve_task = asyncio.create_task(_serve())
                    try:
                        for _ in range(150):
                            if server.started:
                                break
                            await asyncio.sleep(0.02)
                        self.assertTrue(server.started)

                        base_url = f"http://127.0.0.1:{port}"
                        async with httpx2.AsyncClient(base_url=base_url) as client:
                            health = await client.get("/api/health")
                            self.assertEqual(health.status_code, 200)
                            body = health.json()
                            self.assertEqual(
                                body["mcp_service"],
                                {"enabled": True, "ready": True, "nacos_status": expected_status},
                            )

                        # Direct /mcp static calls must still succeed despite Nacos degradation
                        headers = {"Authorization": "Bearer service-bearer-token-0123456789"}
                        async with httpx2.AsyncClient(headers=headers) as http_client:
                            async with Client(
                                streamable_http_client(f"{base_url}/mcp", http_client=http_client),
                                mode="auto",
                            ) as mcp_client:
                                listed = await mcp_client.list_tools()
                                self.assertEqual([t.name for t in listed.tools], ["query_alarms"])
                                delegation = _make_delegation_token(secret="s" * 32, aud="equipment-mcp")
                                result = await mcp_client.session.call_tool(
                                    "query_alarms",
                                    {"filters": {"severity": "high", "line_code": "L1"}, "limit": 5},
                                    meta={"app/delegation": delegation},
                                )
                                self.assertFalse(result.is_error)
                                self.assertEqual(result.structured_content["items"][0]["severity"], "high")
                    finally:
                        server.should_exit = True
                        await serve_task

    async def test_app_blocks_startup_when_nacos_required_on_error_or_conflict(self):
        for scenario in ("error", "conflict"):
            with self.subTest(scenario=scenario):
                hub = InMemoryNacosAIHub()
                env = _base_env(
                    AGENT_AUTH_MODE="development",
                    AGENT_MCP_BEARER_TOKEN="service-bearer-token-0123456789",
                    AGENT_MCP_NACOS_REQUIRED="true",
                )
                if scenario == "error":
                    hub.start_error = ConnectionError("nacos down")
                else:
                    with patch.dict(os.environ, env, clear=True):
                        pre_settings = load_mcp_service_settings(
                            env,
                            app_env="local",
                            app_name="demo",
                            api_prefix="/api",
                            server_host="127.0.0.1",
                            server_port=8000,
                        )
                        pre = MCPNacosPublisher(
                            settings=pre_settings,
                            compiled_tools=_compile_tools(ping_equipment),
                            nacos_settings=NacosSettings(),
                            ai_service_factory=hub.client_factory(),
                        )
                        self.assertEqual(await pre.start(), "ready")
                        await pre.close()

                access = TestAccess()
                business = _demo_business_with_tools(access, query_alarms)

                with (
                    model_environment(None, **env) as database,
                    patch("app.framework.tools.nacos_sdk.NacosAIService", side_effect=hub.client_factory()),
                ):
                    app = create_app(business=business, database=database)
                    with self.assertRaises(MCPNacosRegistrationError):
                        async with app.router.lifespan_context(app):
                            pass

    async def test_app_shutdown_deregisters_nacos_early_and_tolerates_nacos_errors(self):
        hub = InMemoryNacosAIHub()
        env = _base_env(
            AGENT_AUTH_MODE="development",
            AGENT_MCP_BEARER_TOKEN="service-bearer-token-0123456789",
            AGENT_MCP_NACOS_REQUIRED="true",
        )
        access = TestAccess()
        business = _demo_business_with_tools(access, query_alarms)

        events: list[str] = []
        orig_deregister = _FakeGrpcProxy.deregister_mcp_server_endpoint

        async def tracked_deregister(proxy_self, mcp_name: str, address: str, port: int) -> None:
            events.append("nacos_deregister")
            await orig_deregister(proxy_self, mcp_name, address, port)

        with (
            model_environment(None, **env) as database,
            patch("app.framework.tools.nacos_sdk.NacosAIService", side_effect=hub.client_factory()),
            patch.object(_FakeGrpcProxy, "deregister_mcp_server_endpoint", new=tracked_deregister),
        ):
            app = create_app(business=business, database=database)
            async with app.router.lifespan_context(app):
                self.assertEqual(
                    app.state.mcp_service.health_status(),
                    {"enabled": True, "ready": True, "nacos_status": "ready"},
                )
                orig_supervisor_shutdown = app.state.supervisor.shutdown

                async def tracked_supervisor_shutdown():
                    events.append("supervisor_shutdown")
                    await orig_supervisor_shutdown()

                app.state.supervisor.shutdown = tracked_supervisor_shutdown

            # Deregistration ran before supervisor.shutdown() finished
            self.assertEqual(events[:2], ["nacos_deregister", "supervisor_shutdown"])
            self.assertEqual(hub.deregister_calls, [("fab-prod", "equipment-mcp", "10.20.30.40", 9100)])
            self.assertEqual(hub.endpoints[("fab-prod", "equipment-mcp", "2.4.0")], [])

            # Shutdown must NEVER raise even when Nacos deregister and client shutdown fail
        hub2 = InMemoryNacosAIHub()
        hub2.deregister_error = RuntimeError("deregister boom")
        hub2.shutdown_error = RuntimeError("shutdown boom")
        with (
            model_environment(None, **env) as database,
            patch("app.framework.tools.nacos_sdk.NacosAIService", side_effect=hub2.client_factory()),
        ):
            app2 = create_app(business=business, database=database)
            async with app2.router.lifespan_context(app2):
                self.assertEqual(app2.state.mcp_service.health_status()["nacos_status"], "ready")
            self.assertIsNone(app2.state.mcp_service)

    async def test_agent_server_shutdown_deregisters_nacos_and_marks_unhealthy(self):
        import socket

        hub = InMemoryNacosAIHub()
        env = _base_env(
            AGENT_AUTH_MODE="development",
            AGENT_MCP_BEARER_TOKEN="service-bearer-token-0123456789",
            AGENT_MCP_NACOS_REQUIRED="true",
        )
        # Omit AGENT_MCP_NACOS_ENDPOINT_PORT so it defaults to SERVER_PORT
        env.pop("AGENT_MCP_NACOS_ENDPOINT_PORT")
        env["SERVER_PORT"] = "8765"

        access = TestAccess()
        business = _demo_business_with_tools(access, query_alarms)

        with (
            model_environment(None, **env) as database,
            patch("app.framework.tools.nacos_sdk.NacosAIService", side_effect=hub.client_factory()),
        ):
            app = create_app(business=business, database=database)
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

            serve_task = asyncio.create_task(_serve())
            try:
                for _ in range(150):
                    if server.started:
                        break
                    await asyncio.sleep(0.02)
                self.assertTrue(server.started)
                self.assertEqual(hub.register_calls, [("fab-prod", "equipment-mcp", "10.20.30.40", 8765)])
            finally:
                server.should_exit = True
                await serve_task

            self.assertEqual(hub.deregister_calls, [("fab-prod", "equipment-mcp", "10.20.30.40", 8765)])
            self.assertEqual(hub.endpoints[("fab-prod", "equipment-mcp", "2.4.0")], [])

    async def test_stalled_nacos_deregister_bounded_by_shutdown_timeout(self):
        import socket

        hub = InMemoryNacosAIHub()
        env = _base_env(
            AGENT_AUTH_MODE="development",
            AGENT_MCP_BEARER_TOKEN="service-bearer-token-0123456789",
            AGENT_MCP_NACOS_REQUIRED="true",
            AGENT_SHUTDOWN_TIMEOUT_SECONDS="1",
        )
        access = TestAccess()
        business = _demo_business_with_tools(access, query_alarms)
        admission_stopped_before_deregister: list[bool] = []

        with (
            model_environment(None, **env) as database,
            patch("app.framework.tools.nacos_sdk.NacosAIService", side_effect=hub.client_factory()),
        ):
            app = create_app(business=business, database=database)

            async def stalled_deregister(_proxy_self, _mcp_name: str, _address: str, _port: int) -> None:
                admission_stopped_before_deregister.append(app.state.supervisor.stopping)
                await asyncio.sleep(10.0)

            with patch.object(_FakeGrpcProxy, "deregister_mcp_server_endpoint", new=stalled_deregister):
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

                serve_task = asyncio.create_task(_serve())
                try:
                    for _ in range(150):
                        if server.started:
                            break
                        await asyncio.sleep(0.02)
                    self.assertTrue(server.started)
                finally:
                    started_shutdown = time.monotonic()
                    server.should_exit = True
                    await serve_task
                    elapsed = time.monotonic() - started_shutdown

        self.assertEqual(admission_stopped_before_deregister, [True])
        # Must be cut off by AGENT_SHUTDOWN_TIMEOUT_SECONDS=1 (well below the 5.0s default).
        self.assertLess(elapsed, 3.0)

    async def test_shared_sdk_validation_applies_to_publisher_with_degradation_and_required_modes(self):
        compiled = _compile_tools(query_alarms)
        for bad_env in (
            {"NACOS_BASE_URL": "https://nacos.internal/nacos"},
            {"NACOS_BASE_URL": "http://nacos.internal:65000"},
            {"NACOS_AUTH_MODE": "password", "NACOS_USERNAME": "u", "NACOS_PASSWORD": ""},
        ):
            with self.subTest(bad_env=bad_env):
                env_soft = _base_env(**bad_env, AGENT_MCP_NACOS_REQUIRED="false")
                settings_soft = load_mcp_service_settings(
                    env_soft,
                    app_env="local",
                    app_name="demo",
                    api_prefix="/api",
                    server_host="127.0.0.1",
                    server_port=8000,
                )
                with patch.dict(os.environ, env_soft, clear=True):
                    pub_soft = MCPNacosPublisher(settings=settings_soft, compiled_tools=compiled)
                    self.assertEqual(await pub_soft.start(), "error")
                    await pub_soft.close()

                env_strict = _base_env(**bad_env, AGENT_MCP_NACOS_REQUIRED="true")
                settings_strict = load_mcp_service_settings(
                    env_strict,
                    app_env="local",
                    app_name="demo",
                    api_prefix="/api",
                    server_host="127.0.0.1",
                    server_port=8000,
                )
                with patch.dict(os.environ, env_strict, clear=True):
                    pub_strict = MCPNacosPublisher(settings=settings_strict, compiled_tools=compiled)
                    with self.assertRaises(MCPNacosRegistrationError):
                        await pub_strict.start()
                    await pub_strict.close()

    async def test_cli_server_port_flows_into_nacos_endpoint_port_when_env_unset(self):
        """R03: Passing server_port=8000 (e.g. via app.serve --port 8000) registers port 8000 in Nacos, not 15002."""
        from fastapi.testclient import TestClient

        hub = InMemoryNacosAIHub()
        access = TestAccess()
        business = _demo_business_with_tools(access, query_alarms)

        env = _base_env(
            AGENT_AUTH_MODE="development",
            AGENT_MCP_SERVICE_NAME="cli-port-svc",
            AGENT_MCP_CONTRACT_VERSION="1.0.0",
            AGENT_MCP_NACOS_REQUIRED="true",
            AGENT_MCP_NACOS_PUBLIC_HOST="10.10.0.8",
            AGENT_MCP_ALLOWED_HOSTS="10.10.0.8:8000,127.0.0.1:*,localhost:*",
        )
        env.pop("AGENT_MCP_NACOS_ENDPOINT_PORT", None)
        env.pop("SERVER_PORT", None)

        with (
            model_environment(None, **env) as database,
            patch("app.framework.tools.nacos_sdk.NacosAIService", side_effect=hub.client_factory()),
        ):
            app = create_app(business=business, database=database, server_host="127.0.0.1", server_port=8000)
            with TestClient(app) as client:
                resp = client.get("/api/health")
                self.assertEqual(resp.status_code, 200)
                self.assertEqual(resp.json()["mcp_service"]["nacos_status"], "ready")

        self.assertEqual(len(hub.register_calls), 1)
        self.assertEqual(hub.register_calls[0][3], 8000)

    async def test_scheme_mismatch_on_same_contract_version_reports_conflict_without_overwriting(self):
        """R07: Mismatched http vs https endpoint scheme for same version must conflict and not register."""
        hub = InMemoryNacosAIHub()
        compiled = _compile_tools(query_alarms)

        env_http = _base_env(AGENT_MCP_NACOS_ENDPOINT_SCHEME="http", AGENT_MCP_NACOS_REQUIRED="false")
        settings_http = load_mcp_service_settings(
            env_http,
            app_env="local",
            app_name="demo",
            api_prefix="/api",
            server_host="127.0.0.1",
            server_port=8000,
        )
        env_https = _base_env(AGENT_MCP_NACOS_ENDPOINT_SCHEME="https", AGENT_MCP_NACOS_REQUIRED="false")
        settings_https = load_mcp_service_settings(
            env_https,
            app_env="local",
            app_name="demo",
            api_prefix="/api",
            server_host="127.0.0.1",
            server_port=8000,
        )

        with patch.dict(os.environ, env_http, clear=True):
            first = MCPNacosPublisher(
                settings=settings_http,
                compiled_tools=compiled,
                nacos_settings=NacosSettings(),
                ai_service_factory=hub.client_factory(),
            )
            self.assertEqual(await first.start(), "ready")
            releases_before = len(hub.release_calls)
            registers_before = len(hub.register_calls)

            second = MCPNacosPublisher(
                settings=settings_https,
                compiled_tools=compiled,
                nacos_settings=NacosSettings(),
                ai_service_factory=hub.client_factory(),
            )
            self.assertEqual(await second.start(), "conflict")
            self.assertEqual(len(hub.release_calls), releases_before)
            self.assertEqual(len(hub.register_calls), registers_before)
            await second.close()
            await first.close()

