"""Isolated ASGI security middleware and log sanitizer for the embedded /mcp endpoint."""
from __future__ import annotations

import hmac
import logging
import re
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from uuid import uuid4

from starlette.datastructures import MutableHeaders
from starlette.responses import PlainTextResponse
from starlette.routing import get_route_path
from starlette.types import ASGIApp, Message, Receive, Scope, Send

_SAFE_REQUEST_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")
_COMPACT_JWT_RE = re.compile(r"[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}")
_BEARER_RE = re.compile(r"(?i)\bBearer\s+[^\s,;\"']+")

_SANITIZED_LOGGERS = (
    "mcp.server",
    "mcp.server.lowlevel.server",
    "mcp.server.streamable_http",
    "mcp.server.streamable_http_manager",
    "mcp.server._streamable_http_modern",
    "mcp.server.runner",
    "mcp.server.connection",
    "mcp.server.context",
    "mcp.server.request_state",
    "mcp.server.session",
    "mcp.server.subscriptions",
    "mcp.server.transport_security",
    "mcp.server.validation",
    "mcp.shared.dispatcher",
    "mcp.shared.direct_dispatcher",
    "mcp.shared.jsonrpc_dispatcher",
    "httpx",
    "httpx2",
    "httpcore",
    "httpcore.http11",
    "httpcore.connection",
    "httpcore.proxy",
)

_EXCEPTION_STRIPPED_PREFIXES = (
    "mcp.server",
    "mcp.shared",
    "httpx",
    "httpx2",
    "httpcore",
)


def _is_mcp_path(path: str) -> bool:
    return path == "/mcp" or path.startswith("/mcp/")


def _extract_headers(scope: Scope, target_name: bytes) -> list[str]:
    values: list[str] = []
    for raw_name, raw_value in scope.get("headers", ()):
        if raw_name.lower() == target_name:
            try:
                values.append(raw_value.decode("latin-1"))
            except UnicodeDecodeError:
                values.append("")
    return values


def _sanitize_http_request_id(scope: Scope) -> str:
    values = _extract_headers(scope, b"x-request-id")
    if len(values) == 1:
        candidate = values[0].strip()
        if candidate and _SAFE_REQUEST_ID_RE.fullmatch(candidate):
            return candidate
    return uuid4().hex


def _verify_bearer(scope: Scope, expected_token: str) -> bool:
    values = _extract_headers(scope, b"authorization")
    if len(values) != 1:
        return False
    header = values[0].strip()
    scheme, sep, token = header.partition(" ")
    if not sep or scheme.lower() != "bearer" or not token or any(ch.isspace() for ch in token):
        return False
    return hmac.compare_digest(token.encode("utf-8"), expected_token.encode("utf-8"))


class MCPSecurityMiddleware:
    """ASGI security seam strictly scoped to /mcp and /mcp/* without touching browser cookies."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        path = get_route_path(scope)
        if not _is_mcp_path(path):
            return await self.app(scope, receive, send)

        http_request_id = _sanitize_http_request_id(scope)

        async def send_with_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                headers["X-Request-ID"] = http_request_id
                headers["Cache-Control"] = "no-store"
            await send(message)

        app_obj = scope.get("app")
        state = getattr(app_obj, "state", None)
        mcp_service = getattr(state, "mcp_service", None)
        shutting_down = bool(getattr(state, "shutting_down", False))

        if mcp_service is None or shutting_down or mcp_service.is_shutting_down:
            response = PlainTextResponse("MCP service unavailable", status_code=503)
            return await response(scope, receive, send_with_headers)

        expected_token: str | None = mcp_service.bearer_token
        if expected_token is not None and not _verify_bearer(scope, expected_token):
            response = PlainTextResponse(
                "Unauthorized",
                status_code=401,
                headers={"WWW-Authenticate": "Bearer"},
            )
            return await response(scope, receive, send_with_headers)

        if path != "/mcp":
            response = PlainTextResponse("Not Found", status_code=404)
            return await response(scope, receive, send_with_headers)

        await self.app(scope, receive, send_with_headers)


def scrub_sensitive_text(text: str) -> str:
    """Redact compact JWTs and Bearer tokens from log strings."""
    cleaned = _BEARER_RE.sub("Bearer [REDACTED]", text)
    return _COMPACT_JWT_RE.sub("[REDACTED_JWT]", cleaned)


class MCPLogSanitizer(logging.Filter):
    """Logging filter preventing JWT, Bearer token, or raw frame payload leakage from SDK logs."""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            rendered = record.getMessage()
        except Exception:
            rendered = str(record.msg)
        scrubbed = scrub_sensitive_text(rendered)
        if record.name.startswith(_EXCEPTION_STRIPPED_PREFIXES) and record.levelno >= logging.WARNING:
            record.exc_info = None
            record.exc_text = None
            record.stack_info = None
        exc_text_dirty = isinstance(record.exc_text, str) and scrub_sensitive_text(record.exc_text) != record.exc_text
        stack_dirty = isinstance(record.stack_info, str) and scrub_sensitive_text(record.stack_info) != record.stack_info
        if scrubbed != rendered or exc_text_dirty or stack_dirty:
            record.msg = scrubbed
            record.args = ()
            record.exc_info = None
            record.exc_text = None
            record.stack_info = None
        return True


@contextmanager
def install_mcp_log_sanitizer() -> Iterator[MCPLogSanitizer]:
    """Attach MCPLogSanitizer to MCP server and HTTP transport loggers for a handle's lifetime."""
    sanitizer = MCPLogSanitizer()
    with ExitStack() as stack:
        for name in _SANITIZED_LOGGERS:
            logger = logging.getLogger(name)
            logger.addFilter(sanitizer)
            stack.callback(logger.removeFilter, sanitizer)
        yield sanitizer


__all__ = [
    "MCPLogSanitizer",
    "MCPSecurityMiddleware",
    "install_mcp_log_sanitizer",
    "scrub_sensitive_text",
]
