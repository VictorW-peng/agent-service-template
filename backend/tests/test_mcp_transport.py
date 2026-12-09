import asyncio
import socket
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase

import uvicorn
from mcp.server.mcpserver import MCPServer

from app.tools.mcp_transport import MCPTransport, ToolCallError


class TransportTests(IsolatedAsyncioTestCase):
    async def test_registered_http_transports_list_and_call_original_name(self):
        for protocol in ("streamable_http", "sse"):
            with self.subTest(protocol=protocol):
                mcp = MCPServer("fixture")

                received = []

                @mcp.tool()
                def lookup(device: int) -> dict:
                    received.append(device)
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
                            tools = await transport.list_tools(endpoint)
                            self.assertEqual([tool.name for tool in tools], ["lookup"])
                            endpoint.schemas = {"lookup": tools[0].input_schema}
                            def deny():
                                raise ToolCallError("revoked")

                            with self.assertRaisesRegex(ToolCallError, "revoked"):
                                await transport.call(endpoint, "lookup", {"device": 7}, before_send=deny)
                            result = await transport.call(endpoint, "lookup", {"device": 8}, before_send=lambda: None)
                            self.assertEqual(received, [8])
                            self.assertFalse(result.is_error)
                            self.assertIn("8", result.content[0].text)
                    finally:
                        server.should_exit = True
                        await serving
