"""Application-level managed external resource lifecycle and registry."""
from __future__ import annotations

import logging
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from enum import StrEnum
from inspect import isawaitable, iscoroutinefunction, signature
from typing import Any, Literal, Protocol, runtime_checkable

from .errors import (
    CapabilityDisabledError,
    CapabilityNotReadyError,
    CapabilityStartupError,
)
from .policy import ExecutionPolicy

logger = logging.getLogger(__name__)

RESOURCE_NAME_MAX_LENGTH = 64
RESOURCE_NAME_RE = re.compile(r"^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)*$")


def validate_resource_name(name: str) -> str:
    if type(name) is not str or not name or len(name) > RESOURCE_NAME_MAX_LENGTH or not RESOURCE_NAME_RE.fullmatch(name):
        raise ValueError("Invalid resource name")
    return name


@runtime_checkable
class ManagedClient(Protocol):
    """Protocol implemented by managed external resources registered on BusinessApp."""

    def start(self) -> Awaitable[None] | None: ...

    def close(self) -> Awaitable[None] | None: ...


class CapabilityStatus(StrEnum):
    CONFIGURED = "configured"
    READY = "ready"
    DISABLED = "disabled"
    ERROR = "error"


@dataclass(slots=True)
class _ResourceEntry:
    name: str
    factory: Callable[[], ManagedClient]
    required: bool
    enabled: bool
    status: CapabilityStatus
    instance: ManagedClient | None = None
    startup_failed: bool = False


async def _invoke_lifecycle(method: Callable[[], Awaitable[None] | None]) -> None:
    result = method()
    if isawaitable(result):
        await result


async def _safe_close(client: ManagedClient | None, *, name: str) -> None:
    if client is None:
        return
    close = getattr(client, "close", None)
    if not callable(close):
        return
    try:
        await _invoke_lifecycle(close)
    except Exception:
        # Never log raw exception details (may contain credentials/URLs); never block cleanup.
        logger.warning("Managed resource close failed: resource=%s", name)


class AppResources:
    """Per-application container managing startup, readiness, access, and reverse-order cleanup."""

    def __init__(self) -> None:
        self._entries: dict[str, _ResourceEntry] = {}
        self._started: bool = False
        self._closing: bool = False

    def _register(
        self,
        name: str,
        *,
        factory: Callable[[], ManagedClient],
        required: bool,
        enabled: bool = True,
    ) -> None:
        if self._started or self._closing:
            raise RuntimeError("Cannot register resources after startup")
        validated = validate_resource_name(name)
        if validated in self._entries:
            raise ValueError(f"Duplicate resource name: {validated}")
        if not callable(factory) or iscoroutinefunction(factory) or (
            not isinstance(factory, type) and iscoroutinefunction(getattr(factory, "__call__", None))
        ):
            raise ValueError("Resource factory must be a synchronous zero-argument callable")
        try:
            signature(factory).bind()
        except (TypeError, ValueError) as exc:
            raise ValueError("Resource factory must accept no arguments") from exc
        if type(required) is not bool:
            raise ValueError("Resource required flag must be a bool")
        if type(enabled) is not bool:
            raise ValueError("Resource enabled flag must be a bool")
        status = CapabilityStatus.CONFIGURED if enabled else CapabilityStatus.DISABLED
        self._entries[validated] = _ResourceEntry(
            name=validated,
            factory=factory,
            required=required,
            enabled=enabled,
            status=status,
        )

    def names(self) -> tuple[str, ...]:
        return tuple(self._entries)

    def __contains__(self, name: object) -> bool:
        return isinstance(name, str) and name in self._entries

    async def start(self) -> None:
        if self._started:
            return
        self._closing = False
        started_entries: list[_ResourceEntry] = []
        for entry in self._entries.values():
            if not entry.enabled:
                entry.status = CapabilityStatus.DISABLED
                continue
            client: ManagedClient | None = None
            try:
                client = entry.factory()
                start_fn = getattr(client, "start", None)
                close_fn = getattr(client, "close", None)
                if not callable(start_fn) or not callable(close_fn):
                    raise TypeError("Managed resource must define callable start() and close()")
                entry.instance = client
                await _invoke_lifecycle(start_fn)
                entry.status = CapabilityStatus.READY
                entry.startup_failed = False
                started_entries.append(entry)
            except BaseException as exc:
                await _safe_close(client, name=entry.name)
                entry.instance = None
                if not isinstance(exc, Exception):
                    entry.status = CapabilityStatus.CONFIGURED
                    for previous in reversed(started_entries):
                        await _safe_close(previous.instance, name=previous.name)
                        previous.instance = None
                        previous.status = CapabilityStatus.CONFIGURED
                    raise
                logger.warning("Managed resource startup failed: resource=%s required=%s", entry.name, entry.required)
                entry.status = CapabilityStatus.ERROR
                entry.startup_failed = True
                if entry.required:
                    for previous in reversed(started_entries):
                        await _safe_close(previous.instance, name=previous.name)
                        previous.instance = None
                        previous.status = CapabilityStatus.CONFIGURED
                    raise CapabilityStartupError(entry.name) from None
        self._started = True

    async def close(self) -> None:
        self._closing = True
        try:
            for entry in reversed(list(self._entries.values())):
                if entry.instance is not None:
                    await _safe_close(entry.instance, name=entry.name)
                    entry.instance = None
                if entry.enabled and not entry.startup_failed:
                    entry.status = CapabilityStatus.CONFIGURED
        finally:
            self._started = False

    def get(self, name: str) -> Any:
        entry = self._entries.get(name)
        if entry is None:
            raise CapabilityNotReadyError(name)
        if not entry.enabled or entry.status is CapabilityStatus.DISABLED:
            raise CapabilityDisabledError(name)
        if self._closing:
            raise CapabilityNotReadyError(name)
        if entry.startup_failed or entry.status is CapabilityStatus.ERROR:
            raise CapabilityStartupError(name)
        if entry.status is not CapabilityStatus.READY or entry.instance is None:
            raise CapabilityNotReadyError(name)
        return entry.instance

    def ready(self) -> bool:
        if self._closing:
            return False
        return all(
            entry.status is CapabilityStatus.READY
            for entry in self._entries.values()
            if entry.required
        )

    def statuses(self) -> dict[str, str]:
        return {name: entry.status.value for name, entry in self._entries.items()}


class ResourceRegistry:
    """Registration handle passed to BusinessApp.resources(registry) during startup."""

    def __init__(
        self,
        resources: AppResources,
        *,
        execution: ExecutionPolicy,
        environment: Literal["local", "test", "production"],
    ) -> None:
        self._resources = resources
        self._execution = execution
        self._environment = environment
        self._frozen = False

    @property
    def execution(self) -> ExecutionPolicy:
        return self._execution

    @property
    def environment(self) -> Literal["local", "test", "production"]:
        return self._environment

    def register(
        self,
        name: str,
        *,
        factory: Callable[[], ManagedClient],
        required: bool,
        enabled: bool = True,
    ) -> None:
        if self._frozen:
            raise RuntimeError("ResourceRegistry is closed after registration")
        self._resources._register(name, factory=factory, required=required, enabled=enabled)

    def freeze(self) -> None:
        self._frozen = True


__all__ = [
    "AppResources",
    "CapabilityStatus",
    "ManagedClient",
    "RESOURCE_NAME_MAX_LENGTH",
    "RESOURCE_NAME_RE",
    "ResourceRegistry",
    "validate_resource_name",
]
