"""Shared Nacos SDK 3.2.0 connection hardening, lifecycle, and AI MCP server helpers."""
from __future__ import annotations

import asyncio
import logging
import re
from collections.abc import Mapping, Sequence
from contextlib import AsyncExitStack, asynccontextmanager, contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, Literal

from aiohttp import ClientConnectionError
import grpc
import httpx
from v2.nacos import ClientConfig, NacosException
from v2.nacos.ai.model.ai_constant import AIConstants
from v2.nacos.ai.model.ai_param import (
    DeregisterMcpServerEndpointParam,
    GetMcpServerParam,
    RegisterMcpServerEndpointParam,
    ReleaseMcpServerParam,
)
from v2.nacos.ai.model.mcp.mcp import (
    FrontEndpointConfig,
    McpEndpointSpec,
    McpServerBasicInfo,
    McpServerRemoteServiceConfig,
    McpTool,
    McpToolMeta,
    McpToolSpecification,
)
from v2.nacos.ai.model.mcp.registry import ServerVersionDetail
from v2.nacos.ai.nacos_ai_service import NacosAIService
from v2.nacos.common.nacos_exception import (
    CLIENT_DISCONNECT,
    NOT_FOUND,
    RESOURCE_NOT_FOUND,
    SERVER_ERROR,
)
from v2.nacos.transport.auth_client import AuthClient

from ..config.settings import NacosSettings

_NOT_FOUND_MARKERS = ("not found", "not exist", "does not exist")


class RegistryError(RuntimeError):
    """Sanitized Nacos SDK or registry failure."""

    def __init__(self, reason: str, *, retryable: bool = False, transient: bool = False):
        super().__init__(reason)
        self.retryable = retryable or transient
        self.transient = transient


def http_url(value: str) -> httpx.URL:
    """Validate and parse a credential-free HTTP(S) URL."""
    try:
        url = httpx.URL(value)
    except (TypeError, ValueError, httpx.InvalidURL):
        raise RegistryError("invalid HTTP address") from None
    if (
        url.scheme not in ("http", "https")
        or not url.host
        or url.userinfo
        or (url.port is not None and not 1 <= url.port <= 65535)
        or url.query
        or url.fragment
        or "\\" in value
    ):
        raise RegistryError("invalid HTTP address")
    return url


@contextmanager
def sdk_errors():
    """Normalize raw Nacos SDK / gRPC / network errors into sanitized RegistryError."""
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


def _is_not_found_exception(exc: NacosException) -> bool:
    code = getattr(exc, "error_code", None)
    if code in (NOT_FOUND, RESOURCE_NOT_FOUND):
        return True
    message = str(getattr(exc, "message", "") or "").lower()
    if any(marker in message for marker in _NOT_FOUND_MARKERS):
        return code not in (401, 403, CLIENT_DISCONNECT)
    return False


def build_client_config(
    settings: NacosSettings,
    resources: AsyncExitStack,
    *,
    check_config_location: bool = False,
) -> ClientConfig:
    """Validate Nacos SDK 3.2.0 connection settings and create an isolated ClientConfig."""
    url = http_url(settings.base_url)
    if url.scheme == "https":
        raise RegistryError("Nacos SDK 3.2.0 cannot use this HTTPS configuration")
    if not re.fullmatch(r"[a-zA-Z0-9._-]+", url.host):
        raise RegistryError("unsupported Nacos address")
    if url.port is not None and not 0 < url.port <= 65535 - 1000:
        raise RegistryError("invalid Nacos or gRPC port")
    if not settings.namespace:
        raise RegistryError("missing namespace")
    location_fields = (
        (settings.namespace, settings.config_group, settings.data_id)
        if check_config_location
        else (settings.namespace,)
    )
    # The SDK uses these identifiers in local cache filenames.
    if any(re.search(r"[/\\:\x00]", value) for value in location_fields):
        raise RegistryError("invalid Nacos configuration location")
    if settings.auth_mode == "access_token":
        raise RegistryError("Nacos SDK 3.2.0 requires migration from access_token to password")
    if settings.auth_mode not in ("password", "none"):
        raise RegistryError("invalid Nacos authentication mode")
    if settings.auth_mode == "password" and (not settings.username.strip() or not settings.password.strip()):
        raise RegistryError("missing Nacos username or password")
    directory = resources.enter_context(TemporaryDirectory(prefix="nacos-"))
    config = ClientConfig(
        server_addresses=f"{url.host}:{url.port or 80}",
        namespace_id=settings.namespace,
        context_path=url.path,
        username=settings.username if settings.auth_mode == "password" else None,
        password=settings.password if settings.auth_mode == "password" else None,
        log_dir=directory,
        log_level=logging.CRITICAL,
    )
    config.cache_dir = directory
    config.disable_use_config_cache = True
    return config


def new_sdk_client(
    factory,
    config: ClientConfig,
    resources: AsyncExitStack,
    *,
    mode: Literal["config", "ai"],
):
    """Construct a Nacos SDK 3.2.0 client while neutralizing global logger pollution."""
    # SDK 3.2.0 mutates global loggers in the synchronous constructor and
    # writes whole requests, credentials and configuration in its diagnostics.
    def omit_sdk(record):
        return "/v2/nacos/" not in record.pathname.replace("\\", "/")

    for name in ("config", "naming", "ai"):
        log = logging.getLogger(name)
        log.addFilter(omit_sdk)
        resources.callback(log.removeFilter, omit_sdk)
    log = logging.getLogger("config" if mode == "config" else "naming")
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


async def finish_login(task: asyncio.Task) -> None:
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


async def open_sdk_client(
    factory,
    settings: NacosSettings,
    resources: AsyncExitStack,
    *,
    mode: Literal["config", "ai"],
    check_config_location: bool = False,
):
    """Instantiate, harden, and start a Nacos SDK 3.2.0 config or AI client."""
    # SDK 3.2.0 factories await start before returning. Keep the
    # instance first so a cancelled startup can still shut it down.
    config = build_client_config(settings, resources, check_config_location=check_config_location)
    # 3.2.0 starts the login in its synchronous constructor and
    # discards its handle. No other coroutine runs in this interval.
    before = asyncio.all_tasks()
    client = new_sdk_client(factory, config, resources, mode=mode)
    login = next(
        (
            task
            for task in asyncio.all_tasks() - before
            if task.get_coro().cr_code is AuthClient.get_access_token.__code__
        ),
        None,
    )
    proxy = client.grpc_client_proxy
    # Keep the guards installed until the SDK and its login task have stopped.
    if config.username:
        connector = proxy.nacos_server_connector
        auth = connector.auth_client
        resources.callback(setattr, auth, "http_agent", auth.http_agent)
        resources.callback(setattr, connector, "auth_client", auth)
        connector.auth_client = _PasswordAuth(auth)
    if login is not None:
        resources.push_async_callback(finish_login, login)
    resources.push_async_callback(client.shutdown)
    if mode == "config":
        # Wake the SDK queue rather than waiting for its 5s timeout.
        resources.callback(proxy.execute_config_listen_channel.put_nowait, None)
        await proxy.start()
        rpc = await proxy.fetch_rpc_client(0)
    else:
        # AIService.shutdown omits its 30s redo worker.
        resources.push_async_callback(proxy.redo_service.close_client)
        resources.push_async_callback(proxy.redo_service.start_redo_task)
        await client.start()
        rpc = proxy.rpc_client
    if login is not None:
        token = await login
        if not isinstance(token, str) or not token.strip():
            raise RegistryError("Nacos login returned no token")
    return client, rpc


@asynccontextmanager
async def open_nacos_ai_service(
    settings: NacosSettings | None = None,
    *,
    factory=None,
):
    """Open a hardened NacosAIService with full cleanup (login task, redo service, logs, cache)."""
    resolved_factory = NacosAIService if factory is None else factory
    resources = AsyncExitStack()
    try:
        with sdk_errors():
            client, _rpc = await open_sdk_client(
                resolved_factory,
                settings or NacosSettings(),
                resources,
                mode="ai",
                check_config_location=False,
            )
        yield client
    finally:
        await resources.aclose()


async def query_mcp_server(client: Any, *, name: str, version: str) -> dict[str, Any] | None:
    """Query one exact MCP server version; return None when not registered."""
    param = GetMcpServerParam(mcp_name=name, version=version)
    try:
        response = await client.get_mcp_server(param)
    except NacosException as exc:
        if _is_not_found_exception(exc):
            return None
        with sdk_errors():
            raise exc
    except Exception:
        with sdk_errors():
            raise
    if response is None:
        return None
    if hasattr(response, "model_dump"):
        return response.model_dump(exclude_none=True)
    if isinstance(response, Mapping):
        return dict(response)
    raise RegistryError("invalid MCP server detail response")


async def release_mcp_server(
    client: Any,
    *,
    name: str,
    version: str,
    scheme: str,
    host: str,
    port: int,
    export_path: str,
    tools: Sequence[tuple[str, str, Mapping[str, Any]]],
    description: str | None = None,
) -> str:
    """Publish MCP server definition and tool specification using standard mcp-streamable metadata."""
    server_spec = McpServerBasicInfo(
        name=name,
        protocol="mcp-streamable",
        frontProtocol="mcp-streamable",
        description=description or name,
        versionDetail=ServerVersionDetail(version=version),
        remoteServerConfig=McpServerRemoteServiceConfig(
            exportPath=export_path,
            frontEndpointConfigList=[
                FrontEndpointConfig(
                    type="mcp-streamable",
                    protocol=scheme,
                    endpointType=AIConstants.MCP_ENDPOINT_TYPE_DIRECT,
                    endpointData=f"{host}:{port}",
                    path=export_path,
                )
            ],
        ),
    )
    tool_spec = McpToolSpecification(
        tools=[
            McpTool(name=tool_name, description=tool_description, inputSchema=dict(input_schema))
            for tool_name, tool_description, input_schema in tools
        ],
        toolsMeta={tool_name: McpToolMeta(enabled=True) for tool_name, _, _ in tools},
    )
    endpoint_spec = McpEndpointSpec(
        type=AIConstants.MCP_ENDPOINT_TYPE_DIRECT,
        data={"address": host, "port": str(port)},
    )
    param = ReleaseMcpServerParam(
        server_spec=server_spec,
        tool_spec=tool_spec,
        mcp_endpoint_spec=endpoint_spec,
    )
    with sdk_errors():
        return await client.release_mcp_server(param)


async def register_mcp_server_endpoint(
    client: Any,
    *,
    name: str,
    version: str,
    host: str,
    port: int,
) -> None:
    """Register one reachable endpoint for an MCP server version."""
    param = RegisterMcpServerEndpointParam(
        mcp_name=name,
        address=host,
        port=port,
        version=version,
    )
    with sdk_errors():
        await client.register_mcp_server_endpoint(param)


async def deregister_mcp_server_endpoint(
    client: Any,
    *,
    name: str,
    host: str,
    port: int,
) -> None:
    """Best-effort deregistration compatible with Nacos SDK 3.2.0 proxy and service stubs."""
    with sdk_errors():
        service_method = getattr(client, "deregister_mcp_server_endpoint", None)
        if callable(service_method):
            param = DeregisterMcpServerEndpointParam(mcp_name=name, address=host, port=port)
            await service_method(param)
            return
        proxy = getattr(client, "grpc_client_proxy", None)
        proxy_method = getattr(proxy, "deregister_mcp_server_endpoint", None)
        if callable(proxy_method):
            await proxy_method(name, host, port)


__all__ = [
    "RegistryError",
    "_LoginTransport",
    "_PasswordAuth",
    "build_client_config",
    "deregister_mcp_server_endpoint",
    "finish_login",
    "http_url",
    "new_sdk_client",
    "open_nacos_ai_service",
    "open_sdk_client",
    "query_mcp_server",
    "register_mcp_server_endpoint",
    "release_mcp_server",
    "sdk_errors",
]
