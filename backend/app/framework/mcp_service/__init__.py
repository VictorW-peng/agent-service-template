"""Embedded MCP service-to-service server package."""
from .config import MCPServiceSettings, is_loopback_host, load_mcp_service_settings
from .declarations import (
    ExposedMCPTool,
    MCPAccessContext,
    MCPAccessDecision,
    MCPDelegationVerifier,
    MCPPrincipal,
    MCPReceiptProvider,
    OperationConflictError,
    OperationReceipt,
    OperationReceiptResult,
    OutputContext,
    OutputPolicy,
    SubjectKind,
    current_mcp_access_context,
    mcp_access_context,
)
from .store import InboundAuditRecord, MCPStore, MemoryMCPStore

__all__ = [
    "ExposedMCPTool",
    "InboundAuditRecord",
    "MCPAccessContext",
    "MCPAccessDecision",
    "MCPDelegationVerifier",
    "MCPPrincipal",
    "MCPReceiptProvider",
    "MCPServiceSettings",
    "MCPStore",
    "MemoryMCPStore",
    "OperationConflictError",
    "OperationReceipt",
    "OperationReceiptResult",
    "OutputContext",
    "OutputPolicy",
    "SubjectKind",
    "current_mcp_access_context",
    "is_loopback_host",
    "load_mcp_service_settings",
    "mcp_access_context",
]
