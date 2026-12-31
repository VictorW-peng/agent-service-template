"""Startup-time compiler and contract exporter for BusinessApp.exposed_mcp_tools."""
from __future__ import annotations

from collections.abc import Awaitable, Callable, Collection
from dataclasses import dataclass
from inspect import iscoroutinefunction, isfunction, signature
from typing import Annotated, Any, Literal

from mcp.types import Tool, ToolAnnotations
from pydantic import BaseModel, Field

from ..integrations import AppResources, QueryLimits, ResultSource, build_result_meta
from ..tools.mcp_transport import contract as normalize_schema
from .config import DEFAULT_MAX_OUTPUT_BYTES
from .declarations import (
    ExposedMCPTool,
    MCPAccessContext,
    MCPAccessDecision,
    MCPReceiptProvider,
    OperationReceipt,
    OperationReceiptResult,
    OutputPolicy,
    current_mcp_access_context,
)
from .validation import InspectedToolContract, build_tool_annotations, inspect_tool_contract

RESERVED_RECEIPT_TOOL_NAME = "get_operation_receipt"
OPERATION_ID_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$"


@dataclass(frozen=True)
class CompiledMCPTool:
    """Immutable compiled metadata and runtime hooks for one exposed /mcp tool."""

    name: str
    description: str
    function: Callable[..., Any]
    contract: InspectedToolContract
    effect: Literal["read", "write"]
    confirmation_mode: Literal["direct", "confirm"]
    low_risk: bool
    annotations: ToolAnnotations
    required_scopes: tuple[str, ...]
    authorize: Callable[[MCPAccessContext], MCPAccessDecision | Awaitable[MCPAccessDecision]] | None
    output_policy: OutputPolicy | None
    max_output_bytes: int
    summary_builder: Callable[[BaseModel], str] | None
    query_limits: QueryLimits | None
    is_internal_receipt_tool: bool = False

    def to_mcp_tool(self) -> Tool:
        """Build the public MCP SDK Tool object returned by tools/list."""
        return Tool(
            name=self.name,
            description=self.description,
            inputSchema=dict(self.contract.input_schema),
            outputSchema=dict(self.contract.output_schema),
            annotations=self.annotations,
        )

    def to_contract_dict(self) -> dict[str, Any]:
        """Export a normalized JSON-serializable contract for Nacos and snapshot diffing."""
        return {
            "name": self.name,
            "description": self.description,
            "inputSchema": normalize_schema(dict(self.contract.input_schema)),
            "outputSchema": normalize_schema(dict(self.contract.output_schema)),
            "annotations": self.annotations.model_dump(by_alias=True, exclude_none=True),
        }


def _unwrap_exposed_function(raw_item: Any) -> Any:
    return raw_item.function if isinstance(raw_item, ExposedMCPTool) else raw_item


def _exposed_tool_operations(exposed_mcp_tools: tuple[Any, ...]) -> tuple[Any, ...]:
    operations: list[Any] = []
    for item in exposed_mcp_tools:
        fn = _unwrap_exposed_function(item)
        policy = getattr(fn, "__tool_policy__", None)
        operations.append(getattr(policy, "operation", None))
    return tuple(operations)


def requires_mcp_confirmation_secret(exposed_mcp_tools: tuple[Any, ...]) -> bool:
    """Return True when any exposed MCP tool declares a confirm-mode write operation."""
    return any(
        getattr(op, "kind", None) == "write" and getattr(op, "confirmation", None) == "confirm"
        for op in _exposed_tool_operations(exposed_mcp_tools)
    )


def validate_receipt_provider(
    receipt_provider: Any,
    *,
    field_prefix: str = "BusinessApp.mcp_receipt_provider",
) -> tuple[ResultSource, Callable[..., Any], Callable[..., Any]]:
    """Validate an MCPReceiptProvider's source, authorize, and async lookup contract."""
    source = getattr(receipt_provider, "source", None)
    if not isinstance(source, ResultSource):
        raise ValueError(f"{field_prefix}.source must be a ResultSource")
    authorize = getattr(receipt_provider, "authorize", None)
    if not callable(authorize):
        raise ValueError(f"{field_prefix}.authorize must be callable")
    try:
        signature(authorize).bind(None)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{field_prefix}.authorize must accept context") from exc
    lookup = getattr(receipt_provider, "lookup", None)
    if not iscoroutinefunction(lookup):
        raise ValueError(f"{field_prefix}.lookup must be async")
    try:
        signature(lookup).bind("op", principal=None)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{field_prefix}.lookup must accept operation_id and keyword principal") from exc
    return source, authorize, lookup


def validate_mcp_business_config(
    business: Any,
    *,
    field_prefix: str = "app.business.application",
) -> None:
    """Validate structural BusinessApp MCP exposure fields before compilation."""
    exposed = getattr(business, "exposed_mcp_tools", ())
    if not isinstance(exposed, tuple) or not all(
        isfunction(item) or isinstance(item, ExposedMCPTool) for item in exposed
    ):
        raise ValueError(f"{field_prefix}.exposed_mcp_tools must be a tuple of functions or ExposedMCPTool")
    if (verifier := getattr(business, "mcp_delegation_verifier", None)) is not None:
        verify = getattr(verifier, "verify", None)
        if not callable(verify):
            raise ValueError(f"{field_prefix}.mcp_delegation_verifier.verify must be callable")
        try:
            signature(verify).bind(None)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"{field_prefix}.mcp_delegation_verifier.verify must accept token") from exc
    receipt_provider = getattr(business, "mcp_receipt_provider", None)
    if receipt_provider is not None:
        validate_receipt_provider(receipt_provider, field_prefix=f"{field_prefix}.mcp_receipt_provider")
    if any(getattr(op, "kind", None) == "write" for op in _exposed_tool_operations(exposed)) and receipt_provider is None:
        raise ValueError(
            f"{field_prefix}.mcp_receipt_provider is required when exposed_mcp_tools contains WriteOperation"
        )


def _resolve_resource_names(registered_resources: AppResources | Collection[str] | None) -> frozenset[str] | None:
    if registered_resources is None:
        return None
    if isinstance(registered_resources, AppResources):
        return frozenset(registered_resources.names())
    return frozenset(registered_resources)


def compile_exposed_tools(
    business: Any,
    *,
    max_output_bytes: int = DEFAULT_MAX_OUTPUT_BYTES,
    registered_resources: AppResources | Collection[str] | None = None,
) -> tuple[CompiledMCPTool, ...]:
    """Validate and compile BusinessApp.exposed_mcp_tools at startup."""
    if type(max_output_bytes) is not int or max_output_bytes <= 0:
        raise ValueError("max_output_bytes must be a positive integer")

    exposed = getattr(business, "exposed_mcp_tools", ())
    if not isinstance(exposed, tuple):
        raise ValueError("exposed_mcp_tools must be a tuple")

    access = getattr(business, "access", None)
    resource_names = _resolve_resource_names(registered_resources)
    compiled: list[CompiledMCPTool] = []
    seen_names: set[str] = set()

    for index, raw_item in enumerate(exposed):
        if isinstance(raw_item, ExposedMCPTool):
            entry = raw_item
        elif callable(raw_item):
            entry = ExposedMCPTool(raw_item)
        else:
            raise ValueError(f"exposed_mcp_tools[{index}] must be a callable or ExposedMCPTool")

        fn = entry.function
        tool_policy = getattr(fn, "__tool_policy__", None)
        operation = getattr(tool_policy, "operation", None)
        effect = getattr(operation, "kind", None)
        if effect not in ("read", "write"):
            raise ValueError(
                f"exposed_mcp_tools[{index}] ({getattr(fn, '__name__', fn)!r}) must declare "
                "@tool_policy(ReadOnly()/WriteOperation(...)) or @direct_tool(operation=...)"
            )

        inspected = inspect_tool_contract(fn)
        if inspected.name == RESERVED_RECEIPT_TOOL_NAME:
            raise ValueError(
                f"Exposed MCP tool name '{RESERVED_RECEIPT_TOOL_NAME}' is reserved for framework receipts"
            )
        if inspected.name in seen_names:
            raise ValueError(f"Duplicate exposed MCP tool name: '{inspected.name}'")
        seen_names.add(inspected.name)

        if inspected.injected_resource is not None and resource_names is not None:
            if inspected.injected_resource not in resource_names:
                raise ValueError(
                    f"Exposed MCP tool '{inspected.name}' references unregistered resource "
                    f"'{inspected.injected_resource}'"
                )

        if entry.max_output_bytes is not None and entry.max_output_bytes > max_output_bytes:
            raise ValueError(
                f"Exposed MCP tool '{inspected.name}' max_output_bytes ({entry.max_output_bytes}) "
                f"exceeds global AGENT_MCP_MAX_OUTPUT_BYTES ({max_output_bytes})"
            )
        effective_max_bytes = (
            min(max_output_bytes, entry.max_output_bytes)
            if entry.max_output_bytes is not None
            else max_output_bytes
        )

        if entry.query_limits is not None and not inspected.is_list_result:
            raise ValueError(
                f"Exposed MCP tool '{inspected.name}' query_limits is only allowed on ListResult return models"
            )

        # Delegation establishes a principal, never the application's revocable login.
        if entry.authorize is None and (access is None or getattr(access, "requires_session_ref", False)):
            raise ValueError(
                f"Exposed MCP tool '{inspected.name}' requires tool-level authorize "
                "when BusinessApp.access is absent or requires a session_ref"
            )

        confirmation_mode = getattr(operation, "confirmation", "direct")
        if confirmation_mode not in ("direct", "confirm"):
            raise ValueError(f"Exposed MCP tool '{inspected.name}' has invalid confirmation mode")
        low_risk = bool(getattr(operation, "low_risk", False))

        compiled.append(
            CompiledMCPTool(
                name=inspected.name,
                description=inspected.description,
                function=fn,
                contract=inspected,
                effect=effect,
                confirmation_mode=confirmation_mode,
                low_risk=low_risk,
                annotations=build_tool_annotations(operation),
                required_scopes=entry.required_scopes,
                authorize=entry.authorize,
                output_policy=entry.output_policy,
                max_output_bytes=effective_max_bytes,
                summary_builder=entry.summary_builder,
                query_limits=entry.query_limits,
            )
        )

    if any(item.effect == "write" for item in compiled):
        receipt_provider = getattr(business, "mcp_receipt_provider", None)
        if receipt_provider is None:
            raise ValueError(
                "BusinessApp.mcp_receipt_provider is required when exposed_mcp_tools includes any WriteOperation tool"
            )
        compiled.append(
            _build_receipt_tool(
                receipt_provider,
                max_output_bytes=max_output_bytes,
            )
        )

    return tuple(compiled)


def _build_receipt_tool(
    receipt_provider: MCPReceiptProvider,
    *,
    max_output_bytes: int,
) -> CompiledMCPTool:
    source, authorize, lookup = validate_receipt_provider(receipt_provider)

    async def get_operation_receipt(
        operation_id: Annotated[str, Field(pattern=OPERATION_ID_PATTERN, min_length=1, max_length=128)],
    ) -> OperationReceiptResult:
        """Query the source-of-truth execution receipt for a delegated write operation."""
        ctx = current_mcp_access_context()
        if ctx is None:
            raise RuntimeError("Missing active MCP access context")
        receipt = await lookup(operation_id, principal=ctx.principal)
        if receipt is not None:
            if not isinstance(receipt, OperationReceipt):
                raise RuntimeError("mcp_receipt_provider.lookup must return OperationReceipt or None")
            if receipt.operation_id != operation_id:
                raise RuntimeError("mcp_receipt_provider.lookup returned mismatched operation_id")
            return OperationReceiptResult(
                found=True,
                receipt=receipt,
                result_meta=build_result_meta(
                    sources=[source],
                    data_time=receipt.recorded_at,
                ),
            )
        return OperationReceiptResult(
            found=False,
            receipt=None,
            result_meta=build_result_meta(
                sources=[source],
                data_time=None,
            ),
        )

    inspected = inspect_tool_contract(get_operation_receipt)
    return CompiledMCPTool(
        name=RESERVED_RECEIPT_TOOL_NAME,
        description=inspected.description,
        function=get_operation_receipt,
        contract=inspected,
        effect="read",
        confirmation_mode="direct",
        low_risk=False,
        annotations=ToolAnnotations(
            readOnlyHint=True,
            destructiveHint=False,
            idempotentHint=True,
            openWorldHint=False,
        ),
        required_scopes=(),
        authorize=authorize,
        output_policy=None,
        max_output_bytes=max_output_bytes,
        summary_builder=None,
        query_limits=None,
        is_internal_receipt_tool=True,
    )


def export_tool_contracts(compiled_tools: Collection[CompiledMCPTool]) -> list[dict[str, Any]]:
    """Export normalized tools/list contract entries for Nacos registration and snapshot diffing."""
    return [tool.to_contract_dict() for tool in compiled_tools]


__all__ = [
    "CompiledMCPTool",
    "OPERATION_ID_PATTERN",
    "RESERVED_RECEIPT_TOOL_NAME",
    "compile_exposed_tools",
    "export_tool_contracts",
    "requires_mcp_confirmation_secret",
    "validate_mcp_business_config",
    "validate_receipt_provider",
]
