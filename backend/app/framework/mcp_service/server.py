"""Public MCP 2.3.0 lowlevel Server and StreamableHTTPSessionManager integration."""
from __future__ import annotations

from collections.abc import Awaitable, Callable, Sequence
from contextlib import AsyncExitStack
from typing import Any, Literal

from mcp.server.lowlevel.server import Server
from mcp.server.streamable_http_manager import StreamableHTTPASGIApp, StreamableHTTPSessionManager
from mcp.server.transport_security import TransportSecuritySettings
from mcp.types import ListToolsResult

from ..integrations import AppResources, ExecutionPolicy
from ..runtime.contracts import AccessTarget, Login, Permit
from .compiler import CompiledMCPTool
from .config import MCPServiceSettings
from .credentials import ConfirmationConsumer, HS256DelegationVerifier
from .declarations import MCPDelegationVerifier
from .nacos_publisher import MCPNacosPublisher
from .pipeline import MCPToolRuntime
from .security import install_mcp_log_sanitizer
from .store import MCPStore

NacosStatus = Literal["disabled", "ready", "error", "conflict"]


class MCPServiceHandle:
    """Lifecycle and health handle for an active embedded /mcp Streamable HTTP server."""

    def __init__(
        self,
        *,
        settings: MCPServiceSettings,
        compiled_tools: tuple[CompiledMCPTool, ...],
        runtime: MCPToolRuntime,
        server: Server[Any],
        session_manager: StreamableHTTPSessionManager,
        nacos_publisher: MCPNacosPublisher | None = None,
    ) -> None:
        self._settings = settings
        self._compiled_tools = compiled_tools
        self._runtime = runtime
        self._server = server
        self._session_manager = session_manager
        self._nacos_publisher = nacos_publisher
        self._asgi_app = StreamableHTTPASGIApp(session_manager)
        self._stack: AsyncExitStack | None = None
        self._started = False
        self._shutting_down = False
        self._nacos_status: NacosStatus = "disabled"

    @property
    def settings(self) -> MCPServiceSettings:
        return self._settings

    @property
    def bearer_token(self) -> str | None:
        return self._settings.bearer_token

    @property
    def compiled_tools(self) -> tuple[CompiledMCPTool, ...]:
        return self._compiled_tools

    @property
    def runtime(self) -> MCPToolRuntime:
        return self._runtime

    @property
    def asgi_app(self) -> StreamableHTTPASGIApp:
        return self._asgi_app

    @property
    def is_shutting_down(self) -> bool:
        return self._shutting_down

    def set_nacos_status(self, status: NacosStatus) -> None:
        if status not in ("disabled", "ready", "error", "conflict"):
            raise ValueError(f"Invalid nacos_status: {status!r}")
        self._nacos_status = status

    def ready(self) -> bool:
        return self._started and not self._shutting_down

    def health_status(self) -> dict[str, object]:
        return {
            "enabled": True,
            "ready": self.ready(),
            "nacos_status": self._nacos_status,
        }

    async def start(self) -> None:
        if self._started:
            return
        stack = AsyncExitStack()
        try:
            stack.enter_context(install_mcp_log_sanitizer())
            await stack.enter_async_context(self._session_manager.run())
            if self._nacos_publisher is not None:
                status = await self._nacos_publisher.start()
                self.set_nacos_status(status)
        except BaseException:
            if self._nacos_publisher is not None:
                await self._nacos_publisher.close()
            await stack.aclose()
            raise
        self._stack = stack
        self._started = True

    def begin_shutdown(self) -> None:
        self._shutting_down = True
        self._runtime.begin_shutdown()

    async def close_nacos(self, timeout: float | None = None) -> None:
        if self._nacos_publisher is not None:
            await self._nacos_publisher.close(timeout=timeout)

    async def close(self, timeout: float | None = None) -> None:
        self.begin_shutdown()
        self._started = False
        await self.close_nacos(timeout=timeout)
        stack = self._stack
        self._stack = None
        if stack is not None:
            await stack.aclose()


def build_mcp_service(
    *,
    settings: MCPServiceSettings,
    compiled_tools: Sequence[CompiledMCPTool],
    store: MCPStore,
    app_id: str,
    app_name: str,
    app_version: str | None,
    resources: AppResources,
    execution_policy: ExecutionPolicy,
    access_decide: Callable[[Login, AccessTarget], Awaitable[Permit | None]] | None = None,
    access_timeout: float = 5.0,
    delegation_verifier: MCPDelegationVerifier | None = None,
    nacos_publisher: MCPNacosPublisher | None = None,
) -> MCPServiceHandle:
    """Assemble the lowlevel MCP 2.3.0 Server, StreamableHTTPSessionManager, and runtime pipeline."""
    if not settings.enabled:
        raise ValueError("build_mcp_service requires settings.enabled=True")

    verifier: MCPDelegationVerifier
    if delegation_verifier is not None:
        verifier = delegation_verifier
    else:
        if settings.delegation_secret is None:
            raise ValueError("AGENT_MCP_DELEGATION_SECRET is required when no custom verifier is configured")
        verifier = HS256DelegationVerifier(
            secret=settings.delegation_secret,
            audience=settings.service_name,
            allowed_issuers=settings.allowed_issuers,
            max_ttl_seconds=settings.delegation_max_ttl_seconds,
            clock_skew_seconds=settings.access_clock_skew_seconds,
        )

    ordered_tools = tuple(compiled_tools)
    has_confirm_write = any(
        tool.effect == "write" and tool.confirmation_mode == "confirm" for tool in ordered_tools
    )
    confirmation_consumer: ConfirmationConsumer | None = None
    if settings.delegation_secret is not None:
        confirmation_consumer = ConfirmationConsumer(
            secret=settings.delegation_secret,
            audience=settings.service_name,
            allowed_issuers=settings.allowed_issuers,
            max_ttl_seconds=settings.confirmation_max_ttl_seconds,
            clock_skew_seconds=settings.access_clock_skew_seconds,
            store=store,
        )
    elif has_confirm_write:
        raise ValueError("AGENT_MCP_DELEGATION_SECRET is required when confirm-mode write tools are exposed")

    runtime = MCPToolRuntime(
        tools=ordered_tools,
        delegation_verifier=verifier,
        store=store,
        app_id=app_id,
        app_name=app_name,
        app_version=app_version,
        contract_version=settings.contract_version,
        resources=resources,
        execution_policy=execution_policy,
        access_decide=access_decide,
        access_timeout=access_timeout,
        confirmation_consumer=confirmation_consumer,
    )

    async def on_list_tools(_ctx: Any, _params: Any) -> ListToolsResult:
        return ListToolsResult(tools=runtime.list_tools())

    async def on_call_tool(ctx: Any, params: Any) -> Any:
        meta = ctx.meta if ctx.meta is not None else getattr(params, "meta", None)
        return await runtime.call_tool(params.name, params.arguments, meta)

    lowlevel_server: Server[Any] = Server(
        settings.service_name,
        version=settings.contract_version or app_version or "",
        on_list_tools=on_list_tools,
        on_call_tool=on_call_tool,
        get_tool_input_schema=runtime.get_tool_input_schema,
    )

    transport_security = TransportSecuritySettings(
        enable_dns_rebinding_protection=True,
        allowed_hosts=list(settings.allowed_hosts),
        allowed_origins=list(settings.allowed_origins),
    )
    session_manager = StreamableHTTPSessionManager(
        app=lowlevel_server,
        json_response=False,
        stateless=False,
        security_settings=transport_security,
    )
    publisher = nacos_publisher
    if publisher is None and settings.nacos_enabled:
        publisher = MCPNacosPublisher(
            settings=settings,
            compiled_tools=ordered_tools,
        )
    return MCPServiceHandle(
        settings=settings,
        compiled_tools=ordered_tools,
        runtime=runtime,
        server=lowlevel_server,
        session_manager=session_manager,
        nacos_publisher=publisher,
    )


__all__ = [
    "MCPServiceHandle",
    "NacosStatus",
    "build_mcp_service",
]
