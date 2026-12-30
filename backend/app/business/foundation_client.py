"""Stateless, service-authenticated client for the application's access v1 operations."""
import asyncio
import os
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from functools import partial
from uuid import uuid4

import httpx
from fastapi import HTTPException

from app.extensions import selected_environment


TOOLING_SCOPE = "tooling:in-use:v1"


def build_client(environ: Mapping[str, str] | None = None, *,
                 transport: httpx.AsyncBaseTransport | None = None) -> "FoundationClient | None":
    env = os.environ if environ is None else environ
    enabled = env.get("AGENT_BRIDGE_ENABLED", "false")
    if enabled == "false":
        return None
    if enabled != "true":
        raise ValueError("Invalid AGENT_BRIDGE_ENABLED")
    if env.get("AGENT_LIGHT_ENABLED", "false") != "false" or env.get("AGENT_API_PREFIX", "/api").strip() != "/api":
        raise ValueError("AGENT_API_PREFIX conflicts with bridge mode")
    if env.get("AGENT_AUTH_MODE", "required") != "required":
        raise ValueError("AGENT_AUTH_MODE must be required for bridge mode")
    environment = selected_environment() if environ is None else env.get("APP_ENV", "local")
    if environment not in ("local", "test", "production"):
        raise ValueError("Invalid APP_ENV")
    app_id = env.get("AGENT_ID", "")
    if not app_id or app_id.strip() != app_id or not app_id.isprintable():
        raise ValueError("Explicit AGENT_ID required")
    cookie = env.get("AGENT_BRIDGE_COOKIE_NAME", "")
    if not re.fullmatch(rf"app_session_[a-zA-Z0-9_-]+_{environment}", cookie):
        raise ValueError("Invalid AGENT_BRIDGE_COOKIE_NAME")
    token = env.get("AGENT_BRIDGE_TOKEN", "")
    other_secrets = ("TOKEN_SECRET", "MCP_DELEGATION_SECRET", "MCP_SERVICE_AUTH_VALUE",
                     "AGENT_MCP_BEARER_TOKEN", "AGENT_MCP_DELEGATION_SECRET")
    if (not re.fullmatch(r"[!-~]+", token) or "," in token or token.startswith("REPLACE_WITH_")
            or any(token == env.get(key) for key in other_secrets)):
        raise ValueError("Independent AGENT_BRIDGE_TOKEN required")
    base = env.get("AGENT_BRIDGE_BASE_URL", "")
    try:
        url = httpx.URL(base)
        host = url.host  # HTTPX decodes international hostnames on access.
    except (httpx.InvalidURL, UnicodeError):
        raise ValueError("Invalid AGENT_BRIDGE_BASE_URL") from None
    if ":" not in host and (len(url.raw_host) > 253 or not all(
        re.fullmatch(rb"[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?", label)
        for label in url.raw_host.split(b".")
    )):
        raise ValueError("Invalid AGENT_BRIDGE_BASE_URL")
    loopback = host in ("localhost", "127.0.0.1", "::1")
    if env.get("AGENT_CONTAINER") == "1" and (loopback or url.scheme != "https"):
        raise ValueError("AGENT_BRIDGE_BASE_URL requires trusted container HTTPS or native loopback")
    local = environment != "production" and loopback
    if (not host or url.userinfo
            or not re.fullmatch(r"https?://(?:\[[0-9a-fA-F:.]+\]|[^:/?#@\s\\\[\]]+)(?::[0-9]+)?/?", base)
            or (url.port is not None and not 1 <= url.port <= 65535) or (url.scheme != "https" and not local)):
        raise ValueError("AGENT_BRIDGE_BASE_URL must be a trusted HTTPS origin or local loopback")
    # Load the CA bundle before the access deadline. Only the TLS context is shared.
    new_transport = (lambda: transport) if transport is not None else partial(
        httpx.AsyncHTTPTransport, verify=httpx.create_ssl_context(trust_env=False), trust_env=False
    )
    return FoundationClient(app_id, cookie, base.rstrip("/"), token, new_transport)


def _unique_object(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("Duplicate response field")
    return obj


def _valid_text(value):
    return isinstance(value, str) and bool(value.strip()) and value.isprintable()


@dataclass(frozen=True)
class FoundationClient:
    app_id: str
    cookie_name: str
    _base: str = field(repr=False)
    _token: str = field(repr=False)
    _new_transport: Callable[[], httpx.AsyncBaseTransport] = field(repr=False)

    async def _post(self, operation, body, *, credentials=None):
        headers = {"X-Agent-Service-Token": self._token, "X-Request-ID": uuid4().hex,
                   "Cache-Control": "no-store", "Accept": "application/json"}
        if credentials is not None:
            headers.update({name: credentials[name] for name in ("Authorization", "Cookie", "Origin", "X-App-Client")
                            if name in credentials})
        try:
            request = httpx.Request("POST", f"{self._base}/api/internal/agent/v1/{operation}",
                                    json={**body, "app_id": self.app_id}, headers=headers)
            # A single transport exchange has no cookie jar, redirects or HTTP client request logging.
            async with asyncio.timeout(5), self._new_transport() as transport:
                response = await transport.handle_async_request(request)
                try:
                    if response.headers.get("content-type", "").split(";")[0].strip().lower() != "application/json":
                        raise ValueError
                    await response.aread()
                    data = response.json(object_pairs_hook=_unique_object)
                finally:
                    await response.aclose()
        except (httpx.HTTPError, TimeoutError, ValueError, RecursionError, OSError):
            raise RuntimeError("Application unavailable") from None
        if response.status_code == 200 and isinstance(data, dict):
            return data
        if operation == "resolve":
            if response.status_code == 400 and data == {"error": {"code": "invalid_request"}}:
                raise HTTPException(400, "invalid_request")
            if response.status_code == 403 and data == {"error": {"code": "origin_denied"}}:
                raise HTTPException(403, "origin_denied")
        if (response.status_code == 401 and data == {"error": {"code": "unauthenticated"}}
                or operation != "resolve" and response.status_code == 403 and data == {"error": {"code": "access_denied"}}):
            raise PermissionError("Application access denied")
        raise RuntimeError("Application unavailable")

    async def resolve(self, method: str, credentials: dict[str, str]) -> tuple[str, str]:
        data = await self._post("resolve", {"method": method}, credentials=credentials)
        user, ref = data.get("user_id"), data.get("session_ref")
        if (data.keys() != {"user_id", "session_ref"} or not isinstance(user, str)
                or not re.fullmatch("[1-9][0-9]{0,254}", user) or not _valid_text(ref) or ref != ref.strip()):
            raise RuntimeError("Invalid application login")
        return user, ref

    async def decide(self, *, user_id: str, session_ref: str, target: dict) -> None:
        data = await self._post("decide", {"user_id": user_id, "session_ref": session_ref, "target": target})
        expected = {"allowed": True}
        if target["kind"] == "tool":
            expected["scope_ref"] = TOOLING_SCOPE
        if data.get("allowed") is not True or data != expected:
            raise RuntimeError("Invalid application decision")

    async def in_use(self, *, user_id: str, session_ref: str, run_id: str, invocation_id: str) -> list[dict]:
        if not all(_valid_text(value) for value in (user_id, session_ref, run_id, invocation_id)):
            raise PermissionError("Missing tooling context")
        data = await self._post("tooling/in-use", {"user_id": user_id, "session_ref": session_ref,
                                                  "scope_ref": TOOLING_SCOPE, "run_id": run_id,
                                                  "invocation_id": invocation_id})
        if data.keys() != {"items"} or not isinstance(data["items"], list):
            raise RuntimeError("Invalid tooling result")
        for item in data["items"]:
            if (not isinstance(item, dict) or item.keys() != {"id", "name"} or type(item["id"]) is not int
                    or item["id"] <= 0 or not _valid_text(item["name"])):
                raise RuntimeError("Invalid tooling item")
        return data["items"]
