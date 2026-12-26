"""Persistence port for embedded MCP confirmation jti replay protection and inbound audit."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Protocol, runtime_checkable

from ..runtime.errors import valid_public_text

_VALID_OWNER_KINDS = frozenset({"user", "service", "development"})
_VALID_AUTHORIZATIONS = frozenset({"not_checked", "allowed", "denied", "unavailable"})
_VALID_DISPATCHES = frozenset({"not_sent", "uncertain", "dispatched"})
_VALID_OUTCOMES = frozenset({"pending", "not_executed", "success", "failed", "unknown"})
_VALID_EFFECTS = frozenset({"read", "write"})
_VALID_MODES = frozenset({"direct", "confirm"})


def require_aware_utc(value: datetime, name: str) -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{name} must be a timezone-aware datetime")
    return value.astimezone(UTC)


def _require_text(value: object, name: str, max_length: int) -> str:
    if not valid_public_text(value):
        raise ValueError(f"{name} must be a non-empty valid string")
    text = value.strip()
    if len(text) > max_length:
        raise ValueError(f"{name} exceeds maximum length of {max_length}")
    return text


@dataclass(frozen=True, kw_only=True)
class InboundAuditRecord:
    """Single inbound /mcp tool invocation audit entry persisted to log_tool_audit."""

    app_name: str
    app_version: str | None = None
    run_no: str = "-"
    invocation_id: str
    related_invocation_id: str | None = None
    owner_kind: str
    owner_id: str
    initiator: str = "mcp_caller"
    source: str = "mcp_inbound"
    service_name: str | None = None
    service_version: str | None = None
    tool_name: str | None = None
    effect: str | None = None
    confirmation_mode: str | None = None
    operation_id: str | None = None
    request_id: str | None = None
    authorization: str
    basis: str | None = None
    dispatch: str
    outcome: str
    reason: str | None = None
    duration_ms: int | None = None
    upstream_state: str | None = None
    evidence_source: str | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "app_name", _require_text(self.app_name, "app_name", 255))
        object.__setattr__(self, "run_no", _require_text(self.run_no, "run_no", 64))
        object.__setattr__(self, "invocation_id", _require_text(self.invocation_id, "invocation_id", 128))
        if self.owner_kind not in _VALID_OWNER_KINDS:
            raise ValueError(f"owner_kind must be one of {sorted(_VALID_OWNER_KINDS)}")
        object.__setattr__(self, "owner_id", _require_text(self.owner_id, "owner_id", 255))
        if self.source != "mcp_inbound":
            raise ValueError("source must be 'mcp_inbound'")
        if self.initiator != "mcp_caller":
            raise ValueError("initiator must be 'mcp_caller'")
        if self.authorization not in _VALID_AUTHORIZATIONS:
            raise ValueError("invalid authorization value")
        if self.dispatch not in _VALID_DISPATCHES:
            raise ValueError("invalid dispatch value")
        if self.outcome not in _VALID_OUTCOMES:
            raise ValueError("invalid outcome value")
        if self.effect is not None and self.effect not in _VALID_EFFECTS:
            raise ValueError("invalid effect value")
        if self.confirmation_mode is not None and self.confirmation_mode not in _VALID_MODES:
            raise ValueError("invalid confirmation_mode value")
        if self.duration_ms is not None and (type(self.duration_ms) is not int or self.duration_ms < 0):
            raise ValueError("duration_ms must be a non-negative integer")


@runtime_checkable
class MCPStore(Protocol):
    """Minimal persistence seam for embedded MCP replay protection and inbound audit."""

    async def consume_confirmation_jti(
        self,
        *,
        issuer: str,
        audience: str,
        jti: str,
        expires_at: datetime,
        now: datetime,
    ) -> bool: ...

    async def record_inbound_audit(self, record: InboundAuditRecord) -> None: ...


class MemoryMCPStore:
    """In-memory MCPStore adapter for fast rule unit tests."""

    def __init__(self) -> None:
        self.jtis: dict[tuple[str, str, str], datetime] = {}
        self.audits: list[InboundAuditRecord] = []

    async def consume_confirmation_jti(
        self,
        *,
        issuer: str,
        audience: str,
        jti: str,
        expires_at: datetime,
        now: datetime,
    ) -> bool:
        issuer = _require_text(issuer, "issuer", 255)
        audience = _require_text(audience, "audience", 255)
        jti = _require_text(jti, "jti", 255)
        expires_utc = require_aware_utc(expires_at, "expires_at")
        now_utc = require_aware_utc(now, "now")

        key = (issuer, audience, jti)
        consumed = key not in self.jtis
        if consumed:
            self.jtis[key] = expires_utc
        expired = [item for item, deadline in self.jtis.items() if deadline <= now_utc]
        for item in expired:
            del self.jtis[item]
        return consumed

    async def record_inbound_audit(self, record: InboundAuditRecord) -> None:
        if not isinstance(record, InboundAuditRecord):
            raise ValueError("record must be an InboundAuditRecord")
        self.audits.append(record)


__all__ = [
    "InboundAuditRecord",
    "MCPStore",
    "MemoryMCPStore",
    "require_aware_utc",
]
