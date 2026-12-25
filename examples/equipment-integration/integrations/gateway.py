"""Domain gateway protocol and models (zero LLM, MCP, or Web framework awareness)."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Literal, Protocol

from app.extensions import DependencyError, DependencyErrorCode, UpstreamExecutionState

EquipmentMode = Literal["http", "async_sdk", "sync_sdk", "query"]
OverflowMode = Literal["truncate", "reject"]


@dataclass(frozen=True, slots=True)
class DeviceStatus:
    """Normalized equipment status returned by any underlying data source."""

    device_id: str
    site_id: str
    line_code: str
    name: str
    status: str
    temperature_c: float
    updated_at: datetime | None
    source_code: str
    source_name: str
    source_ref: str | None = None


@dataclass(frozen=True, slots=True)
class AlarmRecord:
    """Normalized equipment alarm record."""

    alarm_id: str
    device_id: str
    site_id: str
    severity: str
    message: str
    raised_at: datetime
    acknowledged: bool
    acknowledged_by: str | None = None
    operation_id: str | None = None


@dataclass(frozen=True, slots=True)
class AlarmQueryResult:
    """Bounded alarm list with truncation and provenance facts."""

    items: tuple[AlarmRecord, ...]
    truncated: bool
    total: int | None
    data_time: datetime | None
    source_code: str
    source_name: str
    source_ref: str | None = None


@dataclass(frozen=True, slots=True)
class ReceiptOwner:
    """Owner identity paired with operation_id to isolate delegated MCP write receipts."""

    application_id: str
    subject_kind: str
    subject_id: str

    def __post_init__(self) -> None:
        if not (self.application_id and self.subject_kind and self.subject_id):
            raise ValueError("ReceiptOwner requires non-empty application_id, subject_kind, and subject_id")


@dataclass(frozen=True, slots=True)
class AcknowledgeReceipt:
    """Upstream receipt confirming an alarm acknowledgement write."""

    alarm_id: str
    device_id: str
    operation_id: str
    acknowledged_by: str
    acknowledged_at: datetime
    source_code: str
    source_name: str
    owner: ReceiptOwner | None = None


def ensure_site_allowed(site_id: str, allowed_sites: frozenset[str]) -> None:
    """Enforce site-level ownership before exposing equipment or alarm records."""
    if site_id not in allowed_sites:
        raise DependencyError(
            DependencyErrorCode.QUERY_SCOPE_DENIED,
            UpstreamExecutionState.NOT_SENT,
            "无权访问目标厂区的设备与告警数据。",
        )


class EquipmentGateway(Protocol):
    """Unified domain anti-corruption interface implemented by all four source adapters."""

    async def get_device_status(
        self,
        device_id: str,
        *,
        allowed_sites: frozenset[str],
    ) -> DeviceStatus: ...

    async def list_alarms(
        self,
        *,
        site_id: str,
        allowed_sites: frozenset[str],
        limit: int = 20,
        overflow_mode: OverflowMode = "truncate",
    ) -> AlarmQueryResult: ...

    async def acknowledge_alarm(
        self,
        *,
        alarm_id: str,
        operator: str,
        reason: str,
        operation_id: str,
        allowed_sites: frozenset[str],
    ) -> AcknowledgeReceipt: ...

    async def lookup_ack_receipt(
        self,
        *,
        operation_id: str,
    ) -> AcknowledgeReceipt | None: ...
