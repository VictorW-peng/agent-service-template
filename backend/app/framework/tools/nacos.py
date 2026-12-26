import json
import logging
import os
import re
from collections.abc import Mapping
from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import dataclass, field
from types import MappingProxyType

import httpx
from v2.nacos import ConfigParam, NacosConfigService
from v2.nacos.ai.model.ai_param import GetMcpServerParam, SubscribeMcpServerParam
from v2.nacos.ai.nacos_ai_service import NacosAIService

from ..config.settings import NacosSettings
from .declarations import DEFAULT_ISSUER, DEFAULT_TTL, POLICY_FIELDS, PolicyRef, service_policies
from .diagnostics import catalog_log
from .nacos_sdk import RegistryError, http_url, open_sdk_client, sdk_errors as _sdk_errors

logger = logging.getLogger(__name__)


class InvalidBindingConfig(RegistryError):
    """The registry responded, but its deployment declarations cannot be parsed."""


@dataclass(frozen=True)
class Binding:
    name: str
    version: str | None
    tools: frozenset[str] | None
    model_tools: frozenset[str] | None
    description: str
    credential_origin: str = ""
    headers_from_env: dict[str, str] = field(default_factory=dict, repr=False)
    policies: Mapping[str, PolicyRef] = field(default_factory=dict, repr=False)
    issuer: str = DEFAULT_ISSUER
    ttl_seconds: int = DEFAULT_TTL
    invalid_policies: frozenset[str] = field(default_factory=frozenset, repr=False)

    def __post_init__(self):
        object.__setattr__(self, "policies", MappingProxyType(dict(self.policies)))

    @property
    def source(self):
        return "static" if self.version is None else "nacos"

    def same_credentials(self, other: "Binding") -> bool:
        return (self.credential_origin == other.credential_origin
                and self.headers_from_env == other.headers_from_env)

    def policy_version(self, name):
        ref = self.policies.get(name)
        if ref is None or not ref.write_contract:
            return ref
        receipt = ref.receipt_tool
        return (ref, self.issuer, self.ttl_seconds, self.policies.get(receipt),
                self.tools is None or receipt in self.tools)


@dataclass(frozen=True)
class Endpoint:
    url: str
    transport: str
    headers: dict[str, str] = field(repr=False)
    schemas: dict[str, dict]
    receipt_tool: str | None = None


def tool_names(value):
    if not isinstance(value, list) or not all(isinstance(n, str) and n.strip() for n in value):
        raise RegistryError("invalid tool name list")
    return frozenset(value)


def _binding(name, value, errors):
    if isinstance(value, str):
        value = {"version": value, "tools": "*"}
    if not name.strip() or not isinstance(value, dict):
        raise RegistryError("invalid service binding")
    if value.keys() - POLICY_FIELDS - {"version", "tools", "modelTools", "description", "credentialOrigin", "headersFromEnv"}:
        raise RegistryError("unknown binding field")
    version = value.get("version")
    if (not isinstance(version, str) or not re.fullmatch(r"[\w.+-]+", version)
            or version.lower() == "latest"
            or re.fullmatch(r"v?(?:\d+\.)*[x+](?:\.x)*", version, re.I)):
        raise RegistryError("invalid exact version")
    tools = None if value.get("tools") == "*" else tool_names(value.get("tools"))
    model_tools = tool_names(value["modelTools"]) if "modelTools" in value else None
    if tools is not None and model_tools is not None and not model_tools <= tools:
        raise RegistryError("modelTools exceeds approved tools")
    description = value.get("description", name)
    if not isinstance(description, str):
        raise RegistryError("invalid service description")
    origin, refs = credentials(value)
    policies = service_policies(value, tools, errors)
    return Binding(name, version, tools, model_tools, description, origin, refs, *policies, frozenset(errors) - {None})


def credentials(value):
    origin = value.get("credentialOrigin", "")
    refs = value.get("headersFromEnv", {})
    if not isinstance(refs, dict) or not isinstance(origin, str) or bool(refs) != bool(origin):
        raise RegistryError("incomplete endpoint credential configuration")
    if origin:
        url = http_url(origin)
        if url.path not in ("", "/"):
            raise RegistryError("credential origin contains path")
        for header, ref in refs.items():
            if (not re.fullmatch(r"[A-Za-z0-9_-]+", header)
                    or header.lower() in {"host", "content-length", "transfer-encoding", "connection"}
                    or not isinstance(ref, str) or not re.fullmatch(r"MCP_[A-Za-z0-9_]+", ref)
                    or ref.upper() == "MCP_DELEGATION_SECRET"):
                raise RegistryError("invalid endpoint credential reference")
    return origin, refs


def endpoint_headers(binding, endpoint_url):
    if not binding.headers_from_env:
        return {}
    actual = http_url(endpoint_url)
    approved = http_url(binding.credential_origin)
    if (actual.scheme, actual.host, actual.port) != (approved.scheme, approved.host, approved.port):
        raise RegistryError("endpoint credential origin mismatch")
    headers = {}
    for header, ref in binding.headers_from_env.items():
        value = os.getenv(ref, "")
        if not value.strip() or not value.isascii() or any(ord(c) < 32 or ord(c) == 127 for c in value):
            raise RegistryError("endpoint credential missing or invalid")
        headers[header] = value
    return headers


class Watch:
    def __init__(self, on_change):
        self.on_change = on_change
        self.resources = AsyncExitStack()
        self.active = True
        self.subscribed_detail = None
        self.out_of_sync = False

    async def on_disconnect(self):
        if self.active:
            await self.on_change("disconnected")

    async def on_connected(self):
        if self.active:
            await self.on_change("reconnected")

    async def aclose(self):
        if self.active:
            self.active = False
            try:
                await self.resources.aclose()
            except Exception:
                catalog_log(logger, "nacos", "subscription_cleanup_failed")


class Bindings(dict):
    """Retain declarations even when individual bindings fail validation."""

    def __init__(self, policy):
        super().__init__()
        self.declared = frozenset(policy)
        self.errors = []


_DUPLICATE = object()


def _unique_fields(pairs):
    # Keep the containing service and other tools available for independent validation.
    fields = {}
    for key, value in pairs:
        fields[key] = _DUPLICATE if key in fields else value
    return fields


def parse_bindings(content):
    if content == "":
        return {}
    try:
        policy = json.loads(content, object_pairs_hook=_unique_fields)
    except (ValueError, TypeError, RecursionError):
        raise InvalidBindingConfig("invalid binding configuration") from None
    if not isinstance(policy, dict):
        raise InvalidBindingConfig("invalid binding configuration")
    bindings = Bindings(policy)
    for position, (name, value) in enumerate(policy.items(), 1):
        errors = {}
        try:
            bindings[name] = _binding(name, value, errors)
        except (RegistryError, ValueError) as exc:
            if value is _DUPLICATE or isinstance(value, dict) and value.keys() & POLICY_FIELDS:
                bindings.errors.append(f"nacos service entry {position}: {exc}")
            catalog_log(logger, "nacos", "invalid_binding")
        if errors:
            bindings.errors.extend(f"nacos service entry {position}: {reason}" for reason in errors.values())
            catalog_log(logger, "nacos", "invalid_policy", status="disabled")
    return bindings


class NacosRegistry:
    def __init__(self, settings=None):
        self.settings = settings or NacosSettings()
        self.configured = bool(self.settings.data_id)
        self.namespace = self.settings.namespace
        self._watches: dict[tuple[str, str, str] | None, Watch] = {}

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        for watch in list(self._watches.values()):
            await watch.aclose()

    @asynccontextmanager
    async def _opening(self, key, on_change, factory):
        prior = self._watches.get(key)
        if prior:
            await prior.aclose()
        watch = Watch(on_change)
        self._watches[key] = watch

        def forget():
            if self._watches.get(key) is watch:
                del self._watches[key]

        watch.resources.callback(forget)
        try:
            with _sdk_errors():
                mode = "config" if key is None else "ai"
                watch.client, watch.rpc = await open_sdk_client(
                    factory,
                    self.settings,
                    watch.resources,
                    mode=mode,
                    check_config_location=True,
                )
                await watch.rpc.register_connection_listener(watch)
                yield watch
        except BaseException:
            await watch.aclose()
            raise

    async def watch_bindings(self, on_change):
        async with self._opening(None, on_change, NacosConfigService) as watch:
            s = self.settings

            async def listener(tenant, group, data_id, content):
                if watch.active and (tenant, group, data_id) == (s.namespace, s.config_group, s.data_id):
                    await on_change()

            args = s.data_id, s.config_group, listener
            watch.resources.push_async_callback(watch.client.remove_listener, *args)
            await watch.client.add_listener(*args)
        return watch

    async def read_bindings(self):
        if not self.configured:
            return {}
        param = ConfigParam(data_id=self.settings.data_id, group=self.settings.config_group)
        with _sdk_errors():
            content = await self._watches[None].client.get_config(param)
        return parse_bindings(content)

    async def watch_service(self, key, on_change):
        namespace, name, version = key
        if namespace != self.namespace:
            raise RegistryError("wrong subscription namespace")
        async with self._opening(key, on_change, NacosAIService) as watch:
            async def listener(mcp_id, tenant, service, detail):
                if (watch.active and (tenant, service) == (namespace, name)
                        and detail.versionDetail and detail.versionDetail.version == version):
                    watch.subscribed_detail = detail
                    await on_change()

            param = SubscribeMcpServerParam(mcp_name=name, version=version, subscribe_callback=listener)
            watch.resources.push_async_callback(watch.client.unsubscribe_mcp_server, param)
            await watch.client.subscribe_mcp_server(param)
        return watch

    async def resolve(self, binding: Binding) -> list[Endpoint]:
        watch = self._watches.get((self.namespace, binding.name, binding.version))
        if not watch or not watch.active:
            raise RegistryError("missing service subscription")
        param = GetMcpServerParam(mcp_name=binding.name, version=binding.version)
        # Without a live connection the SDK reports missing capabilities (501).
        if not watch.rpc.is_running():
            raise RegistryError("Nacos AI connection interrupted", transient=True)
        with _sdk_errors():
            response = await watch.client.get_mcp_server(param)
        if response is None:
            raise RegistryError("missing service record", retryable=True)
        # Direct reads do not advance the SDK subscription cache. A rollback
        # to its last value can therefore be silent, even with no callable tools.
        watch.out_of_sync = watch.subscribed_detail is not None and response != watch.subscribed_detail
        record = response.model_dump(exclude_none=True)
        detail = record.get("versionDetail") or {}
        if not isinstance(detail, dict):
            raise RegistryError("invalid version detail")
        if (record.get("name") != binding.name or record.get("namespaceId") != self.settings.namespace
                or detail.get("version") != binding.version or record.get("version", binding.version) != binding.version):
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
                candidates.append(Endpoint(url, transport, endpoint_headers(binding, url), schemas))
            except RegistryError:
                catalog_log(logger, "nacos", "endpoint_excluded")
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
