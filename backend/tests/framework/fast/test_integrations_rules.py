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
    assert resolve_shutdown_timeout({"AGENT_SHUTDOWN_TIMEOUT_SECONDS": "1"}) == 1.0
    assert resolve_shutdown_timeout({"AGENT_SHUTDOWN_TIMEOUT_SECONDS": "1.5"}) == 1.5
    assert resolve_shutdown_timeout({"AGENT_SHUTDOWN_TIMEOUT_SECONDS": " 60 "}) == 60.0

    for bad in ("0", "0.5", "0.999", "-1", "60.01", "61", "nan", "inf", "-inf", "1_0", "True", "１０", "secret-val"):
        with pytest.raises(ValueError) as exc_info:
            resolve_shutdown_timeout({"AGENT_SHUTDOWN_TIMEOUT_SECONDS": bad})
        msg = str(exc_info.value)
        assert msg.startswith("AGENT_SHUTDOWN_TIMEOUT_SECONDS ")
        if bad not in {"0", "1"}:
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


def test_public_error_codes_complete_15_values():
    assert {code.value for code in PublicErrorCode} == {
        "UNAUTHENTICATED",
        "ACCESS_DENIED",
        "INVALID_ARGUMENT",
        "CONFIRMATION_REQUIRED",
        "CONFIRMATION_INVALID",
        "OPERATION_CONFLICT",
        "LIMIT_EXCEEDED",
        "CONCURRENCY_EXCEEDED",
        "DEPENDENCY_TIMEOUT",
        "DEPENDENCY_UNAVAILABLE",
        "DEPENDENCY_REJECTED",
        "DEPENDENCY_INVALID_RESPONSE",
        "OUTPUT_TOO_LARGE",
        "BUSINESS_ERROR",
        "INTERNAL_ERROR",
    }


def test_business_error_validates_code_message_and_state():
    from app.framework.integrations.errors import BusinessError

    err = BusinessError(
        business_code="EQUIPMENT_LOCKED_01",
        public_message="  设备已锁定，无法继续派单。  ",
        execution_state=UpstreamExecutionState.REJECTED,
    )
    assert err.business_code == "EQUIPMENT_LOCKED_01"
    assert err.public_message == "设备已锁定，无法继续派单。"
    assert err.execution_state is UpstreamExecutionState.REJECTED
    assert str(err) == "设备已锁定，无法继续派单。"

    # Must be keyword-only
    with pytest.raises(TypeError):
        BusinessError("EQUIPMENT_LOCKED", "msg", UpstreamExecutionState.REJECTED)  # type: ignore[misc]

    # Boundary lengths: 2 chars and 64 chars are valid
    assert BusinessError(
        business_code="AB",
        public_message="a" * 300,
        execution_state=UpstreamExecutionState.NOT_SENT,
    ).business_code == "AB"
    assert BusinessError(
        business_code="A" + "B" * 63,
        public_message="ok",
        execution_state=UpstreamExecutionState.COMPLETED,
    ).business_code == "A" + "B" * 63

    # Invalid business_code
    for bad_code in ("", "A", "aB", "1A", "_AB", "AB-CD", "AB.CD", "A" + "B" * 64, 123):
        with pytest.raises(ValueError):
            BusinessError(
                business_code=bad_code,  # type: ignore[arg-type]
                public_message="ok",
                execution_state=UpstreamExecutionState.REJECTED,
            )

    # Invalid public_message
    for bad_msg in ("", "   ", "bad\x00msg", "a" * 301):
        with pytest.raises(ValueError):
            BusinessError(
                business_code="VALID_CODE",
                public_message=bad_msg,
                execution_state=UpstreamExecutionState.REJECTED,
            )

    # Invalid execution_state
    with pytest.raises(ValueError):
        BusinessError(
            business_code="VALID_CODE",
            public_message="ok",
            execution_state="rejected",  # type: ignore[arg-type]
        )


def test_classify_integration_error_maps_all_dependency_business_and_capability_errors():
    from app.framework.integrations.errors import (
        BusinessError,
        IntegrationFailure,
        classify_integration_error,
    )

    assert classify_integration_error(ValueError("raw internal secret")) is None
    assert classify_integration_error(RuntimeError("boom")) is None

    dependency_cases = [
        (
            DependencyErrorCode.QUERY_SCOPE_DENIED,
            UpstreamExecutionState.NOT_SENT,
            PublicErrorCode.ACCESS_DENIED,
            "denied",
            "access_denied",
            "denied",
        ),
        (
            DependencyErrorCode.QUERY_LIMIT_EXCEEDED,
            UpstreamExecutionState.NOT_SENT,
            PublicErrorCode.LIMIT_EXCEEDED,
            "failed",
            "limit_exceeded",
            "failed",
        ),
        (
            DependencyErrorCode.RESPONSE_TOO_LARGE,
            UpstreamExecutionState.UNKNOWN,
            PublicErrorCode.LIMIT_EXCEEDED,
            "unknown",
            "limit_exceeded",
            "failed",
        ),
        (
            DependencyErrorCode.CONCURRENCY_EXCEEDED,
            UpstreamExecutionState.NOT_SENT,
            PublicErrorCode.CONCURRENCY_EXCEEDED,
            "failed",
            "concurrency_exceeded",
            "failed",
        ),
        (
            DependencyErrorCode.DEPENDENCY_TIMEOUT,
            UpstreamExecutionState.NOT_SENT,
            PublicErrorCode.DEPENDENCY_TIMEOUT,
            "timeout",
            "dependency_timeout",
            "timeout",
        ),
        (
            DependencyErrorCode.DEPENDENCY_TIMEOUT,
            UpstreamExecutionState.UNKNOWN,
            PublicErrorCode.DEPENDENCY_TIMEOUT,
            "timeout",
            "dependency_timeout",
            "timeout",
        ),
        (
            DependencyErrorCode.DEPENDENCY_UNAVAILABLE,
            UpstreamExecutionState.UNKNOWN,
            PublicErrorCode.DEPENDENCY_UNAVAILABLE,
            "unknown",
            "dependency_unavailable",
            "failed",
        ),
        (
            DependencyErrorCode.DEPENDENCY_CONNECTION_FAILED,
            UpstreamExecutionState.NOT_SENT,
            PublicErrorCode.DEPENDENCY_UNAVAILABLE,
            "failed",
            "dependency_unavailable",
            "failed",
        ),
        (
            DependencyErrorCode.DEPENDENCY_REJECTED,
            UpstreamExecutionState.REJECTED,
            PublicErrorCode.DEPENDENCY_REJECTED,
            "failed",
            "dependency_rejected",
            "failed",
        ),
        (
            DependencyErrorCode.DEPENDENCY_INVALID_RESPONSE,
            UpstreamExecutionState.UNKNOWN,
            PublicErrorCode.DEPENDENCY_INVALID_RESPONSE,
            "unknown",
            "dependency_invalid_response",
            "failed",
        ),
    ]
    for dep_code, state, pub_code, audit_status, audit_reason, direct_kind in dependency_cases:
        failure = classify_integration_error(DependencyError(dep_code, state, "上游返回异常"))
        assert isinstance(failure, IntegrationFailure)
        assert failure.public_code is pub_code
        assert failure.audit_status == audit_status
        assert failure.audit_reason == audit_reason
        assert failure.direct_kind == direct_kind
        assert failure.upstream_state is state
        if state is UpstreamExecutionState.UNKNOWN:
            assert "执行结果未知，请勿自动重试。" in failure.public_message
        else:
            assert failure.public_message == "上游返回异常"
            assert "请勿自动重试" not in failure.public_message

    # Unknown message already containing warning should not duplicate it
    already_warned = classify_integration_error(
        DependencyError(
            DependencyErrorCode.DEPENDENCY_TIMEOUT,
            UpstreamExecutionState.UNKNOWN,
            "超时。执行结果未知，请勿自动重试。",
        )
    )
    assert already_warned is not None
    assert already_warned.public_message.count("执行结果未知，请勿自动重试。") == 1

    # BusinessError mapping (rejected vs unknown)
    biz_rejected = classify_integration_error(
        BusinessError(
            business_code="ORDER_CLOSED",
            public_message="工单已关闭，无法派发。",
            execution_state=UpstreamExecutionState.REJECTED,
        )
    )
    assert biz_rejected == IntegrationFailure(
        public_code=PublicErrorCode.BUSINESS_ERROR,
        audit_status="failed",
        audit_reason="business_error",
        direct_kind="failed",
        upstream_state=UpstreamExecutionState.REJECTED,
        public_message="工单已关闭，无法派发。",
        business_code="ORDER_CLOSED",
    )

    biz_unknown = classify_integration_error(
        BusinessError(
            business_code="ORDER_STATE_UNCERTAIN",
            public_message="工单提交中断",
            execution_state=UpstreamExecutionState.UNKNOWN,
        )
    )
    assert biz_unknown is not None
    assert biz_unknown.public_code is PublicErrorCode.BUSINESS_ERROR
    assert biz_unknown.audit_status == "unknown"
    assert biz_unknown.audit_reason == "business_error"
    assert biz_unknown.direct_kind == "failed"
    assert biz_unknown.upstream_state is UpstreamExecutionState.UNKNOWN
    assert biz_unknown.public_message == "工单提交中断。执行结果未知，请勿自动重试。"

    # CapabilityUnavailableError subclasses always use fixed generic message and never leak resource name
    for cls in (
        CapabilityUnavailableError,
        CapabilityDisabledError,
        CapabilityNotReadyError,
        CapabilityStartupError,
    ):
        err = cls("secret.mes.pool", public_message="custom secret.mes.pool leak")
        mapped = classify_integration_error(err)
        assert mapped == IntegrationFailure(
            public_code=PublicErrorCode.DEPENDENCY_UNAVAILABLE,
            audit_status="failed",
            audit_reason="capability_unavailable",
            direct_kind="failed",
            upstream_state=UpstreamExecutionState.NOT_SENT,
            public_message="依赖暂不可用，无法完成本次操作。",
        )
        assert "secret.mes.pool" not in mapped.public_message


def test_public_error_code_matches_mcp_transport_contract():
    from app.framework.integrations.errors import PublicErrorCode
    from app.framework.tools.mcp_transport import _ERROR_CODES

    assert len(PublicErrorCode) == 15
    assert {code.value for code in PublicErrorCode} == set(_ERROR_CODES)
    assert PublicErrorCode.UNAUTHENTICATED.value == "UNAUTHENTICATED"
    assert PublicErrorCode.INVALID_ARGUMENT.value == "INVALID_ARGUMENT"
    assert PublicErrorCode.OPERATION_CONFLICT.value == "OPERATION_CONFLICT"
    assert PublicErrorCode.OUTPUT_TOO_LARGE.value == "OUTPUT_TOO_LARGE"


def test_query_limits_validation_and_validate_requested():
    from app.framework.integrations.query import QueryLimits

    limits = QueryLimits()
    assert limits.max_rows == 100
    assert limits.overflow_mode == "truncate"
    assert limits.validate_requested(1) == 1
    assert limits.validate_requested(100) == 100

    with pytest.raises(DependencyError) as exc_info:
        limits.validate_requested(101)
    assert exc_info.value.code is DependencyErrorCode.QUERY_LIMIT_EXCEEDED
    assert exc_info.value.execution_state is UpstreamExecutionState.NOT_SENT

    for bad_req in (0, -5, True, False, 1.5, "10"):
        with pytest.raises(ValueError):
            limits.validate_requested(bad_req)  # type: ignore[arg-type]

    for bad_max in (0, -1, 1001, True, 10.0, "10"):
        with pytest.raises(ValueError):
            QueryLimits(max_rows=bad_max)  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        QueryLimits(max_rows=10, overflow_mode="drop")  # type: ignore[arg-type]


def test_query_limits_select_and_apply_truncate_and_reject():
    from app.framework.integrations.query import QueryLimits, QueryWindow

    trunc = QueryLimits(max_rows=3, overflow_mode="truncate")
    exact = trunc.select(["a", "b", "c"], has_more=False, total=3)
    assert exact == QueryWindow(items=("a", "b", "c"), truncated=False, total=3)

    # Alias apply behaves identically
    sliced = trunc.apply(["a", "b", "c", "d"], has_more=False, total=4)
    assert sliced == QueryWindow(items=("a", "b", "c"), truncated=True, total=4)

    partial = trunc.select(["a", "b"], has_more=True)
    assert partial == QueryWindow(items=("a", "b"), truncated=True, total=None)

    reject = QueryLimits(max_rows=3, overflow_mode="reject")
    assert reject.select(["a", "b", "c"], has_more=False) == QueryWindow(
        items=("a", "b", "c"), truncated=False, total=None
    )
    for items, has_more in ((["a", "b", "c", "d"], False), (["a", "b"], True), (["a", "b", "c"], True)):
        with pytest.raises(DependencyError) as exc_info:
            reject.select(items, has_more=has_more)
        assert exc_info.value.code is DependencyErrorCode.QUERY_LIMIT_EXCEEDED
        assert exc_info.value.execution_state is not UpstreamExecutionState.UNKNOWN

    # Invalid has_more or contradictory total -> DEPENDENCY_INVALID_RESPONSE / UNKNOWN
    for bad_has_more in (None, 0, 1, "false", []):
        with pytest.raises(DependencyError) as exc_info:
            trunc.select(["a"], has_more=bad_has_more)  # type: ignore[arg-type]
        assert exc_info.value.code is DependencyErrorCode.DEPENDENCY_INVALID_RESPONSE
        assert exc_info.value.execution_state is UpstreamExecutionState.UNKNOWN

    for items, has_more, total in (
        (["a", "b"], False, 1),
        (["a", "b"], False, 3),
        (["a", "b"], True, 2),
        (["a"], False, True),
        (["a"], False, -1),
    ):
        with pytest.raises(DependencyError) as exc_info:
            trunc.select(items, has_more=has_more, total=total)  # type: ignore[arg-type]
        assert exc_info.value.code is DependencyErrorCode.DEPENDENCY_INVALID_RESPONSE
        assert exc_info.value.execution_state is UpstreamExecutionState.UNKNOWN


def test_query_limits_collect_pagination_and_integrity_checks():
    import asyncio
    from app.framework.integrations.query import QueryLimits, QueryPage, QueryWindow

    async def run():
        # 1. Full multi-page collection
        pages = {
            None: QueryPage(items=[1, 2], has_more=True, next_cursor="c1", total=5),
            "c1": QueryPage(items=[3, 4], has_more=True, next_cursor="c2", total=5),
            "c2": QueryPage(items=[5], has_more=False, next_cursor=None, total=5),
        }
        seen_cursors: list[str | None] = []

        async def fetch_full(cursor: str | None) -> QueryPage[int]:
            seen_cursors.append(cursor)
            return pages[cursor]

        window = await QueryLimits(max_rows=10, overflow_mode="reject").collect(fetch_full)
        assert window == QueryWindow(items=(1, 2, 3, 4, 5), truncated=False, total=5)
        assert seen_cursors == [None, "c1", "c2"]

        # 2. Truncate mode stops at exact boundary without extra fetch
        calls = 0

        async def fetch_exact_boundary(cursor: str | None) -> QueryPage[int]:
            nonlocal calls
            calls += 1
            if cursor is None:
                return QueryPage(items=[1, 2], has_more=True, next_cursor="c1", total=6)
            return QueryPage(items=[3, 4], has_more=True, next_cursor="c2", total=6)

        truncated = await QueryLimits(max_rows=4, overflow_mode="truncate").collect(fetch_exact_boundary)
        assert truncated == QueryWindow(items=(1, 2, 3, 4), truncated=True, total=6)
        assert calls == 2

        # 3. Truncate mode slices overflowing page
        overflow_trunc = await QueryLimits(max_rows=3, overflow_mode="truncate").collect(fetch_exact_boundary)
        assert overflow_trunc == QueryWindow(items=(1, 2, 3), truncated=True, total=6)

        # 4. Reject mode rejects exact boundary with has_more=True and overflowing page
        for limit_rows in (3, 4):
            with pytest.raises(DependencyError) as exc_info:
                await QueryLimits(max_rows=limit_rows, overflow_mode="reject").collect(fetch_exact_boundary)
            assert exc_info.value.code is DependencyErrorCode.QUERY_LIMIT_EXCEEDED
            assert exc_info.value.execution_state is not UpstreamExecutionState.UNKNOWN

        # 5. All invalid response shapes -> DEPENDENCY_INVALID_RESPONSE / UNKNOWN
        invalid_fetchers = [
            # non-bool has_more
            lambda c: QueryPage(items=[1], has_more="yes", next_cursor="c1"),  # type: ignore[arg-type]
            # missing cursor when has_more=True
            lambda c: QueryPage(items=[1], has_more=True, next_cursor=None),
            # blank cursor when has_more=True
            lambda c: QueryPage(items=[1], has_more=True, next_cursor="   "),
            # empty page claiming has_more=True
            lambda c: QueryPage(items=[], has_more=True, next_cursor="c1"),
            # repeated cursor
            lambda c: QueryPage(items=[1], has_more=True, next_cursor="loop"),
            # conflicting total across pages
            lambda c: (
                QueryPage(items=[1], has_more=True, next_cursor="c1", total=3)
                if c is None
                else QueryPage(items=[2], has_more=False, total=2)
            ),
            # total < len
            lambda c: QueryPage(items=[1, 2, 3], has_more=False, total=2),
            # has_more=False with total > len
            lambda c: QueryPage(items=[1, 2], has_more=False, total=5),
            # has_more=True with total == len
            lambda c: QueryPage(items=[1, 2], has_more=True, next_cursor="c1", total=2),
            # string items
            lambda c: QueryPage(items="abc", has_more=False),  # type: ignore[arg-type]
        ]
        for fetcher in invalid_fetchers:
            with pytest.raises(DependencyError) as exc_info:
                await QueryLimits(max_rows=10, overflow_mode="truncate").collect(fetcher)
            assert exc_info.value.code is DependencyErrorCode.DEPENDENCY_INVALID_RESPONSE
            assert exc_info.value.execution_state is UpstreamExecutionState.UNKNOWN

    asyncio.run(run())


def test_result_meta_and_build_result_meta_invariants():
    import contextvars
    from datetime import UTC, datetime, timedelta, timezone
    from pydantic import ValidationError

    from app.framework.integrations.context import integration_call_context
    from app.framework.integrations.results import ResultMeta, ResultSource, build_result_meta

    # Outside active context -> RuntimeError
    with pytest.raises(RuntimeError):
        build_result_meta(sources=[ResultSource(code="MES", name="制造执行系统")], data_time=None)

    tz8 = timezone(timedelta(hours=8))
    data_ts = datetime(2026, 6, 1, 10, 30, 0, tzinfo=tz8)

    copied: contextvars.Context | None = None
    with integration_call_context(run_id="r1", invocation_id="i1", request_id="req-meta-1") as ctx:
        meta = build_result_meta(
            sources=[ResultSource(code="MES", name="制造执行系统")],
            data_time=data_ts,
            source_ref="line-A",
        )
        assert meta.request_id == ctx.request_id == "req-meta-1"
        assert meta.data_time == data_ts
        assert meta.generated_at.tzinfo == UTC
        assert meta.source_ref == "line-A"

        meta_null_time = build_result_meta(
            sources=[ResultSource(code="FDC", name="故障检测")],
            data_time=None,
        )
        assert meta_null_time.data_time is None
        assert meta_null_time.generated_at.tzinfo == UTC
        copied = contextvars.copy_context()

    # Revoked context in copied subtask -> RuntimeError
    assert copied is not None
    with pytest.raises(RuntimeError):
        copied.run(
            build_result_meta,
            sources=[ResultSource(code="MES", name="制造执行系统")],
            data_time=None,
        )

    # Reject empty sources, naive datetimes, blank source_ref, and extra fields
    with pytest.raises(ValidationError):
        ResultMeta(sources=[], data_time=None, generated_at=datetime.now(UTC), request_id="req-1")
    with pytest.raises(ValidationError):
        ResultMeta(
            sources=[ResultSource(code="MES", name="MES")],
            data_time=datetime(2026, 6, 1, 10, 0, 0),  # naive
            generated_at=datetime.now(UTC),
            request_id="req-1",
        )
    with pytest.raises(ValidationError):
        ResultMeta(
            sources=[ResultSource(code="MES", name="MES")],
            data_time=None,
            generated_at=datetime(2026, 6, 1, 10, 0, 0),  # naive
            request_id="req-1",
        )
    with pytest.raises(ValidationError):
        ResultMeta(
            sources=[ResultSource(code="MES", name="MES")],
            data_time=None,
            generated_at=datetime.now(UTC),
            request_id="req-1",
            source_ref="   ",
        )
    with pytest.raises(ValidationError):
        ResultMeta(
            sources=[ResultSource(code="MES", name="MES")],
            data_time=None,
            generated_at=datetime.now(UTC),
            request_id="req-1",
            extra_field="nope",  # type: ignore[call-arg]
        )
    with pytest.raises(ValidationError):
        ResultSource(code="MES", name="MES", extra="nope")  # type: ignore[call-arg]


def test_list_result_and_page_info_invariants():
    from datetime import UTC, datetime
    from pydantic import BaseModel, ValidationError

    from app.framework.integrations.results import (
        ListResult,
        PageInfo,
        ResultMeta,
        ResultSource,
        TruncationReason,
    )

    class Item(BaseModel):
        id: str

    meta = ResultMeta(
        sources=[ResultSource(code="MES", name="MES")],
        data_time=None,
        generated_at=datetime.now(UTC),
        request_id="req-list-1",
    )

    assert {r.value for r in TruncationReason} == {"row_limit", "size_limit", "pagination"}

    # Authorized empty full list
    empty = ListResult[Item](items=[], count=0, total=0, truncated=False, result_meta=meta)
    assert empty.count == 0 and empty.total == 0 and empty.truncation_reason is None
    assert empty.result_meta == meta and empty.page_info is None

    # Full non-empty list + JSON round-trip
    full = ListResult[Item](items=[Item(id="1"), Item(id="2")], count=2, total=2, truncated=False, result_meta=meta)
    restored = ListResult[Item].model_validate_json(full.model_dump_json())
    assert restored == full
    assert "result_meta" in full.model_dump(mode="json")

    # Truncated by row_limit (unknown total & known total > count)
    t1 = ListResult[Item](
        items=[Item(id="1")],
        count=1,
        total=None,
        truncated=True,
        truncation_reason=TruncationReason.ROW_LIMIT,
        result_meta=meta,
    )
    assert t1.truncation_reason is TruncationReason.ROW_LIMIT

    t2 = ListResult[Item](
        items=[Item(id="1")],
        count=1,
        total=5,
        truncated=True,
        truncation_reason=TruncationReason.SIZE_LIMIT,
        result_meta=meta,
    )
    assert t2.total == 5

    # Truncated by pagination
    paged = ListResult[Item](
        items=[Item(id="1")],
        count=1,
        total=1,
        truncated=True,
        truncation_reason=TruncationReason.PAGINATION,
        page_info=PageInfo(has_next=True, next_cursor="c2"),
        result_meta=meta,
    )
    assert paged.page_info == PageInfo(has_next=True, next_cursor="c2")

    # Invalid PageInfo
    with pytest.raises(ValidationError):
        PageInfo(has_next=False, next_cursor="c2")
    with pytest.raises(ValidationError):
        PageInfo(has_next=True, next_cursor="   ")
    with pytest.raises(ValidationError):
        PageInfo(has_next=True, extra="nope")  # type: ignore[call-arg]

    # Invalid ListResult cases
    invalid_kwargs = [
        # count != len(items)
        dict(items=[Item(id="1")], count=2, total=2, truncated=False, result_meta=meta),
        # full list missing total
        dict(items=[Item(id="1")], count=1, total=None, truncated=False, result_meta=meta),
        # full list total != count
        dict(items=[Item(id="1")], count=1, total=2, truncated=False, result_meta=meta),
        # full list with truncation_reason
        dict(items=[Item(id="1")], count=1, total=1, truncated=False, truncation_reason=TruncationReason.ROW_LIMIT, result_meta=meta),
        # full list with page_info.has_next=True
        dict(items=[Item(id="1")], count=1, total=1, truncated=False, page_info=PageInfo(has_next=True, next_cursor="c1"), result_meta=meta),
        # truncated without reason
        dict(items=[Item(id="1")], count=1, total=5, truncated=True, truncation_reason=None, result_meta=meta),
        # non-pagination truncation with total == count
        dict(items=[Item(id="1")], count=1, total=1, truncated=True, truncation_reason=TruncationReason.ROW_LIMIT, result_meta=meta),
        # non-pagination truncation with total == count (size_limit)
        dict(items=[Item(id="1")], count=1, total=1, truncated=True, truncation_reason=TruncationReason.SIZE_LIMIT, result_meta=meta),
        # pagination truncation with total < count
        dict(items=[Item(id="1"), Item(id="2")], count=2, total=1, truncated=True, truncation_reason=TruncationReason.PAGINATION, result_meta=meta),
        # extra field forbidden (including legacy meta/page names)
        dict(items=[], count=0, total=0, truncated=False, result_meta=meta, unexpected=1),
        dict(items=[], count=0, total=0, truncated=False, meta=meta),
    ]
    for kwargs in invalid_kwargs:
        with pytest.raises(ValidationError):
            ListResult[Item](**kwargs)  # type: ignore[arg-type]


def test_public_extensions_export_query_results_and_business_error():
    import app.extensions as ext
    import app.framework.integrations as integ

    public_names = {
        "QueryLimits",
        "QueryPage",
        "QueryWindow",
        "ResultSource",
        "ResultMeta",
        "build_result_meta",
        "PageInfo",
        "TruncationReason",
        "ListResult",
        "BusinessError",
    }
    assert public_names <= set(ext.__all__)
    assert public_names <= set(integ.__all__)
    assert {"IntegrationFailure", "classify_integration_error"} <= set(integ.__all__)
    for name in public_names:
        assert getattr(ext, name) is getattr(integ, name)


def test_direct_tool_resource_declaration_and_direct_call_error_compatibility():
    from app.extensions import DirectCallError, ReadOnly, direct_tool

    # Backward compatible DirectCallError(kind)
    legacy = DirectCallError("denied")
    assert legacy.kind == "denied"
    assert str(legacy) == "工具不可用。"
    assert legacy.code is None
    assert legacy.execution_state is None
    with pytest.raises(KeyError):
        DirectCallError("unknown_kind")

    # Extended DirectCallError(kind, message, code=..., execution_state=...)
    extended = DirectCallError(
        "failed",
        "业务规则拒绝。",
        code="BUSINESS_ERROR",
        execution_state="rejected",
    )
    assert extended.kind == "failed"
    assert str(extended) == "业务规则拒绝。"
    assert extended.code == "BUSINESS_ERROR"
    assert extended.execution_state == "rejected"

    # @direct_tool(resource=...) validation
    with pytest.raises(ValueError):
        direct_tool(http=lambda: None, resource="mes.http")
    with pytest.raises(ValueError):
        direct_tool(resource="Invalid-Name")

    @direct_tool(resource="mes.http", operation=ReadOnly(), public_result=str)
    async def fetch(client, /, item: str):
        return item

    assert fetch.__direct_tool__.resource == "mes.http"
    assert fetch.__direct_tool__.http is None


def test_query_limits_collect_supports_one_arg_two_arg_and_optional_limit_callbacks():
    import asyncio
    from app.framework.integrations.query import QueryLimits, QueryPage, QueryWindow

    async def run():
        all_items = [1, 2, 3, 4, 5]

        # 1. Single-argument callback: fetch(cursor)
        seen_one: list[str | None] = []

        def fetch_one(cursor: str | None) -> QueryPage[int]:
            seen_one.append(cursor)
            offset = int(cursor) if cursor else 0
            chunk = all_items[offset : offset + 2]
            next_offset = offset + len(chunk)
            has_more = next_offset < len(all_items)
            return QueryPage(items=chunk, has_more=has_more, next_cursor=str(next_offset) if has_more else None, total=5)

        w1 = await QueryLimits(max_rows=5).collect(fetch_one)
        assert w1 == QueryWindow(items=(1, 2, 3, 4, 5), truncated=False, total=5)
        assert seen_one == [None, "2", "4"]

        # 2. Required two-argument callback: fetch(cursor, limit)
        seen_two_req: list[tuple[str | None, int]] = []

        async def fetch_two_required(cursor: str | None, limit: int) -> QueryPage[int]:
            seen_two_req.append((cursor, limit))
            offset = int(cursor) if cursor else 0
            chunk = all_items[offset : offset + min(2, limit)]
            next_offset = offset + len(chunk)
            has_more = next_offset < len(all_items)
            return QueryPage(items=chunk, has_more=has_more, next_cursor=str(next_offset) if has_more else None, total=5)

        w2 = await QueryLimits(max_rows=3, overflow_mode="truncate").collect(fetch_two_required)
        assert w2 == QueryWindow(items=(1, 2, 3), truncated=True, total=5)
        assert seen_two_req == [(None, 3), ("2", 1)]

        # 3. Optional-default two-argument callback: fetch(cursor, limit=20)
        seen_two_opt: list[tuple[str | None, int]] = []

        async def fetch_two_optional(cursor: str | None, limit: int = 20) -> QueryPage[int]:
            seen_two_opt.append((cursor, limit))
            offset = int(cursor) if cursor else 0
            chunk = all_items[offset : offset + min(2, limit)]
            next_offset = offset + len(chunk)
            has_more = next_offset < len(all_items)
            return QueryPage(items=chunk, has_more=has_more, next_cursor=str(next_offset) if has_more else None, total=5)

        w3 = await QueryLimits(max_rows=3, overflow_mode="truncate").collect(fetch_two_optional)
        assert w3 == QueryWindow(items=(1, 2, 3), truncated=True, total=5)
        assert seen_two_opt == [(None, 3), ("2", 1)]

    asyncio.run(run())


def test_unknown_error_message_deduplicates_trailing_unknown_phrase_and_respects_length_cap():
    from app.framework.integrations.errors import (
        DependencyError,
        DependencyErrorCode,
        UpstreamExecutionState,
        classify_integration_error,
    )

    err = DependencyError(
        DependencyErrorCode.DEPENDENCY_TIMEOUT,
        UpstreamExecutionState.UNKNOWN,
        "上游 HTTP 请求超时，执行结果未知。",
    )
    failure = classify_integration_error(err)
    assert failure is not None
    assert failure.public_message == "上游 HTTP 请求超时，执行结果未知，请勿自动重试。"
    assert failure.public_message.count("执行结果未知") == 1

    long_err = DependencyError(
        DependencyErrorCode.DEPENDENCY_TIMEOUT,
        UpstreamExecutionState.UNKNOWN,
        "长消息" * 100,
    )
    long_failure = classify_integration_error(long_err)
    assert long_failure is not None
    assert len(long_failure.public_message) <= 300
    assert long_failure.public_message.endswith("执行结果未知，请勿自动重试。")






