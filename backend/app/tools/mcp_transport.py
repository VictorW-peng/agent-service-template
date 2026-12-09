import json
from contextlib import AsyncExitStack, asynccontextmanager
from urllib.parse import urlsplit

from mcp import Client
from mcp.shared.exceptions import MCPError
from mcp.client.sse import sse_client
from mcp.client.streamable_http import create_mcp_http_client, streamable_http_client


def contract(schema):
    """Normalize unordered schema keywords without changing arrays in literal JSON values."""
    if not isinstance(schema, dict):
        return schema
    normalized = dict(schema)
    for key, value in schema.items():
        if key in {"required", "enum", "type"} and isinstance(value, list):
            normalized[key] = sorted(value, key=lambda item: json.dumps(item, sort_keys=True))
        elif key in {"properties", "patternProperties", "$defs", "definitions", "dependentSchemas"}:
            normalized[key] = {k: contract(v) for k, v in value.items()}
        elif key in {"items", "contains", "additionalProperties", "unevaluatedProperties",
                     "unevaluatedItems", "if", "then", "else", "not", "propertyNames"}:
            normalized[key] = contract(value)
        elif key in {"allOf", "anyOf", "oneOf", "prefixItems"}:
            normalized[key] = [contract(v) for v in value]
    return normalized


def contracts_match(registered, live):
    return json.dumps(contract(registered), sort_keys=True) == json.dumps(contract(live), sort_keys=True)


class ToolCallError(RuntimeError):
    """The approved tool could not produce a verified result."""


def origin(url):
    parts = urlsplit(str(url))
    return parts.scheme, parts.hostname, parts.port or (443 if parts.scheme == "https" else 80)


@asynccontextmanager
async def connect(endpoint):
    expected = origin(endpoint.url)

    async def check_origin(request):
        if origin(request.url) != expected:
            raise ValueError("MCP origin changed")

    def http_client(**kwargs):
        client = create_mcp_http_client(**kwargs)
        client.event_hooks["request"].append(check_origin)
        return client

    async with AsyncExitStack() as stack:
        if endpoint.transport == "sse":
            transport = sse_client(endpoint.url, headers=endpoint.headers, httpx_client_factory=http_client)
        elif endpoint.transport == "streamable_http":
            http = await stack.enter_async_context(http_client(headers=endpoint.headers))
            transport = streamable_http_client(endpoint.url, http_client=http)
        else:
            raise ValueError("Unsupported MCP transport")
        yield await stack.enter_async_context(Client(transport, mode="auto"))


async def list_all(client):
    cursor = None
    seen = set()
    tools = []
    while True:
        page = await client.list_tools(cursor=cursor)
        tools.extend(page.tools)
        cursor = page.next_cursor
        if cursor is None:
            return tools
        if cursor in seen:
            raise ValueError("Repeated MCP listing cursor")
        seen.add(cursor)


class MCPTransport:
    async def list_tools(self, endpoint):
        async with connect(endpoint) as client:
            return await list_all(client)

    async def call(self, endpoint, name, arguments, *, before_send):
        async with connect(endpoint) as client:
            # Populate this session's parameter headers and check the live contract before dispatch.
            matches = [tool for tool in await list_all(client) if tool.name == name]
            if len(matches) != 1 or not contracts_match(endpoint.schemas[name], matches[0].input_schema):
                error = ToolCallError(f"{name} 无法核实结果：工具定义已变更。")
            else:
                try:
                    # High-level Client.call_tool can relist and replay on a header mismatch.
                    before_send()
                    return await client.session.call_tool(name, arguments)
                except ToolCallError as exc:
                    error = exc
                except MCPError:
                    error = ToolCallError(f"{name} 无法核实结果：端点拒绝了本次调用。")
        # Raise outside the SDK task group so this tool failure keeps its own exception type.
        raise error
