"""Public declaration types for the embedded MCP service.

Zero web, ORM, AgentScope, or MCP SDK runtime dependencies.
"""
from __future__ import annotations

from collections.abc import Awaitable, Callable, Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import KW_ONLY, dataclass
from datetime import UTC, datetime
from enum import StrEnum
from inspect import iscoroutinefunction
from types import MappingProxyType
from typing import Any, Protocol, runtime_checkable

from pydantic import BaseModel, ConfigDict, field_validator, model_validator

from ..integrations import QueryLimits, ResultMeta, ResultSource, UpstreamExecutionState
from ..runtime.errors import valid_public_text


def _freeze_value(value: Any) -> Any:
    if isinstance(value, Mapping):
        return MappingProxyType({k: _freeze_value(v) for k, v in value.items()})
    if isinstance(value, list):
        return tuple(_freeze_value(item) for item in value)
    if isinstance(value, tuple):
        return tuple(_freeze_value(item) for item in value)
    if isinstance(value, (set, frozenset)):
        return frozenset(_freeze_value(item) for item in value)
    return value


def _freeze_mapping(value: Mapping[str, Any], name: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise ValueError(f"{name} must be a mapping")
    frozen: dict[str, Any] = {}
    for key, item in value.items():
        if type(key) is not str:
            raise ValueError(f"{name} keys must be strings")
        frozen[key] = _freeze_value(item)
    return MappingProxyType(frozen)


def _check_non_empty_text(value: object, field_name: str, *, max_length: int | None = None) -> str:
    if not valid_public_text(value):
        raise ValueError(f"{field_name} must be a non-empty valid text string")
    text = value.strip()
    if max_length is not None and len(text) > max_length:
        raise ValueError(f"{field_name} exceeds maximum length of {max_length}")
    return text


class SubjectKind(StrEnum):
    USER = "user"
    SERVICE = "service"


@dataclass(frozen=True)
class MCPPrincipal:
    """Verified inbound MCP caller identity."""

    subject_kind: SubjectKind
    subject_id: str
    application_id: str
    scopes: frozenset[str] = frozenset()

    def __post_init__(self) -> None:
        if not isinstance(self.subject_kind, SubjectKind):
            raise ValueError("subject_kind must be a SubjectKind")
        object.__setattr__(
            self, "subject_id", _check_non_empty_text(self.subject_id, "subject_id", max_length=255)
        )
        object.__setattr__(
            self, "application_id", _check_non_empty_text(self.application_id, "application_id", max_length=255)
        )
        if not isinstance(self.scopes, frozenset):
            raise ValueError("scopes must be a frozenset of strings")
        normalized = frozenset(_check_non_empty_text(scope, "scope", max_length=255) for scope in self.scopes)
        object.__setattr__(self, "scopes", normalized)


@dataclass(frozen=True)
class MCPAccessContext:
    """Frozen view of an authorized or pending inbound MCP tool invocation."""

    principal: MCPPrincipal
    tool_name: str
    arguments: Mapping[str, Any]
    request_id: str
    operation_id: str | None = None
    args_digest: str | None = None
    result_scope: Mapping[str, object] | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.principal, MCPPrincipal):
            raise ValueError("principal must be an MCPPrincipal")
        object.__setattr__(self, "tool_name", _check_non_empty_text(self.tool_name, "tool_name", max_length=255))
        object.__setattr__(self, "arguments", _freeze_mapping(self.arguments, "arguments"))
        object.__setattr__(self, "request_id", _check_non_empty_text(self.request_id, "request_id", max_length=255))
        if self.operation_id is not None:
            object.__setattr__(
                self, "operation_id", _check_non_empty_text(self.operation_id, "operation_id", max_length=128)
            )
        if self.args_digest is not None:
            object.__setattr__(
                self, "args_digest", _check_non_empty_text(self.args_digest, "args_digest", max_length=128)
            )
        if self.result_scope is not None:
            object.__setattr__(self, "result_scope", _freeze_mapping(self.result_scope, "result_scope"))


@dataclass(frozen=True)
class MCPAccessDecision:
    """Authorization outcome for an inbound MCP tool call."""

    allowed: bool
    business_code: str | None = None
    result_scope: Mapping[str, object] | None = None

    def __post_init__(self) -> None:
        if type(self.allowed) is not bool:
            raise ValueError("allowed must be a boolean")
        if self.business_code is not None:
            object.__setattr__(
                self, "business_code", _check_non_empty_text(self.business_code, "business_code", max_length=64)
            )
        if self.result_scope is not None:
            object.__setattr__(self, "result_scope", _freeze_mapping(self.result_scope, "result_scope"))


class OperationConflictError(Exception):
    """Raised when an operation_id conflicts with an existing write of different intent."""

    def __init__(self, message: str = "Operation conflict", *, business_code: str | None = None) -> None:
        super().__init__(message)
        if business_code is not None:
            business_code = _check_non_empty_text(business_code, "business_code", max_length=64)
        self.business_code = business_code


class OperationReceipt(BaseModel):
    """Source-of-truth receipt for a delegated write operation."""

    model_config = ConfigDict(extra="forbid")

    operation_id: str
    execution_state: UpstreamExecutionState
    recorded_at: datetime
    public_message: str | None = None
    business_reference: str | None = None

    @field_validator("operation_id", mode="before")
    @classmethod
    def _validate_operation_id(cls, value: object) -> str:
        return _check_non_empty_text(value, "operation_id", max_length=128)

    @field_validator("recorded_at")
    @classmethod
    def _validate_recorded_at(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("recorded_at must be timezone-aware")
        return value.astimezone(UTC)

    @field_validator("public_message", "business_reference", mode="before")
    @classmethod
    def _validate_optional_text(cls, value: object, info) -> str | None:
        if value is None:
            return None
        return _check_non_empty_text(value, info.field_name)


class OperationReceiptResult(BaseModel):
    """Structured result returned by the auto-registered get_operation_receipt tool."""

    model_config = ConfigDict(extra="forbid")

    found: bool
    receipt: OperationReceipt | None = None
    result_meta: ResultMeta

    @field_validator("found", mode="before")
    @classmethod
    def _validate_found(cls, value: object) -> bool:
        if type(value) is not bool:
            raise ValueError("found must be a boolean")
        return value

    @model_validator(mode="after")
    def _validate_consistency(self) -> OperationReceiptResult:
        if self.found != (self.receipt is not None):
            raise ValueError("found must match whether receipt is present")
        return self


@dataclass(frozen=True)
class OutputContext:
    """Context passed to an OutputPolicy before result serialization."""

    tool_name: str
    request_id: str
    scope: Mapping[str, object] | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "tool_name", _check_non_empty_text(self.tool_name, "tool_name", max_length=255))
        object.__setattr__(self, "request_id", _check_non_empty_text(self.request_id, "request_id", max_length=255))
        if self.scope is not None:
            object.__setattr__(self, "scope", _freeze_mapping(self.scope, "scope"))


@runtime_checkable
class OutputPolicy(Protocol):
    """Synchronous output-narrowing hook applied before byte-limit truncation."""

    def apply(self, result: BaseModel, context: OutputContext) -> BaseModel: ...


@runtime_checkable
class MCPDelegationVerifier(Protocol):
    """Custom inbound app/delegation token verifier."""

    def verify(self, token: str) -> MCPPrincipal | Awaitable[MCPPrincipal]: ...


@runtime_checkable
class MCPReceiptProvider(Protocol):
    """Business receipt lookup adapter required when exposing any WriteOperation tool."""

    @property
    def source(self) -> ResultSource: ...

    def authorize(self, context: MCPAccessContext) -> MCPAccessDecision | Awaitable[MCPAccessDecision]: ...

    async def lookup(self, operation_id: str, *, principal: MCPPrincipal) -> OperationReceipt | None: ...


@dataclass(frozen=True)
class ExposedMCPTool:
    """Wrapper attaching cross-service exposure policy to a business tool function."""

    function: Callable[..., Any]
    _: KW_ONLY
    required_scopes: tuple[str, ...] = ()
    authorize: Callable[[MCPAccessContext], MCPAccessDecision | Awaitable[MCPAccessDecision]] | None = None
    output_policy: OutputPolicy | None = None
    max_output_bytes: int | None = None
    summary_builder: Callable[[BaseModel], str] | None = None
    query_limits: QueryLimits | None = None

    def __post_init__(self) -> None:
        if not callable(self.function):
            raise ValueError("ExposedMCPTool.function must be callable")
        if not isinstance(self.required_scopes, tuple):
            raise ValueError("ExposedMCPTool.required_scopes must be a tuple of strings")
        normalized_scopes = tuple(
            _check_non_empty_text(scope, "required_scope", max_length=255) for scope in self.required_scopes
        )
        if len(set(normalized_scopes)) != len(normalized_scopes):
            raise ValueError("ExposedMCPTool.required_scopes contains duplicates")
        object.__setattr__(self, "required_scopes", normalized_scopes)
        if self.authorize is not None and not callable(self.authorize):
            raise ValueError("ExposedMCPTool.authorize must be callable")
        if self.output_policy is not None:
            apply = getattr(self.output_policy, "apply", None)
            if not callable(apply) or iscoroutinefunction(apply):
                raise ValueError("ExposedMCPTool.output_policy.apply must be a synchronous callable")
        if self.max_output_bytes is not None and (type(self.max_output_bytes) is not int or self.max_output_bytes <= 0):
            raise ValueError("ExposedMCPTool.max_output_bytes must be a positive integer")
        if self.summary_builder is not None and (
            not callable(self.summary_builder) or iscoroutinefunction(self.summary_builder)
        ):
            raise ValueError("ExposedMCPTool.summary_builder must be a synchronous callable")
        if self.query_limits is not None and not isinstance(self.query_limits, QueryLimits):
            raise ValueError("ExposedMCPTool.query_limits must be a QueryLimits")


@dataclass(slots=True)
class _MCPAccessBinding:
    context: MCPAccessContext
    active: bool = True


_mcp_access_context: ContextVar[_MCPAccessBinding | None] = ContextVar(
    "mcp_access_context",
    default=None,
)


@contextmanager
def mcp_access_context(context: MCPAccessContext) -> Iterator[MCPAccessContext]:
    """Bind an active inbound MCPAccessContext and revoke it immediately on exit."""
    if not isinstance(context, MCPAccessContext):
        raise ValueError("context must be an MCPAccessContext")
    binding = _MCPAccessBinding(context=context, active=True)
    token = _mcp_access_context.set(binding)
    try:
        yield context
    finally:
        binding.active = False
        _mcp_access_context.reset(token)


def current_mcp_access_context() -> MCPAccessContext | None:
    """Return the active inbound MCPAccessContext, or None outside an active /mcp call."""
    binding = _mcp_access_context.get()
    if binding is None or not binding.active:
        return None
    return binding.context


__all__ = [
    "ExposedMCPTool",
    "MCPAccessContext",
    "MCPAccessDecision",
    "MCPDelegationVerifier",
    "MCPPrincipal",
    "MCPReceiptProvider",
    "OperationConflictError",
    "OperationReceipt",
    "OperationReceiptResult",
    "OutputContext",
    "OutputPolicy",
    "SubjectKind",
    "current_mcp_access_context",
    "mcp_access_context",
]
