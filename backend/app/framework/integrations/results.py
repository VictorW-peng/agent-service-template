"""Structured result provenance metadata and strict list-result models."""
from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime
from enum import StrEnum
from typing import Generic, TypeVar

from pydantic import BaseModel, ConfigDict, field_validator, model_validator

from ..runtime.errors import valid_public_text
from .context import current_integration_context

T = TypeVar("T")


def _check_non_empty_text(value: object, field_name: str) -> str:
    if not valid_public_text(value):
        raise ValueError(f"{field_name} must be a non-empty valid text string")
    return value.strip()


def _check_aware_datetime(value: datetime, field_name: str) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{field_name} must be timezone-aware")
    return value


class ResultSource(BaseModel):
    """Business system or data source backing a tool result."""

    model_config = ConfigDict(extra="forbid")

    code: str
    name: str

    @field_validator("code", "name", mode="before")
    @classmethod
    def _validate_text(cls, value: object, info) -> str:
        return _check_non_empty_text(value, info.field_name)


class ResultMeta(BaseModel):
    """Provenance, data freshness, generation time, and request trace metadata."""

    model_config = ConfigDict(extra="forbid")

    sources: list[ResultSource]
    data_time: datetime | None
    generated_at: datetime
    request_id: str
    source_ref: str | None = None

    @field_validator("sources")
    @classmethod
    def _validate_sources(cls, value: list[ResultSource]) -> list[ResultSource]:
        if not value:
            raise ValueError("sources must contain at least one ResultSource")
        return value

    @field_validator("data_time")
    @classmethod
    def _validate_data_time(cls, value: datetime | None) -> datetime | None:
        if value is None:
            return None
        return _check_aware_datetime(value, "data_time")

    @field_validator("generated_at")
    @classmethod
    def _validate_generated_at(cls, value: datetime) -> datetime:
        return _check_aware_datetime(value, "generated_at").astimezone(UTC)

    @field_validator("request_id", mode="before")
    @classmethod
    def _validate_request_id(cls, value: object) -> str:
        return _check_non_empty_text(value, "request_id")

    @field_validator("source_ref", mode="before")
    @classmethod
    def _validate_source_ref(cls, value: object) -> str | None:
        if value is None:
            return None
        return _check_non_empty_text(value, "source_ref")


def build_result_meta(
    *,
    sources: Sequence[ResultSource],
    data_time: datetime | None,
    source_ref: str | None = None,
) -> ResultMeta:
    """Build ResultMeta from the currently active integration call context."""
    ctx = current_integration_context()
    if ctx is None or not ctx.active:
        raise RuntimeError("No active integration call context")
    return ResultMeta(
        sources=list(sources),
        data_time=data_time,
        generated_at=datetime.now(UTC),
        request_id=ctx.request_id,
        source_ref=source_ref,
    )


class PageInfo(BaseModel):
    """Pagination cursor state returned alongside paginated list results."""

    model_config = ConfigDict(extra="forbid")

    has_next: bool
    next_cursor: str | None = None

    @field_validator("has_next", mode="before")
    @classmethod
    def _validate_has_next(cls, value: object) -> bool:
        if type(value) is not bool:
            raise ValueError("has_next must be a boolean")
        return value

    @field_validator("next_cursor", mode="before")
    @classmethod
    def _validate_next_cursor(cls, value: object) -> str | None:
        if value is None:
            return None
        return _check_non_empty_text(value, "next_cursor")

    @model_validator(mode="after")
    def _validate_consistency(self) -> PageInfo:
        if not self.has_next and self.next_cursor is not None:
            raise ValueError("next_cursor must be None when has_next is False")
        return self


class TruncationReason(StrEnum):
    ROW_LIMIT = "row_limit"
    SIZE_LIMIT = "size_limit"
    PAGINATION = "pagination"


class ListResult(BaseModel, Generic[T]):
    """Strict list result enforcing count, total, truncation, and metadata invariants."""

    model_config = ConfigDict(extra="forbid")

    items: list[T]
    count: int
    truncated: bool
    total: int | None = None
    truncation_reason: TruncationReason | None = None
    page_info: PageInfo | None = None
    result_meta: ResultMeta

    @field_validator("count", mode="before")
    @classmethod
    def _validate_count(cls, value: object) -> int:
        if type(value) is not int or value < 0:
            raise ValueError("count must be a non-negative integer")
        return value

    @field_validator("total", mode="before")
    @classmethod
    def _validate_total(cls, value: object) -> int | None:
        if value is None:
            return None
        if type(value) is not int or value < 0:
            raise ValueError("total must be a non-negative integer or None")
        return value

    @field_validator("truncated", mode="before")
    @classmethod
    def _validate_truncated(cls, value: object) -> bool:
        if type(value) is not bool:
            raise ValueError("truncated must be a boolean")
        return value

    @model_validator(mode="after")
    def _validate_invariants(self) -> ListResult[T]:
        if self.count != len(self.items):
            raise ValueError("count must equal len(items)")
        if self.total is not None and self.total < self.count:
            raise ValueError("total cannot be less than count")
        if not self.truncated:
            if self.total != self.count:
                raise ValueError("full list requires total == count")
            if self.truncation_reason is not None:
                raise ValueError("full list requires truncation_reason to be None")
            if self.page_info is not None and self.page_info.has_next:
                raise ValueError("full list cannot declare page_info.has_next=True")
        else:
            if self.truncation_reason is None:
                raise ValueError("truncated list requires a valid truncation_reason")
            if (
                self.truncation_reason is not TruncationReason.PAGINATION
                and self.total is not None
                and self.total <= self.count
            ):
                raise ValueError("non-pagination truncation requires total > count when total is known")
        return self


__all__ = [
    "ListResult",
    "PageInfo",
    "ResultMeta",
    "ResultSource",
    "TruncationReason",
    "build_result_meta",
]
