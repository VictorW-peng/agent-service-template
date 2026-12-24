import asyncio
import json
import logging
import os
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

from aiohttp import ServerDisconnectedError
from mcp.types import Tool
from v2.nacos import NacosException
from v2.nacos.ai.model.ai_response import QueryMcpServerResponse
from v2.nacos.config.model.config_response import ConfigChangeBatchListenResponse, ConfigQueryResponse
from v2.nacos.transport.ability import AbilityStatus
from v2.nacos.transport.grpc_client import GrpcClient
from v2.nacos.transport.http_agent import HttpAgent
from v2.nacos.ai.model.mcp.mcp import McpServerDetailInfo

from app.framework.tools.catalog import open_catalog
from app.framework.tools.mcp_transport import ToolCallError
from app.framework.tools.nacos import NacosRegistry, RegistryError


class RegistryTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, {
            "NACOS_BASE_URL": "http://registry.test:8858/team/nacos",
            "NACOS_NAMESPACE_ID": "plant",
            "NACOS_AUTH_MODE": "password",
            "NACOS_USERNAME": "reader",
            "NACOS_PASSWORD": "secret",
            "NACOS_CONFIG_GROUP": " ",
            "NACOS_MCP_POLICY_DATA_ID": "agent.json",
        }, clear=True))
        self.config_factory = self.enterContext(patch("app.framework.tools.nacos.NacosConfigService"))
        self.config = self.config_factory.return_value
        self.config.grpc_client_proxy.start = AsyncMock()
        self.rpc = self.config.grpc_client_proxy.fetch_rpc_client = AsyncMock()
        self.rpc.return_value.register_connection_listener = AsyncMock()
        self.config.add_listener = AsyncMock()
        self.config.remove_listener = AsyncMock()
        self.config.get_config = AsyncMock()
        self.config.shutdown = AsyncMock()

    async def test_policy_uses_agent_identity_and_isolates_invalid_bindings(self):
        self.config.get_config.return_value = json.dumps({
            "dedicated": "1.0", "flow": {"version": "2", "tools": "*", "modelTools": []},
            "chat": {"version": "3", "tools": ["a", "b"], "modelTools": ["b"]},
            "invalid": {"version": "4", "tools": [], "modelTools": ["b"]},
            "private-service\nforged": {"version": "1", "tools": "*", "modeltools": []},
            "null": {"version": "1", "tools": "*", "modelTools": None},
        })
        async with NacosRegistry() as registry:
            await registry.watch_bindings(AsyncMock())
            settings, = self.config_factory.call_args.args
            self.assertEqual(settings.server_list, ["registry.test:8858"])
            self.assertEqual(settings.context_path, "/team/nacos")
            self.assertEqual(settings.namespace_id, "plant")
            self.assertEqual((settings.username, settings.password), ("reader", "secret"))
            self.assertTrue(settings.disable_use_config_cache)
            self.assertTrue(Path(settings.cache_dir).is_dir())
            with self.assertLogs("app.framework.tools.nacos", level="WARNING") as logs:
                bindings = await registry.read_bindings()
        self.assertNotIn("private-service", str(logs.output))
        self.assertTrue(all(json.loads(record.getMessage())["reason"] == "invalid_binding" for record in logs.records))
        self.assertIn("invalid", bindings.declared)
        self.assertEqual(set(bindings), {"dedicated", "flow", "chat"})
        self.assertIsNone(bindings["dedicated"].tools)
        self.assertIsNone(bindings["dedicated"].model_tools)
        self.assertEqual(bindings["flow"].model_tools, frozenset())
        self.assertEqual(bindings["chat"].tools, {"a", "b"})
        self.assertEqual(bindings["chat"].model_tools, {"b"})

        param, = self.config.get_config.call_args.args
        self.assertEqual((param.group, param.data_id), ("DEFAULT_GROUP", "agent.json"))
        self.assertFalse(Path(settings.cache_dir).exists())
        self.config.shutdown.assert_awaited_once()

    async def test_floating_versions_are_excluded_without_rejecting_build_metadata(self):
        self.config.get_config.return_value = json.dumps({
            "major": "1.x", "minor": "1.2.X", "range": "1.+", "wildcard": "x",
            "latest": "LATEST", "any": "*", "release": "1.2.3-rc.2+build.7",
        })
        async with NacosRegistry() as registry:
            await registry.watch_bindings(AsyncMock())
            with self.assertLogs("app.framework.tools.nacos", level="WARNING"):
                bindings = await registry.read_bindings()
        self.assertEqual(list(bindings), ["release"])
        self.assertEqual(bindings["release"].version, "1.2.3-rc.2+build.7")

    async def test_config_events_are_scoped_to_the_live_listener(self):
        events = []

        async def changed(event="changed"):
            events.append(event)

        with patch.dict(os.environ, {"NACOS_CONFIG_GROUP": "TEAM"}):
            async with NacosRegistry() as registry:
                watch = await registry.watch_bindings(changed)
                data_id, group, callback = self.config.add_listener.call_args.args
                self.assertEqual((data_id, group), ("agent.json", "TEAM"))
                await callback("plant", "TEAM", "other", "{}")
                await callback("plant", "TEAM", data_id, "untrusted")
                listener, = self.rpc.return_value.register_connection_listener.call_args.args
                await listener.on_disconnect()
                await listener.on_connected()
                await watch.aclose()
                await callback("plant", "TEAM", data_id, "{}")
                await listener.on_disconnect()
        self.assertEqual(events, ["changed", "disconnected", "reconnected"])
        self.config.remove_listener.assert_awaited_once_with(data_id, group, callback)
        self.config.shutdown.assert_awaited_once()

    def ai_client(self):
        ai = AsyncMock()
        ai.grpc_client_proxy.rpc_client.is_running = Mock(return_value=True)
        self.enterContext(patch("app.framework.tools.nacos.NacosAIService", return_value=ai))
        return ai

    async def test_only_the_registered_version_and_enabled_tools_reach_the_frontend(self):
        record = {
            "name": "equipment", "namespaceId": "plant", "versionDetail": {"version": "1.3"},
            "version": "1.3", "enabled": True, "status": "active",
            "protocol": "http", "frontProtocol": "mcp-streamable",
            "frontendEndpoints": [{"protocol": "https", "address": "gateway.test",
                                   "port": 443, "path": "/department/mcp"}],
            "backendEndpoints": [{"protocol": "https", "address": "backend.test",
                                  "port": 443, "path": "/query"}],
            "toolSpec": {"tools": [{"name": name, "inputSchema": {"type": "object"}}
                                   for name in ("query", "retired")],
                         "toolsMeta": {"retired": {"enabled": False}}},
        }

        ai = self.ai_client()
        ai.get_mcp_server.side_effect = lambda param: McpServerDetailInfo(**record)
        self.config.get_config.return_value = '{"equipment":"1.3"}'
        notify = AsyncMock()
        async with NacosRegistry() as registry:
            await registry.watch_bindings(AsyncMock())
            binding = (await registry.read_bindings())["equipment"]
            watch = await registry.watch_service(("plant", "equipment", "1.3"), notify)
            sub, = ai.subscribe_mcp_server.call_args.args
            self.assertEqual((sub.mcp_name, sub.version), ("equipment", "1.3"))
            await sub.subscribe_callback("id", "other", "equipment", McpServerDetailInfo(**record))
            await sub.subscribe_callback("id", "plant", "equipment", McpServerDetailInfo(**record))
            notify.assert_awaited_once()
            endpoint, = await registry.resolve(binding)
            self.assertEqual(endpoint.url, "https://gateway.test/department/mcp")
            self.assertEqual(endpoint.transport, "streamable_http")
            self.assertEqual(endpoint.headers, {})
            self.assertEqual(endpoint.schemas, {"query": {"type": "object"}})
            for key, wrong in (("version", "2"), ("name", "other"), ("namespaceId", "other"),
                               ("enabled", False), ("status", "offline")):
                with self.subTest(key=key), patch.dict(record, {key: wrong}), self.assertRaises(RegistryError):
                    await registry.resolve(binding)
            record.update(frontendEndpoints=[], protocol="mcp-sse")
            endpoint, = await registry.resolve(binding)
            self.assertEqual(endpoint.url, "https://backend.test/query")
            self.assertEqual(endpoint.transport, "sse")

            query, = ai.get_mcp_server.call_args.args
            self.assertEqual((query.mcp_name, query.version), ("equipment", "1.3"))
            await watch.aclose()
            await sub.subscribe_callback("id", "plant", "equipment", McpServerDetailInfo(**record))
            notify.assert_awaited_once()
        ai.unsubscribe_mcp_server.assert_awaited_once_with(sub)
        ai.shutdown.assert_awaited_once()

    async def test_invalid_connection_settings_fail_closed_before_sdk_creation(self):
        for change, reason in (
            ({"NACOS_BASE_URL": "https://registry.test/nacos"}, "HTTPS"),
            ({"NACOS_BASE_URL": "http://registry.test:65000"}, "port"),
            ({"NACOS_BASE_URL": "http://host1,host2"}, "address"),
            ({"NACOS_NAMESPACE_ID": ""}, "namespace"),
            ({"NACOS_MCP_POLICY_DATA_ID": "../escape"}, "location"),
            ({"NACOS_AUTH_MODE": "access_token", "NACOS_ACCESS_TOKEN": "token"}, "password"),
            ({"NACOS_AUTH_MODE": ""}, "authentication"),
            ({"NACOS_PASSWORD": ""}, "password"),
        ):
            with self.subTest(change=change), patch.dict(os.environ, change):
                async with NacosRegistry() as registry:
                    with self.assertRaisesRegex(RegistryError, reason):
                        await registry.watch_bindings(AsyncMock())
        with patch.dict(os.environ, {"NACOS_MCP_POLICY_DATA_ID": " ", "NACOS_BASE_URL": ""}):
            async with NacosRegistry() as registry:
                self.assertFalse(registry.configured)
                self.assertEqual(await registry.read_bindings(), {})
        self.config_factory.assert_not_called()

    async def test_only_transport_failures_allow_fallback(self):
        async with NacosRegistry() as registry:
            await registry.watch_bindings(AsyncMock())
            for code, retryable, transient in (
                (403, False, False), (50000, True, False), (50001, True, False),
                (500, True, False), (-401, True, True),
            ):
                with self.subTest(code=code):
                    self.config.get_config.side_effect = NacosException(code, "secret")
                    with self.assertRaises(RegistryError) as caught:
                        await registry.read_bindings()
                    self.assertEqual(caught.exception.retryable, retryable)
                    self.assertEqual(caught.exception.transient, transient)
                    self.assertNotIn("secret", str(caught.exception))
            self.config.get_config.side_effect = ["", "{", "[]"]
            self.assertEqual(await registry.read_bindings(), {})
            for _ in range(2):
                with self.assertRaisesRegex(RegistryError, "invalid binding"):
                    await registry.read_bindings()

    async def test_replacement_owns_an_empty_cache_and_invalidates_late_events(self):
        async with NacosRegistry() as registry:
            old_events = AsyncMock()
            old = await registry.watch_bindings(old_events)
            prior = Path(self.config_factory.call_args.args[0].cache_dir)
            prior.joinpath("stale_failover").write_text("old")
            old_listener = self.config.add_listener.call_args.args[-1]
            await registry.watch_bindings(AsyncMock())
            current = Path(self.config_factory.call_args.args[0].cache_dir)
            self.assertNotEqual(current, prior)
            self.assertFalse(any(current.iterdir()))
            await old_listener("plant", "DEFAULT_GROUP", "agent.json", "{}")
            await old.aclose()
            old_events.assert_not_awaited()
            self.assertFalse(prior.exists())
            self.assertTrue(current.is_dir())
        self.assertFalse(current.exists())

    async def test_partial_registration_failure_releases_each_client_before_retry(self):
        self.config.add_listener.side_effect = NacosException(500, "get access token failed")
        ai = self.ai_client()
        ai.subscribe_mcp_server.side_effect = asyncio.CancelledError
        ai.unsubscribe_mcp_server.side_effect = RuntimeError("secret")
        async with NacosRegistry() as registry:
            with self.assertRaisesRegex(RegistryError, "login"):
                await registry.watch_bindings(AsyncMock())
            self.config.remove_listener.assert_awaited_once()
            self.config.shutdown.assert_awaited_once()
            with self.assertLogs("app.framework.tools.nacos", level="WARNING") as logs:
                with self.assertRaises(asyncio.CancelledError):
                    await registry.watch_service(("plant", "equipment", "1.3"), AsyncMock())
            self.assertNotIn("secret", str(logs.output))
            ai.unsubscribe_mcp_server.assert_awaited_once()
            ai.shutdown.assert_awaited_once()

    async def test_endpoint_credentials_are_scoped_to_one_origin(self):
        os.environ["MCP_SERVICE_AUTH_VALUE"] = "endpoint-only"
        policy = {"alpha": {"version": "1", "tools": "*",
                            "credentialOrigin": "https://service.test",
                            "headersFromEnv": {"Authorization": "MCP_SERVICE_AUTH_VALUE"}}}
        endpoint = {"address": "service.test", "protocol": "https", "port": 443, "path": "/mcp"}

        ai = self.ai_client()
        ai.get_mcp_server.side_effect = lambda param: McpServerDetailInfo(
            versionDetail={"version": "1"}, namespaceId="plant", name="alpha",
            protocol="mcp-streamable", backendEndpoints=[endpoint], toolSpec={"tools": []})
        self.config.get_config.side_effect = lambda param: json.dumps(policy)
        async with NacosRegistry() as registry:
            await registry.watch_bindings(AsyncMock())
            await registry.watch_service(("plant", "alpha", "1"), AsyncMock())
            binding = (await registry.read_bindings())["alpha"]
            self.assertEqual((await registry.resolve(binding))[0].headers, {"Authorization": "endpoint-only"})
            for change in ({"port": 8443}, {"protocol": "http"}, {"address": "other.test"}):
                with patch.dict(endpoint, change), self.assertRaises(RegistryError):
                    await registry.resolve(binding)
            del os.environ["MCP_SERVICE_AUTH_VALUE"]
            with self.assertRaises(RegistryError):
                await registry.resolve(binding)
            policy["alpha"]["headersFromEnv"]["Authorization"] = "NACOS_ACCESS_TOKEN"
            with self.assertLogs("app.framework.tools.nacos"), self.subTest("registry credentials stay at registry"):
                self.assertEqual(await registry.read_bindings(), {})

    async def test_disconnected_ai_client_does_not_report_missing_server_capabilities(self):
        ai = self.ai_client()
        self.config.get_config.return_value = '{"equipment":"1.3"}'
        with patch.dict(os.environ, {"NACOS_AUTH_MODE": "none"}):
            async with NacosRegistry() as registry:
                await registry.watch_bindings(AsyncMock())
                binding = (await registry.read_bindings())["equipment"]
                await registry.watch_service(("plant", "equipment", "1.3"), AsyncMock())
                ai.grpc_client_proxy.rpc_client.is_running = Mock(return_value=False)
                ai.get_mcp_server.side_effect = NacosException(501, "capability missing")
                with self.assertRaises(RegistryError) as caught:
                    await registry.resolve(binding)
                self.assertTrue(caught.exception.transient)
                settings, = self.config_factory.call_args.args
                self.assertIsNone(settings.username)
                self.assertIsNone(settings.password)


class SDKLifecycleTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, {
            "NACOS_BASE_URL": "http://registry.test:8858",
            "NACOS_NAMESPACE_ID": "plant",
            "NACOS_AUTH_MODE": "password",
            "NACOS_USERNAME": "reader",
            "NACOS_PASSWORD": "secret",
            "NACOS_MCP_POLICY_DATA_ID": "agent.json",
        }, clear=True))

    def stub_sdk_network(self):
        self.login = self.enterContext(patch.object(HttpAgent, "request", return_value=(b'{"accessToken":"secret"}', None)))
        connection = Mock(close=AsyncMock())
        connection.get_connection_ability.return_value = AbilityStatus.SUPPORTED
        self.enterContext(patch.object(GrpcClient, "connect_to_server", return_value=connection))
        self.enabled = True
        self.queries = 0
        self.identities = []

        async def reply(request, timeout):
            self.identities.append(request.get_headers().get("accessToken"))
            if request.get_request_type() == "ConfigBatchListenRequest":
                return ConfigChangeBatchListenResponse()
            if request.get_request_type() == "ConfigQueryRequest":
                return ConfigQueryResponse(content=json.dumps({
                    "equipment": {"version": "1.3", "tools": "*", "policies": {"status": {"operation": "query"}}},
                }))
            self.queries += 1
            return QueryMcpServerResponse(mcpServerDetailInfo={
                "name": "equipment", "namespaceId": "plant", "versionDetail": {"version": "1.3"},
                "protocol": "mcp-sse", "toolSpec": {
                    "tools": [{"name": "status", "inputSchema": {"type": "object"}}],
                    "toolsMeta": {"status": {"enabled": self.enabled}},
                },
                "backendEndpoints": [{"protocol": "https", "port": 443, "address": "mcp.test", "path": "/sse"}],
            })

        self.enterContext(patch.object(GrpcClient, "request", side_effect=reply))

    async def test_registration_rollback_between_sdk_updates_recovers_without_replaying(self):
        self.stub_sdk_network()
        transport = AsyncMock()
        transport.list_tools.return_value = [Tool(name="status", input_schema={"type": "object"})]
        async with open_catalog(transport=transport, recovery_interval=0.02) as catalog:
            from support.mcp import audited_run
            run = await audited_run(catalog, "initial")
            self.assertEqual(run.remote_model_names, {"status"})
            self.enabled = False
            with self.assertRaises(ToolCallError):
                await run.call("equipment", "status", {})
            state = catalog.services["equipment"]
            await state.pending
            self.assertFalse(state.targets)
            self.enabled = True
            async with asyncio.timeout(1):
                while not state.targets:
                    await asyncio.sleep(0.005)
            self.assertEqual((await catalog.for_run("restored")).remote_model_names, {"status"})
            transport.call.assert_not_awaited()
            settled = self.queries
            await asyncio.sleep(0.08)
            self.assertEqual(self.queries, settled)

    async def test_password_renewal_rejects_missing_token_on_both_clients(self):
        self.stub_sdk_network()
        async with NacosRegistry() as registry:
            config = await registry.watch_bindings(AsyncMock())
            binding = (await registry.read_bindings())["equipment"]
            ai = await registry.watch_service(("plant", "equipment", "1.3"), AsyncMock())
            for watch, read in [(config, registry.read_bindings), (ai, lambda: registry.resolve(binding))]:
                auth = watch.client.grpc_client_proxy.nacos_server_connector.auth_client.auth
                auth.token_expired_time = 0
                for response in (b'{}', b'{"accessToken":""}', b'{"accessToken":"  "}'):
                    self.login.return_value = response, None
                    with self.assertRaises(RegistryError) as caught:
                        await read()
                    self.assertFalse(caught.exception.transient)
                self.login.return_value = b'{"accessToken":"renewed"}', None
                await read()
                self.assertEqual(self.identities[-1], "renewed")
            self.assertEqual(set(self.identities), {"secret", "renewed"})

    async def test_renewal_outage_retains_existing_tools_but_http_denial_revokes(self):
        self.stub_sdk_network()
        transport = AsyncMock()
        transport.list_tools.return_value = [Tool(name="status", input_schema={"type": "object"})]
        async with open_catalog(transport=transport) as catalog:
            auth = catalog.policy_watch.client.grpc_client_proxy.nacos_server_connector.auth_client.auth
            auth.token_expired_time = 0
            for error in (ConnectionRefusedError(), TimeoutError(), ServerDisconnectedError()):
                self.login.return_value = None, error
                self.assertEqual((await catalog.for_run("offline")).remote_model_names, {"status"})
            self.login.return_value = None, "HTTP error: 403 - Forbidden"
            self.assertFalse((await catalog.for_run("denied")).remote_model_names)
            self.assertFalse(catalog.services)

    async def test_sdk_clients_release_tasks_handlers_and_caches_after_rollback(self):
        self.stub_sdk_network()
        loggers = [logging.getLogger(name) for name in ("config", "naming", "ai")]
        handlers = [list(log.handlers) for log in loggers]
        levels = [(log.level, log.propagate) for log in loggers]
        tasks = asyncio.all_tasks()
        async with NacosRegistry() as registry:
            await registry.watch_bindings(AsyncMock())
            binding = (await registry.read_bindings())["equipment"]
            for _ in range(2):
                notify = AsyncMock()
                watch = await registry.watch_service(("plant", "equipment", "1.3"), notify)
                self.assertTrue(notify.await_count)
                endpoint, = await registry.resolve(binding)
                self.assertEqual(endpoint.url, "https://mcp.test/sse")
                await watch.aclose()
        self.assertEqual(set(self.identities), {"secret"})
        self.assertEqual(self.login.call_args.args[0], "registry.test:8858/v1/auth/users/login")
        self.assertEqual([log.handlers for log in loggers], handlers)
        self.assertEqual([(log.level, log.propagate) for log in loggers], levels)
        self.assertEqual(asyncio.all_tasks(), tasks)

    async def test_cancelled_startup_also_stops_the_sdk_login(self):
        started = asyncio.Event()

        async def login(*args):
            started.set()
            await asyncio.Event().wait()

        self.enterContext(patch.object(HttpAgent, "request", side_effect=login))
        self.enterContext(patch.object(GrpcClient, "connect_to_server", side_effect=login))
        tasks = asyncio.all_tasks()
        async with NacosRegistry() as registry:
            startup = asyncio.create_task(registry.watch_bindings(AsyncMock()))
            await asyncio.wait_for(started.wait(), timeout=1)
            startup.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await startup
        self.assertEqual(asyncio.all_tasks(), tasks)

    async def test_missing_login_token_stops_subscription_before_anonymous_query(self):
        self.enterContext(patch.object(HttpAgent, "request", return_value=(b'{}', None)))
        connection = Mock(close=AsyncMock())
        connection.get_connection_ability.return_value = AbilityStatus.SUPPORTED
        self.enterContext(patch.object(GrpcClient, "connect_to_server", return_value=connection))
        query = self.enterContext(patch.object(GrpcClient, "request"))
        async with NacosRegistry() as registry:
            with self.assertRaisesRegex(RegistryError, "login"):
                await registry.watch_service(("plant", "equipment", "1.3"), AsyncMock())
        query.assert_not_called()
