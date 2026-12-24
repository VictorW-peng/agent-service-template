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
    BusinessError,
    CapabilityDisabledError,
    CapabilityNotReadyError,
    CapabilityStartupError,
    CapabilityUnavailableError,
    DependencyError,
    DependencyErrorCode,
    IntegrationFailure,
    PublicErrorCode,
    UpstreamExecutionState,
    classify_integration_error,
)
from .http import HttpClient
from .policy import ExecutionPolicy, load_execution_policy, resolve_shutdown_timeout
from .query import QueryLimits, QueryPage, QueryWindow
from .resources import (
    AppResources,
    CapabilityStatus,
    ManagedClient,
    ResourceRegistry,
    validate_resource_name,
)
from .results import (
    ListResult,
    PageInfo,
    ResultMeta,
    ResultSource,
    TruncationReason,
    build_result_meta,
)
from .runner import CallRunner, ExecutionSupervisor, execution_budget, pause_execution_budget

__all__ = [
    "AppResources",
    "BlockingExecutor",
    "BusinessError",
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
    "IntegrationFailure",
    "ListResult",
    "ManagedClient",
    "PageInfo",
    "PublicErrorCode",
    "QueryLimits",
    "QueryPage",
    "QueryWindow",
    "ResourceRegistry",
    "ResultMeta",
    "ResultSource",
    "TruncationReason",
    "UpstreamExecutionState",
    "app_resources_context",
    "build_result_meta",
    "classify_integration_error",
    "current_integration_context",
    "current_resource",
    "current_resources",
    "execution_budget",
    "integration_call_context",
    "load_execution_policy",
    "pause_execution_budget",
    "resolve_shutdown_timeout",
    "validate_resource_name",
]
