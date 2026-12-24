import asyncio
import json
import logging
import os
import re
from collections.abc import Mapping
from contextlib import AsyncExitStack, asynccontextmanager, contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from tempfile import TemporaryDirectory
from types import MappingProxyType

from aiohttp import ClientConnectionError
import grpc
import httpx
from v2.nacos import ClientConfig, ConfigParam, NacosConfigService, NacosException
from v2.nacos.ai.model.ai_param import GetMcpServerParam, SubscribeMcpServerParam
from v2.nacos.ai.nacos_ai_service import NacosAIService
from v2.nacos.common.nacos_exception import CLIENT_DISCONNECT, SERVER_ERROR
from v2.nacos.transport.auth_client import AuthClient

from ..config.settings import NacosSettings
from .declarations import DEFAULT_ISSUER, DEFAULT_TTL, POLICY_FIELDS, PolicyRef, service_policies
from .diagnostics import catalog_log

logger = logging.getLogger(__name__)


class RegistryError(RuntimeError):
    def __init__(self, reason: str, *, retryable: bool = False, transient: bool = False):
        super().__init__(reason)
        self.retryable = retryable or transient
        self.transient = transient


class InvalidBindingConfig(RegistryError):
    """The registry responded, but its deployment declarations cannot be parsed."""


@contextmanager
def _sdk_errors():
    try:
        yield
    except RegistryError:
        raise
    except (ConnectionError, TimeoutError):
        raise RegistryError("Nacos connection interrupted", transient=True) from None
    except Exception as exc:
        code = exc.error_code if isinstance(exc, NacosException) else None
        # Both SDK proxies wrap gRPC failures in a generic server error.
        cause = exc.__context__ if isinstance(exc, NacosException) else exc
        if isinstance(cause, grpc.RpcError):
            code = cause.code()
        if code in (CLIENT_DISCONNECT, grpc.StatusCode.UNAVAILABLE, grpc.StatusCode.DEADLINE_EXCEEDED):
            raise RegistryError("Nacos connection interrupted", transient=True) from None
        if code in (401, 403, grpc.StatusCode.PERMISSION_DENIED, grpc.StatusCode.UNAUTHENTICATED):
            raise RegistryError("Nacos access denied") from None
        if isinstance(exc, NacosException) and exc.message == "get access token failed":
            raise RegistryError("Nacos login failed", retryable=True) from None
        reason = f"Nacos SDK error {code}" if type(code) is int else "Nacos SDK failure"
        raise RegistryError(reason, retryable=code not in (400, -400)) from None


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


def http_url(value):
    try:
        url = httpx.URL(value)
    except (TypeError, ValueError, httpx.InvalidURL):
        raise RegistryError("invalid HTTP address") from None
    if (url.scheme not in ("http", "https") or not url.host or url.userinfo
            or (url.port is not None and not 1 <= url.port <= 65535)
            or url.query or url.fragment or "\\" in value):
        raise RegistryError("invalid HTTP address")
    return url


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


def _new_client(factory, config, resources):
    # SDK 3.2.0 mutates global loggers in the synchronous constructor and
    # writes whole requests, credentials and configuration in its diagnostics.
    def omit_sdk(record):
        return "/v2/nacos/" not in record.pathname.replace("\\", "/")

    for name in ("config", "naming", "ai"):
        log = logging.getLogger(name)
        log.addFilter(omit_sdk)
        resources.callback(log.removeFilter, omit_sdk)
    log = logging.getLogger("config" if factory is NacosConfigService else "naming")
    level, propagate = log.level, log.propagate
    directory = Path(config.log_dir)
    try:
        return factory(config)
    finally:
        for handler in list(log.handlers):
            if isinstance(handler, logging.FileHandler) and Path(handler.baseFilename).parent == directory:
                log.removeHandler(handler)
                handler.close()
        log.setLevel(level)
        log.propagate = propagate


async def _finish_login(task):
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)


class _LoginTransport:
    """Preserve network failures before SDK 3.2.0 flattens them into login errors."""

    def __init__(self, http_agent):
        self.http_agent = http_agent

    async def request(self, *args, **kwargs):
        response, error = await self.http_agent.request(*args, **kwargs)
        if isinstance(error, (ClientConnectionError, ConnectionError, TimeoutError)):
            raise NacosException(CLIENT_DISCONNECT, "Nacos login connection interrupted")
        # HTTP failures (including 401/403) must never enable offline access.
        return response, error


class _PasswordAuth:
    """Keep SDK login and renewal, but never let the connector omit a token."""

    def __init__(self, auth: AuthClient):
        self.auth = auth
        auth.http_agent = _LoginTransport(auth.http_agent)

    async def get_access_token(self, force_refresh=False):
        token = await self.auth.get_access_token(force_refresh)
        if not isinstance(token, str) or not token.strip():
            self.auth.access_token = None
            raise NacosException(SERVER_ERROR, "get access token failed")
        return token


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
                # SDK 3.2.0 factories await start before returning. Keep the
                # instance first so a cancelled startup can still shut it down.
                config = self._client_config(watch)
                # 3.2.0 starts the login in its synchronous constructor and
                # discards its handle. No other coroutine runs in this interval.
                before = asyncio.all_tasks()
                watch.client = _new_client(factory, config, watch.resources)
                login = next((task for task in asyncio.all_tasks() - before
                              if task.get_coro().cr_code is AuthClient.get_access_token.__code__), None)
                proxy = watch.client.grpc_client_proxy
                # Keep the guards installed until the SDK and its login task have stopped.
                if config.username:
                    connector = proxy.nacos_server_connector
                    auth = connector.auth_client
                    watch.resources.callback(setattr, auth, "http_agent", auth.http_agent)
                    watch.resources.callback(setattr, connector, "auth_client", auth)
                    connector.auth_client = _PasswordAuth(auth)
                if login is not None:
                    watch.resources.push_async_callback(_finish_login, login)
                watch.resources.push_async_callback(watch.client.shutdown)
                if key is None:
                    # Wake the SDK queue rather than waiting for its 5s timeout.
                    watch.resources.callback(proxy.execute_config_listen_channel.put_nowait, None)
                    await proxy.start()
                    rpc = await proxy.fetch_rpc_client(0)
                else:
                    # AIService.shutdown omits its 30s redo worker.
                    watch.resources.push_async_callback(proxy.redo_service.close_client)
                    watch.resources.push_async_callback(proxy.redo_service.start_redo_task)
                    await watch.client.start()
                    rpc = proxy.rpc_client
                if login is not None:
                    token = await login
                    if not isinstance(token, str) or not token.strip():
                        raise RegistryError("Nacos login returned no token")
                watch.rpc = rpc
                await rpc.register_connection_listener(watch)
                yield watch
        except BaseException:
            await watch.aclose()
            raise

    def _client_config(self, watch):
        s = self.settings
        url = http_url(s.base_url)
        if url.scheme == "https":
            raise RegistryError("Nacos SDK 3.2.0 cannot use this HTTPS configuration")
        if not re.fullmatch(r"[a-zA-Z0-9._-]+", url.host):
            raise RegistryError("unsupported Nacos address")
        if url.port is not None and not 0 < url.port <= 65535 - 1000:
            raise RegistryError("invalid Nacos or gRPC port")
        if not s.namespace:
            raise RegistryError("missing namespace")
        # The SDK uses this triple as a local cache filename.
        if any(re.search(r"[/\\:\x00]", value) for value in (s.namespace, s.config_group, s.data_id)):
            raise RegistryError("invalid Nacos configuration location")
        if s.auth_mode == "access_token":
            raise RegistryError("Nacos SDK 3.2.0 requires migration from access_token to password")
        if s.auth_mode not in ("password", "none"):
            raise RegistryError("invalid Nacos authentication mode")
        if s.auth_mode == "password" and (not s.username.strip() or not s.password.strip()):
            raise RegistryError("missing Nacos username or password")
        directory = watch.resources.enter_context(TemporaryDirectory(prefix="nacos-"))
        config = ClientConfig(
            server_addresses=f"{url.host}:{url.port or 80}",
            namespace_id=s.namespace, context_path=url.path,
            username=s.username if s.auth_mode == "password" else None,
            password=s.password if s.auth_mode == "password" else None,
            log_dir=directory, log_level=logging.CRITICAL,
        )
        config.cache_dir = directory
        config.disable_use_config_cache = True
        return config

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
