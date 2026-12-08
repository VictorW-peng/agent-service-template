import json
import os
import unittest
from unittest.mock import patch

import httpx

from app.tools.nacos import NacosRegistry, RegistryError


class RegistryTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, {
            "NACOS_BASE_URL": "https://registry.test/nacos",
            "NACOS_NAMESPACE_ID": "plant",
            "NACOS_AUTH_MODE": "access_token",
            "NACOS_ACCESS_TOKEN": "read-only",
            "NACOS_MCP_POLICY_DATA_ID": "agent.json",
        }, clear=True))

    async def test_policy_uses_agent_identity_and_isolates_invalid_bindings(self):
        def reply(request):
            self.assertEqual(request.headers["accessToken"], "read-only")
            self.assertEqual(request.url.path, "/nacos/v3/client/cs/config")
            self.assertEqual(dict(request.url.params), {
                "namespaceId": "plant", "groupName": "DEFAULT_GROUP", "dataId": "agent.json",
            })
            policy = {
                "dedicated": "1.0", "flow": {"version": "2", "tools": "*", "modelTools": []},
                "chat": {"version": "3", "tools": ["a", "b"], "modelTools": ["b"]},
                "invalid": {"version": "4", "tools": [], "modelTools": ["b"]},
                "misspelled": {"version": "1", "tools": "*", "modeltools": []},
                "null": {"version": "1", "tools": "*", "modelTools": None},
            }
            return httpx.Response(200, json={"code": 0, "data": {"content": json.dumps(policy)}})

        async with NacosRegistry(transport=httpx.MockTransport(reply)) as registry:
            with self.assertLogs("app.tools.nacos", level="WARNING"):
                bindings = await registry.read_bindings()
        self.assertEqual(set(bindings), {"dedicated", "flow", "chat"})
        self.assertIsNone(bindings["dedicated"].tools)
        self.assertIsNone(bindings["dedicated"].model_tools)
        self.assertEqual(bindings["flow"].model_tools, frozenset())
        self.assertEqual(bindings["chat"].tools, {"a", "b"})
        self.assertEqual(bindings["chat"].model_tools, {"b"})

    async def test_read_bindings_uses_configured_group(self):
        def reply(request):
            self.assertEqual(request.url.params["groupName"], "TEAM_GROUP")
            return httpx.Response(200, json={"code": 0, "data": {"content": "{}"}})

        with patch.dict(os.environ, {"NACOS_CONFIG_GROUP": "TEAM_GROUP"}):
            async with NacosRegistry(transport=httpx.MockTransport(reply)) as registry:
                self.assertEqual(await registry.read_bindings(), {})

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

        def reply(request):
            self.assertEqual(request.headers["accessToken"], "read-only")
            if request.url.path.endswith("/config"):
                return httpx.Response(200, json={"code": 0, "data": {"content": '{"equipment": "1.3"}'}})
            self.assertEqual(request.url.path, "/nacos/v3/client/ai/mcp")
            self.assertEqual(dict(request.url.params), {
                "namespaceId": "plant", "mcpName": "equipment", "version": "1.3",
            })
            return httpx.Response(200, json={"code": 0, "data": record})

        async with NacosRegistry(transport=httpx.MockTransport(reply)) as registry:
            binding = (await registry.read_bindings())["equipment"]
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

    async def test_endpoint_credentials_are_scoped_to_one_origin(self):
        os.environ["MCP_SERVICE_AUTH_VALUE"] = "endpoint-only"
        policy = {"alpha": {"version": "1", "tools": "*",
                            "credentialOrigin": "https://service.test",
                            "headersFromEnv": {"Authorization": "MCP_SERVICE_AUTH_VALUE"}}}
        endpoint = {"address": "service.test", "protocol": "https", "port": 443, "path": "/mcp"}

        def reply(request):
            self.assertNotIn("Authorization", request.headers)
            if request.url.path.endswith("/config"):
                data = {"content": json.dumps(policy)}
            else:
                data = {"version": "1", "namespaceId": "plant", "name": "alpha",
                        "protocol": "mcp-streamable", "backendEndpoints": [endpoint], "toolSpec": {"tools": []}}
            return httpx.Response(200, json={"code": 0, "data": data})

        async with NacosRegistry(transport=httpx.MockTransport(reply)) as registry:
            binding = (await registry.read_bindings())["alpha"]
            self.assertEqual((await registry.resolve(binding))[0].headers, {"Authorization": "endpoint-only"})
            for change in ({"port": 8443}, {"protocol": "http"}, {"address": "other.test"}):
                with patch.dict(endpoint, change), self.assertRaises(RegistryError):
                    await registry.resolve(binding)
            del os.environ["MCP_SERVICE_AUTH_VALUE"]
            with self.assertRaises(RegistryError):
                await registry.resolve(binding)
            policy["alpha"]["headersFromEnv"]["Authorization"] = "NACOS_ACCESS_TOKEN"
            with self.assertLogs("app.tools.nacos"), self.subTest("registry credentials stay at registry"):
                self.assertEqual(await registry.read_bindings(), {})

    async def test_password_login_and_token_refresh_on_expiry(self):
        os.environ.update(NACOS_AUTH_MODE="password", NACOS_USERNAME="reader", NACOS_PASSWORD="password")
        logins = []
        def reply(request):
            if request.url.path.endswith("/login"):
                self.assertEqual(request.method, "POST")
                self.assertEqual(request.content, b"username=reader&password=password")
                logins.append(len(logins) + 1)
                return httpx.Response(200, json={"accessToken": str(logins[-1]), "tokenTtl": 120})
            self.assertEqual(request.headers["accessToken"], str(logins[-1]))
            return httpx.Response(200, json={"code": 0, "data": {"content": "{}"}})

        async with NacosRegistry(transport=httpx.MockTransport(reply)) as registry:
            with patch("app.tools.nacos.monotonic", side_effect=[10, 10, 20, 200, 200]):
                await registry.read_bindings()
                await registry.read_bindings()
                await registry.read_bindings()
        self.assertEqual(logins, [1, 2])

    async def test_registry_failures_are_sanitized_and_classified(self):
        for status, code, retryable in [(403, 10001, False), (502, 500, True), (200, 40004, False)]:
            def reply(request):
                return httpx.Response(status, json={"code": code, "message": "sensitive", "data": ""})
            with self.subTest(status=status):
                async with NacosRegistry(transport=httpx.MockTransport(reply)) as registry:
                    with self.assertRaises(RegistryError) as failure:
                        await registry.read_bindings()
                    self.assertEqual(failure.exception.retryable, retryable)
                    self.assertNotIn("sensitive", str(failure.exception))
                    self.assertIn(str(status if status != 200 else code), str(failure.exception))

    async def test_missing_configuration_fails_closed_before_network_access(self):
        def unexpected(request):
            self.fail("unexpected registry access")
        for values in ({"NACOS_MCP_POLICY_DATA_ID": ""}, {"NACOS_AUTH_MODE": ""},
                       {"NACOS_NAMESPACE_ID": ""}, {"NACOS_ACCESS_TOKEN": ""}):
            with self.subTest(values=values), patch.dict(os.environ, values):
                async with NacosRegistry(transport=httpx.MockTransport(unexpected)) as registry:
                    if registry.configured:
                        with self.assertRaises(RegistryError):
                            await registry.read_bindings()
                    else:
                        self.assertEqual(await registry.read_bindings(), {})
