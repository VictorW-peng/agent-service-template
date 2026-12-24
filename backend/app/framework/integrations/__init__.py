"""Framework system-integration runtime layer."""
from .blocking import BlockingExecutor
from .context import (
    IntegrationCallContext,
    app_resources_context,
    current_integration_context,
    current_resource,
    current_resources,
    integration_call_context,
)
from .errors import (
    CapabilityDisabledError,
    CapabilityNotReadyError,
    CapabilityStartupError,
    CapabilityUnavailableError,
    DependencyError,
    DependencyErrorCode,
    PublicErrorCode,
    UpstreamExecutionState,
)
from .http import HttpClient
from .policy import ExecutionPolicy, load_execution_policy, resolve_shutdown_timeout
from .resources import (
    AppResources,
    CapabilityStatus,
    ManagedClient,
    ResourceRegistry,
    validate_resource_name,
)
from .runner import CallRunner, ExecutionSupervisor, execution_budget

__all__ = [
    "AppResources",
    "BlockingExecutor",
    "CallRunner",
    "CapabilityDisabledError",
    "CapabilityNotReadyError",
    "CapabilityStartupError",
    "CapabilityStatus",
    "CapabilityUnavailableError",
    "DependencyError",
    "DependencyErrorCode",
    "ExecutionPolicy",
    "ExecutionSupervisor",
    "HttpClient",
    "IntegrationCallContext",
    "ManagedClient",
    "PublicErrorCode",
    "ResourceRegistry",
    "UpstreamExecutionState",
    "app_resources_context",
    "current_integration_context",
    "current_resource",
    "current_resources",
    "execution_budget",
    "integration_call_context",
    "load_execution_policy",
    "resolve_shutdown_timeout",
    "validate_resource_name",
]
