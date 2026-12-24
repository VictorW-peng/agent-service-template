"""Immutable execution policy, hard limits, and environment configuration parsing."""
from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass, field, replace

from ..config.environment import (
    INTEGRATION_DEFAULT_HTTP_RESPONSE_BYTES,
    INTEGRATION_MAX_ASYNC_CONCURRENCY,
    INTEGRATION_MAX_BLOCKING_WORKERS,
    INTEGRATION_MAX_HTTP_CONCURRENCY,
    INTEGRATION_MAX_HTTP_RESPONSE_BYTES,
    INTEGRATION_MAX_QUERY_ROWS,
    INTEGRATION_MAX_TIMEOUT_SECONDS,
    resolve_integration_settings,
    resolve_shutdown_timeout,
)

MAX_TIMEOUT_SECONDS = INTEGRATION_MAX_TIMEOUT_SECONDS
MAX_HTTP_CONCURRENCY = INTEGRATION_MAX_HTTP_CONCURRENCY
MAX_ASYNC_CONCURRENCY = INTEGRATION_MAX_ASYNC_CONCURRENCY
MAX_BLOCKING_WORKERS = INTEGRATION_MAX_BLOCKING_WORKERS
MAX_QUERY_ROWS = INTEGRATION_MAX_QUERY_ROWS
DEFAULT_HTTP_RESPONSE_BYTES = INTEGRATION_DEFAULT_HTTP_RESPONSE_BYTES
MAX_HTTP_RESPONSE_BYTES = INTEGRATION_MAX_HTTP_RESPONSE_BYTES

_PUBLIC_POLICY_FIELDS = frozenset({
    "timeout_seconds",
    "http_connect_timeout_seconds",
    "http_read_timeout_seconds",
    "http_max_concurrency",
    "async_max_concurrency",
    "blocking_max_workers",
    "queue_max_size",
    "queue_timeout_ms",
    "query_max_rows",
    "http_max_response_bytes",
})


def _validate_float(name: str, value: object, *, maximum: float) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{name} must be a finite number in (0, {maximum:g}]")
    number = float(value)
    if not math.isfinite(number) or not 0 < number <= maximum:
        raise ValueError(f"{name} must be a finite number in (0, {maximum:g}]")
    return number


def _validate_int(name: str, value: object, *, minimum: int, maximum: int | None = None) -> int:
    if type(value) is not int:
        if maximum is None:
            raise ValueError(f"{name} must be an integer >= {minimum}")
        raise ValueError(f"{name} must be an integer between {minimum} and {maximum}")
    if value < minimum or (maximum is not None and value > maximum):
        if maximum is None:
            raise ValueError(f"{name} must be an integer >= {minimum}")
        raise ValueError(f"{name} must be an integer between {minimum} and {maximum}")
    return value


@dataclass(frozen=True, slots=True)
class ExecutionPolicy:
    """Immutable execution limits shared by integration runners and HTTP clients."""

    timeout_seconds: float = 10.0
    http_connect_timeout_seconds: float = 3.0
    http_read_timeout_seconds: float = 8.0
    http_max_concurrency: int = 20
    async_max_concurrency: int = 20
    blocking_max_workers: int = 4
    queue_max_size: int = 20
    queue_timeout_ms: int = 500
    query_max_rows: int = 100
    http_max_response_bytes: int = DEFAULT_HTTP_RESPONSE_BYTES
    _supervisor: object | None = field(default=None, repr=False, compare=False)

    def __post_init__(self) -> None:
        object.__setattr__(
            self,
            "timeout_seconds",
            _validate_float("timeout_seconds", self.timeout_seconds, maximum=MAX_TIMEOUT_SECONDS),
        )
        object.__setattr__(
            self,
            "http_connect_timeout_seconds",
            _validate_float(
                "http_connect_timeout_seconds",
                self.http_connect_timeout_seconds,
                maximum=MAX_TIMEOUT_SECONDS,
            ),
        )
        object.__setattr__(
            self,
            "http_read_timeout_seconds",
            _validate_float(
                "http_read_timeout_seconds",
                self.http_read_timeout_seconds,
                maximum=MAX_TIMEOUT_SECONDS,
            ),
        )
        _validate_int("http_max_concurrency", self.http_max_concurrency, minimum=1, maximum=MAX_HTTP_CONCURRENCY)
        _validate_int("async_max_concurrency", self.async_max_concurrency, minimum=1, maximum=MAX_ASYNC_CONCURRENCY)
        _validate_int("blocking_max_workers", self.blocking_max_workers, minimum=1, maximum=MAX_BLOCKING_WORKERS)
        _validate_int("queue_max_size", self.queue_max_size, minimum=0)
        _validate_int("queue_timeout_ms", self.queue_timeout_ms, minimum=0)
        _validate_int("query_max_rows", self.query_max_rows, minimum=1, maximum=MAX_QUERY_ROWS)
        _validate_int(
            "http_max_response_bytes",
            self.http_max_response_bytes,
            minimum=1,
            maximum=MAX_HTTP_RESPONSE_BYTES,
        )

    def with_overrides(self, **values: object) -> ExecutionPolicy:
        unknown = set(values) - _PUBLIC_POLICY_FIELDS
        if unknown:
            raise ValueError(f"Unknown ExecutionPolicy override(s): {', '.join(sorted(unknown))}")
        updates = {key: value for key, value in values.items() if value is not None}
        if not updates:
            return self
        return replace(self, **updates)

    def with_supervisor(self, supervisor: object | None) -> ExecutionPolicy:
        """Internal helper for attaching a per-app ExecutionSupervisor."""
        return replace(self, _supervisor=supervisor)


def load_execution_policy(environ: Mapping[str, str]) -> ExecutionPolicy:
    """Parse and validate the application default ExecutionPolicy from environment variables."""
    return ExecutionPolicy(**resolve_integration_settings(environ))


__all__ = [
    "DEFAULT_HTTP_RESPONSE_BYTES",
    "ExecutionPolicy",
    "MAX_ASYNC_CONCURRENCY",
    "MAX_BLOCKING_WORKERS",
    "MAX_HTTP_CONCURRENCY",
    "MAX_HTTP_RESPONSE_BYTES",
    "MAX_QUERY_ROWS",
    "MAX_TIMEOUT_SECONDS",
    "load_execution_policy",
    "resolve_shutdown_timeout",
]
