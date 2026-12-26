"""System integration error types, upstream execution states, and error classification."""
from __future__ import annotations

import re
from dataclasses import dataclass
from enum import StrEnum
from typing import Literal

from ..runtime.errors import valid_public_text

MAX_PUBLIC_MESSAGE_LENGTH = 300
DEFAULT_CAPABILITY_UNAVAILABLE_MESSAGE = "依赖暂不可用，无法完成本次操作。"
UNKNOWN_RETRY_WARNING = "执行结果未知，请勿自动重试。"
BUSINESS_CODE_RE = re.compile(r"^[A-Z][A-Z0-9_]{1,63}$")


class UpstreamExecutionState(StrEnum):
    NOT_SENT = "not_sent"
    REJECTED = "rejected"
    COMPLETED = "completed"
    UNKNOWN = "unknown"


class DependencyErrorCode(StrEnum):
    QUERY_SCOPE_DENIED = "QUERY_SCOPE_DENIED"
    QUERY_LIMIT_EXCEEDED = "QUERY_LIMIT_EXCEEDED"
    RESPONSE_TOO_LARGE = "RESPONSE_TOO_LARGE"
    CONCURRENCY_EXCEEDED = "CONCURRENCY_EXCEEDED"
    DEPENDENCY_TIMEOUT = "DEPENDENCY_TIMEOUT"
    DEPENDENCY_UNAVAILABLE = "DEPENDENCY_UNAVAILABLE"
    DEPENDENCY_CONNECTION_FAILED = "DEPENDENCY_CONNECTION_FAILED"
    DEPENDENCY_REJECTED = "DEPENDENCY_REJECTED"
    DEPENDENCY_INVALID_RESPONSE = "DEPENDENCY_INVALID_RESPONSE"


class PublicErrorCode(StrEnum):
    UNAUTHENTICATED = "UNAUTHENTICATED"
    ACCESS_DENIED = "ACCESS_DENIED"
    INVALID_ARGUMENT = "INVALID_ARGUMENT"
    CONFIRMATION_REQUIRED = "CONFIRMATION_REQUIRED"
    CONFIRMATION_INVALID = "CONFIRMATION_INVALID"
    OPERATION_CONFLICT = "OPERATION_CONFLICT"
    LIMIT_EXCEEDED = "LIMIT_EXCEEDED"
    CONCURRENCY_EXCEEDED = "CONCURRENCY_EXCEEDED"
    DEPENDENCY_TIMEOUT = "DEPENDENCY_TIMEOUT"
    DEPENDENCY_UNAVAILABLE = "DEPENDENCY_UNAVAILABLE"
    DEPENDENCY_REJECTED = "DEPENDENCY_REJECTED"
    DEPENDENCY_INVALID_RESPONSE = "DEPENDENCY_INVALID_RESPONSE"
    OUTPUT_TOO_LARGE = "OUTPUT_TOO_LARGE"
    BUSINESS_ERROR = "BUSINESS_ERROR"
    INTERNAL_ERROR = "INTERNAL_ERROR"


def _validate_public_message(message: str) -> str:
    if not valid_public_text(message):
        raise ValueError("public_message must be a non-empty valid text string")
    cleaned = message.strip()
    if len(cleaned) > MAX_PUBLIC_MESSAGE_LENGTH:
        raise ValueError(f"public_message must be at most {MAX_PUBLIC_MESSAGE_LENGTH} characters")
    return cleaned


class DependencyError(Exception):
    """Structured error raised by an integration adapter when an external dependency fails."""

    def __init__(
        self,
        code: DependencyErrorCode,
        execution_state: UpstreamExecutionState,
        public_message: str,
    ):
        if not isinstance(code, DependencyErrorCode):
            raise ValueError("code must be a DependencyErrorCode")
        if not isinstance(execution_state, UpstreamExecutionState):
            raise ValueError("execution_state must be an UpstreamExecutionState")
        cleaned = _validate_public_message(public_message)
        self.code = code
        self.execution_state = execution_state
        self.public_message = cleaned
        super().__init__(cleaned)


class CapabilityUnavailableError(RuntimeError):
    """Raised when a managed external resource cannot be acquired before dispatch."""

    execution_state: UpstreamExecutionState = UpstreamExecutionState.NOT_SENT

    def __init__(self, name: str = "", *, public_message: str | None = None):
        self.name = name if isinstance(name, str) else ""
        self.execution_state = UpstreamExecutionState.NOT_SENT
        cleaned = (
            DEFAULT_CAPABILITY_UNAVAILABLE_MESSAGE
            if public_message is None
            else _validate_public_message(public_message)
        )
        self.public_message = cleaned
        # Never embed the resource name or underlying cause into exception args.
        super().__init__(cleaned)


class CapabilityDisabledError(CapabilityUnavailableError):
    """Raised when a managed external resource is explicitly disabled."""


class CapabilityNotReadyError(CapabilityUnavailableError):
    """Raised when a managed external resource is not started, closing, or unavailable."""


class CapabilityStartupError(CapabilityUnavailableError):
    """Raised when a managed external resource failed to start."""


class BusinessError(Exception):
    """Structured business-rule failure with audited code, safe message, and upstream state."""

    def __init__(
        self,
        *,
        business_code: str,
        public_message: str,
        execution_state: UpstreamExecutionState,
    ):
        if type(business_code) is not str or not BUSINESS_CODE_RE.fullmatch(business_code):
            raise ValueError("business_code must match ^[A-Z][A-Z0-9_]{1,63}$")
        if not isinstance(execution_state, UpstreamExecutionState):
            raise ValueError("execution_state must be an UpstreamExecutionState")
        cleaned = _validate_public_message(public_message)
        self.business_code = business_code
        self.public_message = cleaned
        self.execution_state = execution_state
        super().__init__(cleaned)


@dataclass(frozen=True, slots=True)
class IntegrationFailure:
    """Normalized failure projection shared by in-process tools, audit, and future MCP exposure."""

    public_code: PublicErrorCode
    audit_status: Literal["denied", "failed", "timeout", "unknown"]
    audit_reason: str
    direct_kind: Literal["denied", "timeout", "failed"]
    upstream_state: UpstreamExecutionState
    public_message: str
    business_code: str | None = None


_DEPENDENCY_ERROR_MAP: dict[
    DependencyErrorCode,
    tuple[PublicErrorCode, str, Literal["denied", "timeout", "failed"]],
] = {
    DependencyErrorCode.QUERY_SCOPE_DENIED: (
        PublicErrorCode.ACCESS_DENIED,
        "access_denied",
        "denied",
    ),
    DependencyErrorCode.QUERY_LIMIT_EXCEEDED: (
        PublicErrorCode.LIMIT_EXCEEDED,
        "limit_exceeded",
        "failed",
    ),
    DependencyErrorCode.RESPONSE_TOO_LARGE: (
        PublicErrorCode.LIMIT_EXCEEDED,
        "limit_exceeded",
        "failed",
    ),
    DependencyErrorCode.CONCURRENCY_EXCEEDED: (
        PublicErrorCode.CONCURRENCY_EXCEEDED,
        "concurrency_exceeded",
        "failed",
    ),
    DependencyErrorCode.DEPENDENCY_TIMEOUT: (
        PublicErrorCode.DEPENDENCY_TIMEOUT,
        "dependency_timeout",
        "timeout",
    ),
    DependencyErrorCode.DEPENDENCY_UNAVAILABLE: (
        PublicErrorCode.DEPENDENCY_UNAVAILABLE,
        "dependency_unavailable",
        "failed",
    ),
    DependencyErrorCode.DEPENDENCY_CONNECTION_FAILED: (
        PublicErrorCode.DEPENDENCY_UNAVAILABLE,
        "dependency_unavailable",
        "failed",
    ),
    DependencyErrorCode.DEPENDENCY_REJECTED: (
        PublicErrorCode.DEPENDENCY_REJECTED,
        "dependency_rejected",
        "failed",
    ),
    DependencyErrorCode.DEPENDENCY_INVALID_RESPONSE: (
        PublicErrorCode.DEPENDENCY_INVALID_RESPONSE,
        "dependency_invalid_response",
        "failed",
    ),
}


def _format_public_message(message: str, execution_state: UpstreamExecutionState) -> str:
    if execution_state is not UpstreamExecutionState.UNKNOWN:
        return message
    if UNKNOWN_RETRY_WARNING in message:
        return message[:MAX_PUBLIC_MESSAGE_LENGTH]
    base = message
    for suffix in ("，执行结果未知。", "。执行结果未知。", "，执行结果未知", "。执行结果未知", "执行结果未知。", "执行结果未知"):
        if base.endswith(suffix):
            trimmed = base[: -len(suffix)].rstrip()
            if trimmed:
                base = f"{trimmed}，" if suffix.startswith("，") else f"{trimmed}。"
            else:
                base = ""
            break
    if not base:
        return UNKNOWN_RETRY_WARNING[:MAX_PUBLIC_MESSAGE_LENGTH]
    sep = "" if base.endswith(("。", "！", "？", "，", ".", "!", "?", ",")) else "。"
    budget = MAX_PUBLIC_MESSAGE_LENGTH - len(sep) - len(UNKNOWN_RETRY_WARNING)
    if budget <= 0:
        return UNKNOWN_RETRY_WARNING[:MAX_PUBLIC_MESSAGE_LENGTH]
    if len(base) > budget:
        base = base[:budget].rstrip()
        sep = "" if base.endswith(("。", "！", "？", "，", ".", "!", "?", ",")) else "。"
        if len(base) + len(sep) + len(UNKNOWN_RETRY_WARNING) > MAX_PUBLIC_MESSAGE_LENGTH:
            base = base[: MAX_PUBLIC_MESSAGE_LENGTH - len(sep) - len(UNKNOWN_RETRY_WARNING)]
    return f"{base}{sep}{UNKNOWN_RETRY_WARNING}"


def classify_integration_error(exc: BaseException) -> IntegrationFailure | None:
    """Classify structured integration exceptions into a single normalized failure contract."""
    if isinstance(exc, CapabilityUnavailableError):
        return IntegrationFailure(
            public_code=PublicErrorCode.DEPENDENCY_UNAVAILABLE,
            audit_status="failed",
            audit_reason="capability_unavailable",
            direct_kind="failed",
            upstream_state=UpstreamExecutionState.NOT_SENT,
            public_message=DEFAULT_CAPABILITY_UNAVAILABLE_MESSAGE,
        )
    if isinstance(exc, BusinessError):
        state = exc.execution_state
        audit_status: Literal["denied", "failed", "timeout", "unknown"] = (
            "unknown" if state is UpstreamExecutionState.UNKNOWN else "failed"
        )
        return IntegrationFailure(
            public_code=PublicErrorCode.BUSINESS_ERROR,
            audit_status=audit_status,
            audit_reason="business_error",
            direct_kind="failed",
            upstream_state=state,
            public_message=_format_public_message(exc.public_message, state),
            business_code=exc.business_code,
        )
    if isinstance(exc, DependencyError):
        public_code, audit_reason, direct_kind = _DEPENDENCY_ERROR_MAP[exc.code]
        state = exc.execution_state
        if direct_kind == "denied":
            dep_audit_status: Literal["denied", "failed", "timeout", "unknown"] = "denied"
        elif direct_kind == "timeout":
            dep_audit_status = "timeout"
        elif state is UpstreamExecutionState.UNKNOWN:
            dep_audit_status = "unknown"
        else:
            dep_audit_status = "failed"
        return IntegrationFailure(
            public_code=public_code,
            audit_status=dep_audit_status,
            audit_reason=audit_reason,
            direct_kind=direct_kind,
            upstream_state=state,
            public_message=_format_public_message(exc.public_message, state),
        )
    return None

