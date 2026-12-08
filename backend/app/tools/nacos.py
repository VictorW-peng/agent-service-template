import asyncio
import json
import logging
import os
import re
from dataclasses import dataclass, field
from time import monotonic

import httpx

from ..settings import NacosSettings

logger = logging.getLogger(__name__)


class RegistryError(RuntimeError):
    def __init__(self, reason: str, *, retryable: bool = False):
        super().__init__(reason)
        self.retryable = retryable


@dataclass(frozen=True)
class Binding:
    name: str
    version: str
    tools: frozenset[str] | None
    model_tools: frozenset[str] | None
    description: str
    credential_origin: str = ""
    headers_from_env: dict[str, str] = field(default_factory=dict, repr=False)


@dataclass(frozen=True)
class Endpoint:
    url: str
    transport: str
    headers: dict[str, str] = field(repr=False)
    schemas: dict[str, dict]


def _names(value):
    if not isinstance(value, list) or not all(isinstance(n, str) and n.strip() for n in value):
        raise RegistryError("invalid tool name list")
    return frozenset(value)


def _binding(name, value):
    if isinstance(value, str):
        value = {"version": value, "tools": "*"}
    if not name.strip() or not isinstance(value, dict):
        raise RegistryError("invalid service binding")
    if value.keys() - {"version", "tools", "modelTools", "description", "credentialOrigin", "headersFromEnv"}:
        raise RegistryError("unknown binding field")
    version = value.get("version")
    if (not isinstance(version, str) or not re.fullmatch(r"[\w.+-]+", version)
            or version.lower() == "latest"):
        raise RegistryError("invalid exact version")
    tools = None if value.get("tools") == "*" else _names(value.get("tools"))
    model_tools = _names(value["modelTools"]) if "modelTools" in value else None
    if tools is not None and model_tools is not None and not model_tools <= tools:
        raise RegistryError("modelTools exceeds approved tools")
    description = value.get("description", name)
    if not isinstance(description, str):
        raise RegistryError("invalid service description")
    origin = value.get("credentialOrigin", "")
    refs = value.get("headersFromEnv", {})
    if not isinstance(refs, dict) or not isinstance(origin, str) or bool(refs) != bool(origin):
        raise RegistryError("incomplete endpoint credential configuration")
    if origin:
        url = _http_url(origin)
        if url.path not in ("", "/"):
            raise RegistryError("credential origin contains path")
        for header, ref in refs.items():
            if (not re.fullmatch(r"[A-Za-z0-9_-]+", header)
                    or header.lower() in {"host", "content-length", "transfer-encoding", "connection"}
                    or not isinstance(ref, str) or not re.fullmatch(r"MCP_[A-Za-z0-9_]+", ref)):
                raise RegistryError("invalid endpoint credential reference")
    return Binding(name, version, tools, model_tools, description, origin, refs)


def _http_url(value):
    try:
        url = httpx.URL(value)
    except (ValueError, httpx.InvalidURL):
        raise RegistryError("invalid HTTP address") from None
    if (url.scheme not in ("http", "https") or not url.host or url.userinfo
            or url.query or url.fragment or "\\" in value):
        raise RegistryError("invalid HTTP address")
    return url


def _headers(binding, endpoint_url):
    if not binding.headers_from_env:
        return {}
    actual = _http_url(endpoint_url)
    approved = _http_url(binding.credential_origin)
    if (actual.scheme, actual.host, actual.port) != (approved.scheme, approved.host, approved.port):
        raise RegistryError("endpoint credential origin mismatch")
    headers = {}
    for header, ref in binding.headers_from_env.items():
        value = os.getenv(ref, "")
        if not value.strip() or not value.isascii() or any(ord(c) < 32 or ord(c) == 127 for c in value):
            raise RegistryError("endpoint credential missing or invalid")
        headers[header] = value
    return headers


class NacosRegistry:
    def __init__(self, settings=None, *, transport=None):
        self.settings = settings or NacosSettings()
        self._login_lock = asyncio.Lock()
        self._token = ""
        self._expires = 0.0
        self.configured = bool(self.settings.data_id)
        self._client = httpx.AsyncClient(transport=transport, timeout=5, follow_redirects=False)

    async def __aenter__(self):
        await self._client.__aenter__()
        return self

    async def __aexit__(self, *args):
        await self._client.__aexit__(*args)

    async def _get(self, path, **params):
        s = self.settings
        _http_url(s.base_url)
        if not s.namespace:
            raise RegistryError("missing namespace")
        headers = await self._auth_headers()
        result = await self._request("GET", path, headers=headers, params={"namespaceId": s.namespace, **params})
        code = result.get("code")
        if type(code) is not int or "data" not in result:
            raise RegistryError("invalid Nacos response")
        if code != 0:
            raise RegistryError(f"Nacos business code {code}")
        return result["data"]

    async def _request(self, method, path, **kwargs):
        try:
            response = await self._client.request(method, self.settings.base_url + path, **kwargs)
        except httpx.RequestError:
            raise RegistryError("Nacos connection failed", retryable=True) from None
        status = response.status_code
        if not 200 <= status < 300:
            retryable = status >= 500 or status in (408, 429)
            if status == 404 and path == "/v3/client/ai/mcp":
                try:
                    error = response.json()
                except ValueError:
                    error = None
                # Nacos 3.3.1 MCP_SERVER_NOT_FOUND / MCP_SEVER_VERSION_NOT_FOUND.
                retryable = isinstance(error, dict) and error.get("code") in (50000, 50001)
            raise RegistryError(f"Nacos HTTP {status}", retryable=retryable)
        try:
            result = response.json()
        except ValueError:
            raise RegistryError("invalid Nacos JSON response") from None
        if not isinstance(result, dict):
            raise RegistryError("invalid Nacos response")
        return result

    async def _auth_headers(self):
        s = self.settings
        if s.auth_mode == "none":
            return {}
        if s.auth_mode == "access_token" and s.access_token:
            return {"accessToken": s.access_token}
        if s.auth_mode != "password" or not s.username or not s.password:
            raise RegistryError("invalid Nacos authentication settings")
        async with self._login_lock:
            if monotonic() >= self._expires:
                result = await self._request("POST", "/v3/auth/user/login",
                                             data={"username": s.username, "password": s.password})
                token, ttl = result.get("accessToken"), result.get("tokenTtl")
                if not isinstance(token, str) or not token or type(ttl) is not int or ttl <= 0:
                    raise RegistryError("invalid Nacos login response")
                self._token = token
                self._expires = monotonic() + ttl * 0.9
            return {"accessToken": self._token}

    async def read_bindings(self):
        if not self.configured:
            return {}
        data = await self._get("/v3/client/cs/config", dataId=self.settings.data_id,
                               groupName=self.settings.config_group)
        try:
            policy = json.loads(data["content"])
        except (ValueError, TypeError, KeyError):
            raise RegistryError("invalid binding configuration") from None
        if not isinstance(policy, dict):
            raise RegistryError("invalid binding configuration")
        bindings = {}
        for name, value in policy.items():
            try:
                bindings[name] = _binding(name, value)
            except RegistryError as exc:
                logger.warning("Ignoring MCP binding service=%r version=%r reason=%s",
                               name, value.get("version") if isinstance(value, dict) else None, exc)
        return bindings

    async def resolve(self, binding: Binding) -> list[Endpoint]:
        record = await self._get("/v3/client/ai/mcp", mcpName=binding.name, version=binding.version)
        if not isinstance(record, dict):
            raise RegistryError("invalid service record")
        detail = record.get("versionDetail") or {}
        if not isinstance(detail, dict):
            raise RegistryError("invalid version detail")
        versions = [v for v in (record.get("version"), detail.get("version")) if v is not None]
        if (record.get("name") != binding.name or record.get("namespaceId") != self.settings.namespace
                or not versions or any(v != binding.version for v in versions)):
            raise RegistryError("service identity or version mismatch")
        if record.get("enabled", True) is not True or record.get("status", "active") not in ("active", "deprecated"):
            raise RegistryError("service disabled or offline", retryable=True)
        front = record.get("frontendEndpoints")
        endpoints = front or record.get("backendEndpoints")
        protocol = (record.get("frontProtocol") or record.get("protocol")) if front else record.get("protocol")
        transport = {"mcp-streamable": "streamable_http", "mcp-sse": "sse"}.get(str(protocol))
        if not transport:
            raise RegistryError("unsupported MCP protocol")
        if not isinstance(endpoints, list) or not endpoints:
            raise RegistryError("remote endpoint unavailable", retryable=True)
        schemas = _schemas(record.get("toolSpec"))
        candidates = []
        for index, entry in enumerate(endpoints):
            try:
                if not isinstance(entry, dict):
                    raise RegistryError("invalid registered endpoint")
                url = _endpoint_url(entry)
                candidates.append(Endpoint(url, transport, _headers(binding, url), schemas))
            except RegistryError as exc:
                logger.warning("MCP endpoint excluded service=%s version=%s reason=%s", binding.name, binding.version, exc)
                if not candidates and index + 1 == len(endpoints):
                    raise
        return candidates


def _endpoint_url(endpoint):
    scheme = endpoint.get("protocol")
    host = endpoint.get("address")
    port = endpoint.get("port")
    path = endpoint.get("path")
    if (scheme not in ("http", "https") or not isinstance(host, str) or not host
            or not re.fullmatch(r"[a-zA-Z0-9.:\[\]-]+", host)
            or type(port) is not int or not 0 < port < 65536
            or not isinstance(path, str) or not path.startswith("/") or path.startswith("//")
            or any(c in path for c in "\\?#\r\n")):
        raise RegistryError("invalid registered endpoint")
    try:
        return str(httpx.URL(scheme=scheme, host=host.strip("[]"), port=port, path=path))
    except (ValueError, httpx.InvalidURL):
        raise RegistryError("invalid registered endpoint") from None


def _schemas(spec):
    if not isinstance(spec, dict) or not isinstance(spec.get("tools"), list):
        raise RegistryError("missing registered tool definitions")
    metadata = spec.get("toolsMeta", {})
    if not isinstance(metadata, dict):
        raise RegistryError("invalid registered tool metadata")
    result = {}
    seen = set()
    for tool in spec["tools"]:
        name = tool.get("name") if isinstance(tool, dict) else None
        if not isinstance(name, str) or not name:
            continue
        meta = metadata.get(name, {})
        if name in seen:
            result.pop(name, None)
            continue
        seen.add(name)
        if (isinstance(meta, dict) and meta.get("enabled", True) is True
                and isinstance(tool.get("inputSchema"), dict)):
            result[name] = tool["inputSchema"]
    return result
