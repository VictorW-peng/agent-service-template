import asyncio
import socket
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch

import httpx2
import uvicorn
from mcp.server.mcpserver import Context, MCPServer

from app.framework.tools.mcp_transport import DiscoveryTiming, MCPTransport, ToolCallError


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
