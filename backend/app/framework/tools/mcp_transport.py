import json
import logging
import re
import sys
import time
from collections import OrderedDict
from contextlib import ExitStack, asynccontextmanager, contextmanager
from contextvars import ContextVar
from urllib.parse import urlsplit

import httpx2
from mcp import Client
from mcp.shared.exceptions import MCPError
from mcp.types import CONNECTION_CLOSED, REQUEST_TIMEOUT
from mcp.client.sse import sse_client
from mcp.client.streamable_http import streamable_http_client
from mcp.shared._httpx_utils import MCP_DEFAULT_TIMEOUT, MCP_DEFAULT_SSE_READ_TIMEOUT
from pydantic import ValidationError


_session = ContextVar("mcp_transport_session", default=None)


@contextmanager
def transport_logs():
    # The SDK logs raw frames and validation inputs before raising MCPError.
    # Scope the filter to this session and the tasks spawned by its client.
    def safe_record(record):
        if _session.get() is not safe_record:
            return True
        if record.levelno < logging.WARNING:
            return False
        invalid = record.exc_info and isinstance(record.exc_info[1], ValidationError)
        record.msg = "stage=mcp_transport result=%s"
        record.args = ("invalid_response" if invalid else "transport_error",)
        record.exc_info = record.exc_text = record.stack_info = None
        return True

    with ExitStack() as stack:
        stack.callback(_session.reset, _session.set(safe_record))
        for name in ("mcp.client.streamable_http", "mcp.client.sse", "mcp.shared.jsonrpc_dispatcher", "client"):
            logger = logging.getLogger(name)
            logger.addFilter(safe_record)
            stack.callback(logger.removeFilter, safe_record)
        yield


def contract(schema):
    """Normalize unordered schema keywords without changing arrays in literal JSON values."""
    if not isinstance(schema, dict):
        return schema
    normalized = dict(schema)
    for key, value in schema.items():
        if key in {"required", "enum", "type"} and isinstance(value, list):
            normalized[key] = sorted(value, key=lambda item: json.dumps(item, sort_keys=True))
        elif isinstance(value, dict) and key in {"properties", "patternProperties", "$defs", "definitions", "dependentSchemas"}:
            normalized[key] = {k: contract(v) for k, v in value.items()}
        elif key in {"items", "contains", "additionalProperties", "unevaluatedProperties",
                     "unevaluatedItems", "if", "then", "else", "not", "propertyNames"}:
            normalized[key] = contract(value)
        elif isinstance(value, list) and key in {"allOf", "anyOf", "oneOf", "prefixItems"}:
            normalized[key] = [contract(v) for v in value]
    return normalized


def contracts_match(registered, live):
    return json.dumps(contract(registered), sort_keys=True) == json.dumps(contract(live), sort_keys=True)


def live_contract_matches(endpoint, name, listed):
    matches = [tool for tool in listed if tool.name == name]
    return len(matches) == 1 and contracts_match(endpoint.schemas[name], matches[0].input_schema)


class ToolCallError(RuntimeError):
    """The approved tool could not produce a verified result."""

    def __init__(self, message, *, kind="error"):
        super().__init__(message)
        self.kind = kind


class ContractChanged(ToolCallError):
    """The selected tool no longer has the verified input contract."""


def origin(url):
    parts = urlsplit(str(url))
    port = parts.port
    if port is None:
        port = 443 if parts.scheme == "https" else 80
    return parts.scheme, parts.hostname, port


_timing = ContextVar("mcp_discovery_timing", default=None)


class DiscoveryTiming:
    """Only record fixed stage names and durations, never request or trace payloads."""

    def __init__(self, stage):
        self.stage = self.resume = stage
        self.start = self.since = time.monotonic()
        self.durations = {}

    def enter(self, stage):
        now = time.monotonic()
        self.durations[self.stage] = self.durations.get(self.stage, 0) + now - self.since
        self.stage, self.since = stage, now

    @contextmanager
    def listing(self):
        self.enter("tools/list")
        token = _timing.set(self)
        try:
            yield
        finally:
            _timing.reset(token)

    async def trace(self, event, _info):
        if event.endswith(("connect_tcp.started", "start_tls.started")):
            self.resume = self.stage
            self.enter("tls" if "tls" in event else "tcp")
        elif event.endswith(("connect_tcp.complete", "start_tls.complete")):
            self.enter(self.resume)

    def fields(self):
        now = time.monotonic()
        durations = self.durations.copy()
        durations[self.stage] = durations.get(self.stage, 0) + now - self.since
        return {"stage": self.stage, "elapsed_ms": round((now - self.start) * 1000),
                **{f"{key}_ms": round(value * 1000) for key, value in durations.items()}}

    def __str__(self):
        return " ".join(f"{key}={value}" for key, value in self.fields().items())


def transport_timeout(exc):
    timeouts = (TimeoutError, httpx2.TimeoutException)
    if isinstance(exc, ExceptionGroup):
        return exc.subgroup(timeouts) is not None
    return isinstance(exc, timeouts)


def transient_transport_error(exc):
    if isinstance(exc, ExceptionGroup):
        return all(transient_transport_error(child) for child in exc.exceptions)
    return isinstance(exc, (TimeoutError, ConnectionError, httpx2.TimeoutException, httpx2.NetworkError))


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


_ERROR_CODES = {
    "UNAUTHENTICATED", "ACCESS_DENIED", "INVALID_ARGUMENT", "CONFIRMATION_REQUIRED",
    "CONFIRMATION_INVALID", "OPERATION_CONFLICT", "LIMIT_EXCEEDED", "CONCURRENCY_EXCEEDED",
    "DEPENDENCY_TIMEOUT", "DEPENDENCY_UNAVAILABLE", "DEPENDENCY_REJECTED",
    "DEPENDENCY_INVALID_RESPONSE", "OUTPUT_TOO_LARGE", "BUSINESS_ERROR", "INTERNAL_ERROR",
}


def record_receipt(invocation, result, alias):
    """Keep only the fields designated by this call's MCP contract."""
    data, key = (result.meta, "app/tool_error") if result.is_error else (result.structured_content, alias)
    metadata = data.get(key) if isinstance(data, dict) else None
    if not isinstance(metadata, dict):
        metadata = {}
    if result.is_error:
        code = metadata.get("code")
        reason = "mcp_" + code.lower() if isinstance(code, str) and code in _ERROR_CODES else None
        invocation.record("failed", reason=reason)
        state = metadata.get("execution_state")
        if state in ("not_sent", "rejected", "completed", "unknown"):
            invocation.upstream_state = state
    else:
        invocation.record("success")
    request_id = metadata.get("request_id")
    if isinstance(request_id, str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}", request_id):
        invocation.request_id = request_id


class MCPTransport:
    def __init__(self):
        self.idle = OrderedDict()
        self.closed = False

    async def aclose(self):
        self.closed = True
        while self.idle:
            _, client = self.idle.popitem()
            await client.aclose()

    @asynccontextmanager
    async def http_client(self, endpoint, *, timeout=None):
        # Lease exclusively. MCP sessions, cookies and active calls never cross leases.
        if self.closed:
            raise RuntimeError("MCP transport closed")
        key = (endpoint.url, endpoint.transport, tuple(sorted(endpoint.headers.items())))
        client = self.idle.pop(key, None)
        if client is None:
            expected = origin(endpoint.url)

            async def check_origin(request):
                if origin(request.url) != expected:
                    raise ValueError("MCP origin changed")
                if timing := _timing.get():
                    request.extensions["trace"] = timing.trace

            client = httpx2.AsyncClient(
                trust_env=False,
                headers=endpoint.headers, event_hooks={"request": [check_origin]},
                timeout=timeout or httpx2.Timeout(MCP_DEFAULT_TIMEOUT, read=MCP_DEFAULT_SSE_READ_TIMEOUT),
                # Windows Proactor can raise WinError 10054 when closing a stale idle socket.
                limits=httpx2.Limits(max_keepalive_connections=0 if sys.platform == "win32" else 2, keepalive_expiry=60),
            )
        try:
            yield client
        except BaseException:
            await client.aclose()
            raise
        client.cookies.clear()
        if self.closed or key in self.idle:
            await client.aclose()
        else:
            self.idle[key] = client
            if len(self.idle) > 8:
                _, expired = self.idle.popitem(last=False)
                await expired.aclose()

    @asynccontextmanager
    async def connect(self, endpoint):
        with transport_logs():
            async with self._connect(endpoint) as client:
                yield client

    @asynccontextmanager
    async def _connect(self, endpoint):
        if timing := _timing.get():
            timing.enter("mcp_session")
        if endpoint.transport == "sse":
            transport = sse_client(endpoint.url, headers=endpoint.headers,
                                   httpx_client_factory=lambda **args: self.http_client(endpoint, timeout=args["timeout"]))
            async with Client(transport, mode="auto") as client:
                yield client
        elif endpoint.transport == "streamable_http":
            async with self.http_client(endpoint) as http:
                async with Client(streamable_http_client(endpoint.url, http_client=http), mode="auto") as client:
                    yield client
        else:
            raise ValueError("Unsupported MCP transport")

    async def list_tools(self, endpoint):
        async with self.connect(endpoint) as client:
            if timing := _timing.get():
                timing.enter("tools/list")
            return await list_all(client)

    async def call(self, endpoint, name, arguments, *, before_send, received):
        async with self.connect(endpoint) as client:
            # Populate this session's parameter headers and check the live contract before dispatch.
            listed = await list_all(client)
            required = (name, endpoint.receipt_tool) if endpoint.receipt_tool else (name,)
            if not all(live_contract_matches(endpoint, tool, listed) for tool in required):
                error = ContractChanged(f"{name} 无法核实结果：工具定义已变更。")
            else:
                try:
                    meta = await before_send()
                except Exception as exc:
                    # Keep local audit and authorization errors out of the SDK task group.
                    error = exc
                else:
                    try:
                        # High-level Client.call_tool can relist and replay on a header mismatch.
                        result = await client.session.call_tool(name, arguments, meta=meta)
                    except MCPError as exc:
                        # The SDK also reports lost replies through MCPError.
                        if exc.error.code == CONNECTION_CLOSED:
                            error = ConnectionError()
                        elif exc.error.code == REQUEST_TIMEOUT:
                            error = TimeoutError()
                        else:
                            error = ToolCallError(f"{name} 无法核实结果：端点拒绝了本次调用。")
                    else:
                        received(result)
                        return result
        # Raise outside the SDK task group so this tool failure keeps its own exception type.
        raise error
