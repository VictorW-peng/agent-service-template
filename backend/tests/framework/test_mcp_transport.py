import asyncio
import json
import logging
import socket
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch

import httpx2
import uvicorn
from mcp.server.mcpserver import Context, MCPServer

from app.framework.tools.mcp_transport import DiscoveryTiming, MCPTransport, ToolCallError


def test_malformed_tool_response_stays_out_of_logs_and_public_history(caplog):
    from app.framework.tools.nacos import Binding
    from support.mcp import Registry, catalog_factory, endpoint
    from support.runs import find_first, model_stream, replay, wait_run, with_model

    remote = endpoint("alarm/1", "status")
    binding = Binding("alarm", "1", None, None, "Alarm")
    registry = Registry("general", {"general": {"alarm": binding}}, {"alarm/1": [remote]})
    requests, sent = [], []

    def downstream(request):
        body = json.loads(request.content)
        match body["method"]:
            case "server/discover":
                return httpx2.Response(404)
            case "initialize":
                result = {"protocolVersion": "2025-11-25", "capabilities": {"tools": {}},
                          "serverInfo": {"name": "fixture", "version": "1"}}
            case "notifications/initialized":
                return httpx2.Response(202)
            case "tools/list":
                result = {"tools": [{"name": "status", "inputSchema": remote.schemas["status"]}]}
            case "tools/call":
                sent.append(body["params"]["name"])
                return httpx2.Response(200, json={"invalid": "private-parse-value"})
            case _:
                raise AssertionError(body["method"])
        return httpx2.Response(200, json={"jsonrpc": "2.0", "id": body["id"], "result": result})

    @asynccontextmanager
    async def http_client(self, endpoint):
        async with httpx2.AsyncClient(transport=httpx2.MockTransport(downstream)) as client:
            yield client

    @find_first("status")
    def model(request):
        requests.append(json.loads(request.content))
        if len(requests) == 1:
            call = {"index": 0, "id": "one", "type": "function",
                    "function": {"name": "status", "arguments": '{"id":1}'}}
            return model_stream({"role": "assistant", "tool_calls": [call]}, "tool_calls")
        return model_stream({"content": "unavailable"}, "stop")

    with (patch.object(MCPTransport, "http_client", http_client), caplog.at_level(logging.WARNING, logger="mcp"),
          with_model(model, catalog_factory=catalog_factory(registry)) as client):
        ids = client.post("/api/runs", json={"input": "lookup"}).json()
        result = wait_run(client, ids["run_id"])
        assert sent == ["status"] and result["tools"][0]["status"] == "error"
        history = client.get(f"/api/sessions/{ids['session_id']}").json()
        events = replay(client, ids["session_id"])
    assert "private-parse-value" not in str((requests, result, history, events)) + caplog.text
    assert "stage=mcp_transport" in caplog.text and "invalid_response" in caplog.text


class TransportTests(IsolatedAsyncioTestCase):
    async def test_timing_records_stalled_tls_without_including_trace_payload(self):
        timing = DiscoveryTiming("nacos_resolve")
        with timing.listing():
            timing.enter("mcp_session")
            await timing.trace("proxy.start_tls.started", {"secret": "private-value"})
            self.assertIn("stage=tls", str(timing))
            await timing.trace("proxy.start_tls.complete", {})
            self.assertIn("stage=mcp_session", str(timing))
            self.assertIn("tls_ms=", str(timing))
            self.assertNotIn("private", str(timing))

    async def test_only_windows_disables_idle_mcp_connections(self):
        endpoint = SimpleNamespace(url="https://example.test/mcp", transport="streamable_http", headers={})
        for platform, idle in (("win32", 0), ("linux", 2)):
            with self.subTest(platform=platform), patch("app.framework.tools.mcp_transport.sys", platform=platform):
                transport = MCPTransport()
                self.addAsyncCleanup(transport.aclose)
                with patch.object(httpx2, "AsyncClient", wraps=httpx2.AsyncClient) as create:
                    async with transport.http_client(endpoint):
                        limits = create.call_args.kwargs["limits"]
                        self.assertEqual(limits.max_keepalive_connections, idle)
                        self.assertEqual(limits.keepalive_expiry, 60)

    async def test_pool_isolates_sessions_credentials_and_cancelled_connections(self):
        transport = MCPTransport()
        self.addAsyncCleanup(transport.aclose)
        endpoint = SimpleNamespace(url="https://example.test/mcp", transport="streamable_http",
                                   headers={"Authorization": "first"})
        async with transport.http_client(endpoint) as first:
            first.cookies.set("sid", "session")
        async with transport.http_client(endpoint) as reused:
            self.assertIs(first, reused)
            self.assertFalse(reused.cookies)
            async with transport.http_client(endpoint) as concurrent:
                self.assertIsNot(concurrent, reused)
        endpoint.headers = {"Authorization": "second"}
        with self.assertRaises(asyncio.CancelledError):
            async with transport.http_client(endpoint) as changed:
                self.assertIsNot(changed, first)
                self.assertEqual(changed.headers["Authorization"], "second")
                raise asyncio.CancelledError
        self.assertTrue(changed.is_closed)
        await transport.aclose()
        self.assertTrue(first.is_closed)
        self.assertTrue(concurrent.is_closed)

    async def test_registered_http_transports_list_and_call_original_name(self):
        for protocol in ("streamable_http", "sse"):
            with self.subTest(protocol=protocol):
                mcp = MCPServer("fixture")

                received = []

                @mcp.tool()
                def lookup(device: int, ctx: Context) -> dict:
                    received.append((device, (ctx.request_context.meta or {}).get("agent-service/delegation")))
                    return {"device": device}

                app = mcp.streamable_http_app() if protocol == "streamable_http" else mcp.sse_app()
                server = uvicorn.Server(uvicorn.Config(app, log_level="error", access_log=False))
                with socket.socket() as sock:
                    sock.bind(("127.0.0.1", 0))
                    port = sock.getsockname()[1]
                    serving = asyncio.create_task(server.serve(sockets=[sock]))
                    try:
                        async with asyncio.timeout(10):
                            while not server.started:
                                if serving.done():
                                    await serving
                                await asyncio.sleep(0.01)
                            path = "/mcp" if protocol == "streamable_http" else "/sse"
                            endpoint = SimpleNamespace(url=f"http://127.0.0.1:{port}{path}",
                                                       headers={}, transport=protocol)
                            transport = MCPTransport()
                            self.addAsyncCleanup(transport.aclose)
                            tools = await transport.list_tools(endpoint)
                            self.assertEqual([tool.name for tool in tools], ["lookup"])
                            endpoint.schemas = {"lookup": tools[0].input_schema}
                            async def deny():
                                raise ToolCallError("revoked")

                            async def allow():
                                return "request-only"

                            with self.assertRaisesRegex(ToolCallError, "revoked"):
                                await transport.call(endpoint, "lookup", {"device": 7}, before_send=deny)
                            result = await transport.call(endpoint, "lookup", {"device": 8}, before_send=allow)
                            self.assertEqual(received, [(8, "request-only")])
                            self.assertFalse(result.is_error)
                            self.assertIn("8", result.content[0].text)

                            async def public():
                                return None

                            await transport.call(endpoint, "lookup", {"device": 9}, before_send=public)
                            self.assertEqual(received, [(8, "request-only"), (9, None)])
                            await transport.aclose()
                    finally:
                        server.should_exit = True
                        await serving
