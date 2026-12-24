"""Strict Pydantic response schemas built on ResultMeta and ListResult."""
from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, ConfigDict

from app.extensions import ListResult, ResultMeta


class DeviceStatusResult(BaseModel):
    """Structured single-device inspection result with provenance metadata."""

    model_config = ConfigDict(extra="forbid")

    device_id: str
    site_id: str
    line_code: str
    name: str
    status: str
    temperature_c: float
    result_meta: ResultMeta


class AlarmItem(BaseModel):
    """One normalized alarm item inside AlarmListResult."""

    model_config = ConfigDict(extra="forbid")

    alarm_id: str
    device_id: str
    site_id: str
    severity: str
    message: str
    raised_at: datetime
    acknowledged: bool


class AlarmListResult(ListResult[AlarmItem]):
    """Strict alarm list enforcing count/total/truncation/meta invariants."""


class AckResult(BaseModel):
    """Structured write receipt returned after confirming an equipment alarm."""

    model_config = ConfigDict(extra="forbid")

    alarm_id: str
    device_id: str
    operation_id: str
    acknowledged_by: str
    acknowledged_at: datetime
    reconciled: bool = False
    result_meta: ResultMeta
