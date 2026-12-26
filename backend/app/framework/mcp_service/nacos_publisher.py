"""Unified Nacos publisher for the embedded /mcp service-to-service endpoint."""
from __future__ import annotations

import asyncio
import logging
from collections.abc import Mapping, Sequence
from contextlib import AsyncExitStack
from typing import Any, Literal

from ..config.settings import NacosSettings
from ..tools.mcp_transport import contracts_match
from ..tools.nacos_sdk import (
    deregister_mcp_server_endpoint,
    open_nacos_ai_service,
    query_mcp_server,
    register_mcp_server_endpoint,
    release_mcp_server,
)
from .compiler import CompiledMCPTool
from .config import MCPServiceSettings

logger = logging.getLogger(__name__)

MCP_EXPORT_PATH = "/mcp"
MCP_STREAMABLE_PROTOCOL = "mcp-streamable"
NacosPublisherStatus = Literal["disabled", "ready", "error", "conflict"]


class MCPNacosRegistrationError(RuntimeError):
    """Raised when AGENT_MCP_NACOS_REQUIRED=true and registration fails or conflicts."""


def _paths_match(remote: Mapping[str, Any], *, endpoint_scheme: str | None = None) -> bool:
    remote_cfg = remote.get("remoteServerConfig")
    if isinstance(remote_cfg, Mapping):
        export_path = remote_cfg.get("exportPath")
        if export_path is not None and export_path != MCP_EXPORT_PATH:
            return False
        front_list = remote_cfg.get("frontEndpointConfigList")
        if isinstance(front_list, list):
            for entry in front_list:
                if not isinstance(entry, Mapping):
                    return False
                entry_path = entry.get("path")
                if entry_path is not None and entry_path != MCP_EXPORT_PATH:
                    return False
                entry_type = entry.get("type")
                if entry_type is not None and entry_type != MCP_STREAMABLE_PROTOCOL:
                    return False
                entry_protocol = entry.get("protocol")
                if endpoint_scheme is not None and entry_protocol is not None and entry_protocol != endpoint_scheme:
                    return False
    for key in ("frontendEndpoints", "backendEndpoints"):
        endpoints = remote.get(key)
        if isinstance(endpoints, list):
            for entry in endpoints:
                if not isinstance(entry, Mapping):
                    return False
                entry_path = entry.get("path")
                if entry_path is not None and entry_path != MCP_EXPORT_PATH:
                    return False
                entry_protocol = entry.get("protocol")
                if endpoint_scheme is not None and entry_protocol is not None and entry_protocol != endpoint_scheme:
                    return False
    return True


def _extract_remote_schemas(tool_spec: Any) -> dict[str, dict[str, Any]] | None:
    if not isinstance(tool_spec, Mapping):
        return None
    raw_tools = tool_spec.get("tools")
    if not isinstance(raw_tools, list):
        return None
    raw_meta = tool_spec.get("toolsMeta", {})
    if not isinstance(raw_meta, Mapping):
        return None
    schemas: dict[str, dict[str, Any]] = {}
    for item in raw_tools:
        if not isinstance(item, Mapping):
            return None
        name = item.get("name")
        schema = item.get("inputSchema")
        if not isinstance(name, str) or not name or name in schemas or not isinstance(schema, Mapping):
            return None
        meta = raw_meta.get(name, {})
        if not isinstance(meta, Mapping) or meta.get("enabled", True) is not True:
            return None
        schemas[name] = dict(schema)
    return schemas


def _remote_contract_matches(
    remote: Mapping[str, Any],
    compiled_tools: Sequence[CompiledMCPTool],
    *,
    service_name: str,
    contract_version: str,
    endpoint_scheme: str | None = None,
) -> bool:
    if remote.get("name") != service_name:
        return False
    detail = remote.get("versionDetail")
    detail_version = detail.get("version") if isinstance(detail, Mapping) else None
    top_version = remote.get("version")
    if detail_version is None and top_version is None:
        return False
    if detail_version is not None and detail_version != contract_version:
        return False
    if top_version is not None and top_version != contract_version:
        return False
    if remote.get("enabled", True) is not True:
        return False
    if remote.get("status", "active") not in ("active", "deprecated"):
        return False
    if remote.get("protocol") != MCP_STREAMABLE_PROTOCOL:
        return False
    front_protocol = remote.get("frontProtocol")
    if front_protocol is not None and front_protocol != MCP_STREAMABLE_PROTOCOL:
        return False
    if not _paths_match(remote, endpoint_scheme=endpoint_scheme):
        return False
    remote_schemas = _extract_remote_schemas(remote.get("toolSpec"))
    if remote_schemas is None:
        return False
    local_names = {tool.name for tool in compiled_tools}
    if set(remote_schemas.keys()) != local_names:
        return False
    for tool in compiled_tools:
        if not contracts_match(remote_schemas[tool.name], dict(tool.contract.input_schema)):
            return False
    return True


class MCPNacosPublisher:
    """Publish embedded /mcp server contracts and endpoints to Nacos with conflict protection."""

    def __init__(
        self,
        *,
        settings: MCPServiceSettings,
        compiled_tools: Sequence[CompiledMCPTool],
        nacos_settings: NacosSettings | None = None,
        ai_service_factory: Any = None,
        deregister_timeout: float = 5.0,
    ) -> None:
        self._settings = settings
        self._compiled_tools = tuple(compiled_tools)
        self._nacos_settings = nacos_settings
        self._ai_service_factory = ai_service_factory
        self._deregister_timeout = deregister_timeout
        self._status: NacosPublisherStatus = "disabled"
        self._stack: AsyncExitStack | None = None
        self._client: Any = None
        self._registered = False
        self._closed = False

    @property
    def status(self) -> NacosPublisherStatus:
        return self._status

    async def _close_stack(self) -> None:
        stack = self._stack
        self._stack = None
        self._client = None
        if stack is not None:
            try:
                await stack.aclose()
            except Exception:
                logger.warning("stage=mcp_nacos result=client_close_failed")

    async def start(self) -> NacosPublisherStatus:
        if not (self._settings.enabled and self._settings.nacos_enabled):
            self._status = "disabled"
            return self._status

        self._closed = False
        service_name = self._settings.service_name
        contract_version = self._settings.contract_version
        public_host = self._settings.nacos_public_host
        endpoint_port = self._settings.nacos_endpoint_port
        endpoint_scheme = self._settings.nacos_endpoint_scheme
        if not contract_version or not public_host:
            self._status = "error"
            if self._settings.nacos_required:
                raise MCPNacosRegistrationError("Nacos MCP registration settings incomplete")
            return self._status

        stack = AsyncExitStack()
        self._stack = stack
        try:
            nacos_settings = self._nacos_settings or NacosSettings()
            open_kwargs: dict[str, Any] = {}
            if self._ai_service_factory is not None:
                open_kwargs["factory"] = self._ai_service_factory
            client = await stack.enter_async_context(open_nacos_ai_service(nacos_settings, **open_kwargs))
            self._client = client

            remote = await query_mcp_server(client, name=service_name, version=contract_version)
            if remote is None:
                tool_entries = [
                    (tool.name, tool.description, dict(tool.contract.input_schema))
                    for tool in self._compiled_tools
                ]
                await release_mcp_server(
                    client,
                    name=service_name,
                    version=contract_version,
                    scheme=endpoint_scheme,
                    host=public_host,
                    port=endpoint_port,
                    export_path=MCP_EXPORT_PATH,
                    tools=tool_entries,
                )
                await register_mcp_server_endpoint(
                    client,
                    name=service_name,
                    version=contract_version,
                    host=public_host,
                    port=endpoint_port,
                )
                self._registered = True
                self._status = "ready"
                return self._status

            if _remote_contract_matches(
                remote,
                self._compiled_tools,
                service_name=service_name,
                contract_version=contract_version,
                endpoint_scheme=endpoint_scheme,
            ):
                await register_mcp_server_endpoint(
                    client,
                    name=service_name,
                    version=contract_version,
                    host=public_host,
                    port=endpoint_port,
                )
                self._registered = True
                self._status = "ready"
                return self._status

            # Remote contract mismatch: NEVER overwrite remote definition or register endpoint.
            await self._close_stack()
            self._status = "conflict"
            logger.warning(
                "stage=mcp_nacos result=conflict service=%s version=%s",
                service_name,
                contract_version,
            )
            if self._settings.nacos_required:
                raise MCPNacosRegistrationError(
                    f"Nacos MCP contract conflict for {service_name}@{contract_version}"
                )
            return self._status
        except MCPNacosRegistrationError:
            raise
        except asyncio.CancelledError:
            await self._close_stack()
            raise
        except Exception:
            await self._close_stack()
            self._status = "error"
            logger.warning(
                "stage=mcp_nacos result=error service=%s version=%s",
                service_name,
                contract_version,
            )
            if self._settings.nacos_required:
                raise MCPNacosRegistrationError(
                    f"Nacos MCP registration failed for {service_name}@{contract_version}"
                ) from None
            return self._status

    async def close(self, timeout: float | None = None) -> None:
        if self._closed:
            return
        self._closed = True
        client = self._client
        if client is not None and self._registered and self._settings.nacos_public_host:
            self._registered = False
            effective_timeout = self._deregister_timeout
            if timeout is not None:
                effective_timeout = min(effective_timeout, timeout)
            if effective_timeout > 0:
                try:
                    await asyncio.wait_for(
                        deregister_mcp_server_endpoint(
                            client,
                            name=self._settings.service_name,
                            host=self._settings.nacos_public_host,
                            port=self._settings.nacos_endpoint_port,
                        ),
                        timeout=effective_timeout,
                    )
                except Exception:
                    logger.warning("stage=mcp_nacos result=deregister_failed")
            else:
                logger.warning("stage=mcp_nacos result=deregister_skipped")
        await self._close_stack()


__all__ = [
    "MCPNacosPublisher",
    "MCPNacosRegistrationError",
    "MCP_EXPORT_PATH",
    "MCP_STREAMABLE_PROTOCOL",
    "NacosPublisherStatus",
]
