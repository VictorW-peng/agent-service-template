"""Internal revocable context seams for active integration calls and app resources."""
from __future__ import annotations

from collections.abc import Awaitable, Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any
from uuid import uuid4

from ..runtime.errors import valid_public_text
from .errors import CapabilityNotReadyError


@dataclass(slots=True)
class IntegrationCallContext:
    """Revocable context bound to one active integration / tool call."""

    request_id: str
    run_id: str | None = None
    invocation_id: str | None = None
    operation_id: str | None = None
    before_http: Callable[[Any, Any], Awaitable[None]] | None = None
    on_write_dispatch: Callable[[], None] | None = None
    _active: bool = field(default=True, init=False, repr=False)

    @property
    def active(self) -> bool:
        return self._active

    def revoke(self) -> None:
        self._active = False


@dataclass(slots=True)
class _ResourcesBinding:
    resources: Any
    active: bool = True


_integration_context: ContextVar[IntegrationCallContext | None] = ContextVar(
    "integration_call_context",
    default=None,
)
_app_resources: ContextVar[_ResourcesBinding | None] = ContextVar(
    "app_resources_context",
    default=None,
)


@contextmanager
def integration_call_context(
    *,
    run_id: str | None = None,
    invocation_id: str | None = None,
    request_id: str | None = None,
    operation_id: str | None = None,
    before_http: Callable[[Any, Any], Awaitable[None]] | None = None,
    on_write_dispatch: Callable[[], None] | None = None,
) -> Iterator[IntegrationCallContext]:
    if request_id is None:
        resolved_request_id = uuid4().hex
    else:
        if not valid_public_text(request_id):
            raise ValueError("request_id must be a non-empty valid string")
        resolved_request_id = request_id.strip()
    ctx = IntegrationCallContext(
        request_id=resolved_request_id,
        run_id=run_id,
        invocation_id=invocation_id,
        operation_id=operation_id,
        before_http=before_http,
        on_write_dispatch=on_write_dispatch,
    )
    token = _integration_context.set(ctx)
    try:
        yield ctx
    finally:
        ctx.revoke()
        _integration_context.reset(token)


def current_integration_context() -> IntegrationCallContext | None:
    """Return the active (or revoked, in a leaked child task) IntegrationCallContext, or None."""
    return _integration_context.get()


@contextmanager
def app_resources_context(resources: Any) -> Iterator[Any]:
    binding = _ResourcesBinding(resources=resources, active=True)
    token = _app_resources.set(binding)
    try:
        yield resources
    finally:
        binding.active = False
        _app_resources.reset(token)


def current_resources() -> Any | None:
    """Return the active AppResources container, or None outside an active context."""
    binding = _app_resources.get()
    if binding is None or not binding.active:
        return None
    return binding.resources


def current_resource(name: str) -> Any:
    """Read a managed external resource from the currently active tool or integration call."""
    resources = current_resources()
    if resources is None:
        raise CapabilityNotReadyError(name)
    return resources.get(name)


__all__ = [
    "IntegrationCallContext",
    "app_resources_context",
    "current_integration_context",
    "current_resource",
    "current_resources",
    "integration_call_context",
]
