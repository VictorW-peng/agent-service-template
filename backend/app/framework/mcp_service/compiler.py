"""Startup-time compiler and contract exporter for BusinessApp.exposed_mcp_tools."""
from __future__ import annotations

from collections.abc import Awaitable, Callable, Collection
from dataclasses import dataclass
from typing import Any, Literal

from mcp.types import Tool, ToolAnnotations
from pydantic import BaseModel

from ..integrations import AppResources, QueryLimits
from ..tools.mcp_transport import contract as normalize_schema
from .config import DEFAULT_MAX_OUTPUT_BYTES
from .declarations import ExposedMCPTool, MCPAccessContext, MCPAccessDecision, OutputPolicy
from .validation import InspectedToolContract, build_tool_annotations, inspect_tool_contract

RESERVED_RECEIPT_TOOL_NAME = "get_operation_receipt"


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

    has_app_access = getattr(business, "access", None) is not None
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

        if entry.authorize is None and not has_app_access:
            raise ValueError(
                f"Exposed MCP tool '{inspected.name}' requires tool-level authorize "
                "when BusinessApp.access is not configured"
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

    # Hook point for Ticket 03: enforce mcp_receipt_provider & append get_operation_receipt when write tools exist.
    return tuple(compiled)


def export_tool_contracts(compiled_tools: Collection[CompiledMCPTool]) -> list[dict[str, Any]]:
    """Export normalized tools/list contract entries for Nacos registration and snapshot diffing."""
    return [tool.to_contract_dict() for tool in compiled_tools]


__all__ = [
    "CompiledMCPTool",
    "RESERVED_RECEIPT_TOOL_NAME",
    "compile_exposed_tools",
    "export_tool_contracts",
]
