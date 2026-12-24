import pytest

from app.framework.integrations.errors import (
    CapabilityDisabledError,
    CapabilityNotReadyError,
    CapabilityStartupError,
    CapabilityUnavailableError,
    DependencyError,
    DependencyErrorCode,
    PublicErrorCode,
    UpstreamExecutionState,
)


def test_upstream_execution_state_and_error_codes_match_contract():
    assert {state.value for state in UpstreamExecutionState} == {
        "not_sent", "rejected", "completed", "unknown",
    }
    assert {code.value for code in DependencyErrorCode} == {
        "QUERY_SCOPE_DENIED",
        "QUERY_LIMIT_EXCEEDED",
        "RESPONSE_TOO_LARGE",
        "CONCURRENCY_EXCEEDED",
        "DEPENDENCY_TIMEOUT",
        "DEPENDENCY_UNAVAILABLE",
        "DEPENDENCY_CONNECTION_FAILED",
        "DEPENDENCY_REJECTED",
        "DEPENDENCY_INVALID_RESPONSE",
    }
    assert {
        "ACCESS_DENIED",
        "LIMIT_EXCEEDED",
        "CONCURRENCY_EXCEEDED",
        "DEPENDENCY_TIMEOUT",
        "DEPENDENCY_UNAVAILABLE",
        "DEPENDENCY_REJECTED",
        "DEPENDENCY_INVALID_RESPONSE",
        "BUSINESS_ERROR",
    } <= {code.value for code in PublicErrorCode}


def test_dependency_error_validates_inputs():
    error = DependencyError(
        DependencyErrorCode.DEPENDENCY_TIMEOUT,
        UpstreamExecutionState.UNKNOWN,
        "  上游系统响应超时。  ",
    )
    assert error.code is DependencyErrorCode.DEPENDENCY_TIMEOUT
    assert error.execution_state is UpstreamExecutionState.UNKNOWN
    assert error.public_message == "上游系统响应超时。"
    assert str(error) == "上游系统响应超时。"

    with pytest.raises(ValueError):
        DependencyError("DEPENDENCY_TIMEOUT", UpstreamExecutionState.NOT_SENT, "msg")  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        DependencyError(DependencyErrorCode.DEPENDENCY_TIMEOUT, "not_sent", "msg")  # type: ignore[arg-type]
    for bad_msg in ("", "   ", "bad\x00msg", "a" * 301):
        with pytest.raises(ValueError):
            DependencyError(DependencyErrorCode.DEPENDENCY_TIMEOUT, UpstreamExecutionState.NOT_SENT, bad_msg)


@pytest.mark.parametrize("cls", [
    CapabilityUnavailableError,
    CapabilityDisabledError,
    CapabilityNotReadyError,
    CapabilityStartupError,
])
def test_capability_errors_are_not_sent_and_never_leak_resource_name(cls):
    secret_name = "mes.secret_dsn_123"
    err = cls(secret_name)
    assert isinstance(err, CapabilityUnavailableError)
    assert isinstance(err, RuntimeError)
    assert err.execution_state is UpstreamExecutionState.NOT_SENT
    assert err.public_message == "依赖暂不可用，无法完成本次操作。"
    assert secret_name not in str(err)
    assert secret_name not in repr(err)
    assert secret_name not in err.public_message


def test_integration_env_keys_present_in_whitelist_and_example():
    from app.framework.config import paths
    from app.framework.config.environment import CONFIG_KEYS, read_example

    expected_defaults = {
        "AGENT_SHUTDOWN_TIMEOUT_SECONDS": "10",
        "AGENT_INTEGRATION_TIMEOUT_SECONDS": "10",
        "AGENT_INTEGRATION_HTTP_CONNECT_TIMEOUT_SECONDS": "3",
        "AGENT_INTEGRATION_HTTP_READ_TIMEOUT_SECONDS": "8",
        "AGENT_INTEGRATION_HTTP_MAX_CONCURRENCY": "20",
        "AGENT_INTEGRATION_ASYNC_MAX_CONCURRENCY": "20",
        "AGENT_INTEGRATION_BLOCKING_MAX_WORKERS": "4",
        "AGENT_INTEGRATION_QUEUE_MAX_SIZE": "20",
        "AGENT_INTEGRATION_QUEUE_TIMEOUT_MS": "500",
        "AGENT_INTEGRATION_QUERY_MAX_ROWS": "100",
        "AGENT_INTEGRATION_HTTP_MAX_RESPONSE_BYTES": "2097152",
    }
    assert expected_defaults.keys() <= CONFIG_KEYS
    example = read_example(paths.ROOT)
    for key, value in expected_defaults.items():
        assert example[key] == value


def test_resolve_shutdown_timeout_validates_bounds_without_echoing_input():
    from app.framework.config.environment import resolve_shutdown_timeout
    from app.framework.integrations.policy import resolve_shutdown_timeout as reexported

    assert reexported is resolve_shutdown_timeout
    assert resolve_shutdown_timeout({}) == 10.0
    assert resolve_shutdown_timeout({"AGENT_SHUTDOWN_TIMEOUT_SECONDS": "   "}) == 10.0
    assert resolve_shutdown_timeout({"AGENT_SHUTDOWN_TIMEOUT_SECONDS": "0.5"}) == 0.5
    assert resolve_shutdown_timeout({"AGENT_SHUTDOWN_TIMEOUT_SECONDS": " 60 "}) == 60.0

    for bad in ("0", "-1", "60.01", "61", "nan", "inf", "-inf", "1_0", "True", "１０", "secret-val"):
        with pytest.raises(ValueError) as exc_info:
            resolve_shutdown_timeout({"AGENT_SHUTDOWN_TIMEOUT_SECONDS": bad})
        msg = str(exc_info.value)
        assert msg.startswith("AGENT_SHUTDOWN_TIMEOUT_SECONDS ")
        if bad not in {"0"}:
            assert bad not in msg


def test_execution_policy_defaults_immutability_and_with_overrides():
    from dataclasses import FrozenInstanceError
    from app.framework.integrations.policy import ExecutionPolicy

    policy = ExecutionPolicy()
    assert policy.timeout_seconds == 10.0
    assert policy.http_connect_timeout_seconds == 3.0
    assert policy.http_read_timeout_seconds == 8.0
    assert policy.http_max_concurrency == 20
    assert policy.async_max_concurrency == 20
    assert policy.blocking_max_workers == 4
    assert policy.queue_max_size == 20
    assert policy.queue_timeout_ms == 500
    assert policy.query_max_rows == 100
    assert policy.http_max_response_bytes == 2_097_152

    with pytest.raises(FrozenInstanceError):
        policy.timeout_seconds = 5.0  # type: ignore[misc]

    marker = object()
    attached = policy.with_supervisor(marker)
    derived = attached.with_overrides(
        timeout_seconds=15,
        http_connect_timeout_seconds=None,
        http_max_concurrency=50,
        queue_max_size=0,
        queue_timeout_ms=0,
        query_max_rows=1000,
        http_max_response_bytes=10_485_760,
    )
    assert derived.timeout_seconds == 15.0
    assert derived.http_connect_timeout_seconds == 3.0
    assert derived.http_max_concurrency == 50
    assert derived.queue_max_size == 0
    assert derived.queue_timeout_ms == 0
    assert derived.query_max_rows == 1000
    assert derived.http_max_response_bytes == 10_485_760
    assert derived._supervisor is marker


@pytest.mark.parametrize("overrides", [
    {"unknown_field": 1},
    {"_supervisor": object()},
    {"timeout_seconds": True},
    {"timeout_seconds": False},
    {"timeout_seconds": 0},
    {"timeout_seconds": -1.0},
    {"timeout_seconds": 60.1},
    {"timeout_seconds": float("nan")},
    {"timeout_seconds": float("inf")},
    {"http_connect_timeout_seconds": 61.0},
    {"http_read_timeout_seconds": 0.0},
    {"http_max_concurrency": True},
    {"http_max_concurrency": 0},
    {"http_max_concurrency": 101},
    {"http_max_concurrency": 10.0},
    {"async_max_concurrency": 0},
    {"async_max_concurrency": 101},
    {"blocking_max_workers": 0},
    {"blocking_max_workers": 33},
    {"blocking_max_workers": True},
    {"queue_max_size": -1},
    {"queue_max_size": False},
    {"queue_max_size": 1.0},
    {"queue_timeout_ms": -1},
    {"queue_timeout_ms": True},
    {"query_max_rows": 0},
    {"query_max_rows": 1001},
    {"http_max_response_bytes": 0},
    {"http_max_response_bytes": 10_485_761},
])
def test_execution_policy_with_overrides_rejects_invalid_values(overrides):
    from app.framework.integrations.policy import ExecutionPolicy

    policy = ExecutionPolicy()
    with pytest.raises(ValueError):
        policy.with_overrides(**overrides)


def test_load_execution_policy_parses_valid_and_rejects_invalid_env_values():
    from app.framework.integrations.policy import ExecutionPolicy, load_execution_policy

    assert load_execution_policy({}) == ExecutionPolicy()
    loaded = load_execution_policy({
        "AGENT_INTEGRATION_TIMEOUT_SECONDS": "60",
        "AGENT_INTEGRATION_HTTP_CONNECT_TIMEOUT_SECONDS": "1.5",
        "AGENT_INTEGRATION_HTTP_READ_TIMEOUT_SECONDS": "12.5",
        "AGENT_INTEGRATION_HTTP_MAX_CONCURRENCY": "100",
        "AGENT_INTEGRATION_ASYNC_MAX_CONCURRENCY": "1",
        "AGENT_INTEGRATION_BLOCKING_MAX_WORKERS": "32",
        "AGENT_INTEGRATION_QUEUE_MAX_SIZE": "0",
        "AGENT_INTEGRATION_QUEUE_TIMEOUT_MS": "0",
        "AGENT_INTEGRATION_QUERY_MAX_ROWS": "1000",
        "AGENT_INTEGRATION_HTTP_MAX_RESPONSE_BYTES": "10485760",
    })
    assert loaded == ExecutionPolicy(
        timeout_seconds=60.0,
        http_connect_timeout_seconds=1.5,
        http_read_timeout_seconds=12.5,
        http_max_concurrency=100,
        async_max_concurrency=1,
        blocking_max_workers=32,
        queue_max_size=0,
        queue_timeout_ms=0,
        query_max_rows=1000,
        http_max_response_bytes=10_485_760,
    )

    bad_cases = [
        ("AGENT_INTEGRATION_TIMEOUT_SECONDS", "61"),
        ("AGENT_INTEGRATION_TIMEOUT_SECONDS", "nan"),
        ("AGENT_INTEGRATION_TIMEOUT_SECONDS", "1_0"),
        ("AGENT_INTEGRATION_HTTP_CONNECT_TIMEOUT_SECONDS", "0"),
        ("AGENT_INTEGRATION_HTTP_READ_TIMEOUT_SECONDS", "secret-bad"),
        ("AGENT_INTEGRATION_HTTP_MAX_CONCURRENCY", "101"),
        ("AGENT_INTEGRATION_HTTP_MAX_CONCURRENCY", "10.0"),
        ("AGENT_INTEGRATION_ASYNC_MAX_CONCURRENCY", "0"),
        ("AGENT_INTEGRATION_BLOCKING_MAX_WORKERS", "33"),
        ("AGENT_INTEGRATION_QUEUE_MAX_SIZE", "-1"),
        ("AGENT_INTEGRATION_QUEUE_TIMEOUT_MS", "True"),
        ("AGENT_INTEGRATION_QUERY_MAX_ROWS", "1001"),
        ("AGENT_INTEGRATION_HTTP_MAX_RESPONSE_BYTES", "10485761"),
        ("AGENT_INTEGRATION_HTTP_MAX_RESPONSE_BYTES", "1_024"),
    ]
    for key, bad in bad_cases:
        with pytest.raises(ValueError) as exc_info:
            load_execution_policy({key: bad})
        msg = str(exc_info.value)
        assert msg.startswith(f"{key} ")
        if bad not in {"0"}:
            assert bad not in msg


def test_integration_call_context_nesting_and_revocation_in_copied_context():
    import contextvars
    from app.framework.integrations.context import (
        IntegrationCallContext,
        current_integration_context,
        integration_call_context,
    )

    assert current_integration_context() is None

    copied: contextvars.Context | None = None
    with integration_call_context(run_id="r1", invocation_id="i1", operation_id="op1") as outer:
        assert isinstance(outer, IntegrationCallContext)
        assert outer.active is True
        assert outer.run_id == "r1"
        assert outer.invocation_id == "i1"
        assert outer.operation_id == "op1"
        assert len(outer.request_id) == 32
        assert current_integration_context() is outer

        with integration_call_context(run_id="r2", invocation_id="i2", request_id="req-custom") as inner:
            assert current_integration_context() is inner
            assert inner.request_id == "req-custom"
            assert inner.active is True
            copied = contextvars.copy_context()

        assert inner.active is False
        assert current_integration_context() is outer
        assert outer.active is True

    assert outer.active is False
    assert current_integration_context() is None
    assert copied is not None
    leaked = copied.run(current_integration_context)
    assert leaked is not None
    assert leaked.active is False


def test_resource_name_validation_rules():
    from app.framework.integrations.resources import validate_resource_name

    for valid in ("mes", "mes.http", "fdc_1.client_v2.read", "a" * 64):
        assert validate_resource_name(valid) == valid

    for invalid in (
        "",
        " ",
        "Mes",
        "1mes",
        "_mes",
        "mes.",
        ".mes",
        "mes..http",
        "mes-http",
        "mes/http",
        "a" * 65,
        123,
    ):
        with pytest.raises(ValueError):
            validate_resource_name(invalid)  # type: ignore[arg-type]


