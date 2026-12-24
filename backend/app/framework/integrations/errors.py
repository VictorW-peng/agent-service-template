"""System integration error types and upstream execution states."""
from enum import StrEnum

from ..runtime.errors import valid_public_text

MAX_PUBLIC_MESSAGE_LENGTH = 300
DEFAULT_CAPABILITY_UNAVAILABLE_MESSAGE = "依赖暂不可用，无法完成本次操作。"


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
    ACCESS_DENIED = "ACCESS_DENIED"
    INVALID_ARGUMENTS = "INVALID_ARGUMENTS"
    LIMIT_EXCEEDED = "LIMIT_EXCEEDED"
    CONCURRENCY_EXCEEDED = "CONCURRENCY_EXCEEDED"
    DEPENDENCY_TIMEOUT = "DEPENDENCY_TIMEOUT"
    DEPENDENCY_UNAVAILABLE = "DEPENDENCY_UNAVAILABLE"
    DEPENDENCY_REJECTED = "DEPENDENCY_REJECTED"
    DEPENDENCY_INVALID_RESPONSE = "DEPENDENCY_INVALID_RESPONSE"
    BUSINESS_ERROR = "BUSINESS_ERROR"
    CONFIRMATION_REQUIRED = "CONFIRMATION_REQUIRED"
    CONFIRMATION_INVALID = "CONFIRMATION_INVALID"
    OPERATION_NOT_EXECUTED = "OPERATION_NOT_EXECUTED"
    RATE_LIMITED = "RATE_LIMITED"
    SERVICE_UNAVAILABLE = "SERVICE_UNAVAILABLE"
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
