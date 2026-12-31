"""Fast unit tests for embedded MCP service declarations, config, precheck, and store port."""
from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta, timezone

import pytest
from pydantic import BaseModel, ConfigDict, ValidationError

from app.extensions import ListResult, ResultMeta


def test_public_extensions_export_embedded_mcp_declarations_and_business_app_fields():
    import app.extensions as ext

    expected = (
        "SubjectKind",
        "MCPPrincipal",
        "MCPAccessContext",
        "MCPAccessDecision",
        "OperationConflictError",
        "OperationReceipt",
        "OperationReceiptResult",
        "MCPDelegationVerifier",
        "MCPReceiptProvider",
        "OutputContext",
        "OutputPolicy",
        "ExposedMCPTool",
        "current_mcp_access_context",
    )
    for name in expected:
        assert name in ext.__all__
        assert hasattr(ext, name)

    from app.business import application

    assert application.exposed_mcp_tools == ()
    assert application.mcp_delegation_verifier is None
    assert application.mcp_receipt_provider is None


def test_mcp_access_context_freezes_nested_arguments_and_revokes_on_exit():
    from app.extensions import (
        MCPAccessContext,
        MCPPrincipal,
        SubjectKind,
        current_mcp_access_context,
    )
    from app.framework.mcp_service.declarations import mcp_access_context

    principal = MCPPrincipal(
        subject_kind=SubjectKind.USER,
        subject_id="emp-01",
        application_id="caller-app",
        scopes=frozenset({"alarm.read"}),
    )
    raw_args = {"filters": {"sites": ["fab1", "fab2"], "tags": {"urgent"}}}
    ctx = MCPAccessContext(
        principal=principal,
        tool_name="list_alarms",
        arguments=raw_args,
        request_id="req-123",
        operation_id="op-1",
        args_digest="sha256:" + "a" * 64,
    )

    # Mutating original dict does not affect frozen context.
    raw_args["filters"]["sites"].append("fab3")
    assert ctx.arguments["filters"]["sites"] == ("fab1", "fab2")
    assert ctx.arguments["filters"]["tags"] == frozenset({"urgent"})
    with pytest.raises(TypeError):
        ctx.arguments["new_key"] = 1  # type: ignore[index]
    with pytest.raises(TypeError):
        ctx.arguments["filters"]["sites"] = ()  # type: ignore[index]

    assert current_mcp_access_context() is None
    with mcp_access_context(ctx) as active:
        assert active is ctx
        assert current_mcp_access_context() is ctx
    assert current_mcp_access_context() is None


def test_mcp_access_context_revokes_for_leaked_child_task():
    from app.extensions import MCPAccessContext, MCPPrincipal, SubjectKind, current_mcp_access_context
    from app.framework.mcp_service.declarations import mcp_access_context

    async def scenario():
        principal = MCPPrincipal(
            subject_kind=SubjectKind.USER,
            subject_id="emp-01",
            application_id="caller-app",
            scopes=frozenset(),
        )
        ctx = MCPAccessContext(
            principal=principal,
            tool_name="list_alarms",
            arguments={},
            request_id="req-leak",
        )
        gate = asyncio.Event()
        seen_after_exit = []

        async def leaked():
            await gate.wait()
            seen_after_exit.append(current_mcp_access_context())

        with mcp_access_context(ctx):
            task = asyncio.create_task(leaked())
            await asyncio.sleep(0)
        gate.set()
        await task
        assert seen_after_exit == [None]

    asyncio.run(scenario())


def test_operation_receipt_and_result_enforce_strict_invariants():
    from app.extensions import (
        OperationConflictError,
        OperationReceipt,
        OperationReceiptResult,
        ResultMeta,
        ResultSource,
        UpstreamExecutionState,
    )

    now = datetime(2026, 12, 25, 10, 0, tzinfo=timezone(timedelta(hours=8)))
    receipt = OperationReceipt(
        operation_id="op-1",
        execution_state=UpstreamExecutionState.COMPLETED,
        recorded_at=now,
        public_message="acknowledged",
        business_reference="ALM-100",
    )
    assert receipt.recorded_at.tzinfo is not None

    # Naive datetime rejected.
    with pytest.raises(ValidationError):
        OperationReceipt(
            operation_id="op-1",
            execution_state=UpstreamExecutionState.COMPLETED,
            recorded_at=datetime(2026, 12, 25, 10, 0),
        )

    # Extra field rejected.
    with pytest.raises(ValidationError):
        OperationReceipt(
            operation_id="op-1",
            execution_state=UpstreamExecutionState.COMPLETED,
            recorded_at=now,
            extra_field="nope",  # type: ignore[call-arg]
        )

    meta = ResultMeta(
        sources=[ResultSource(code="mes", name="MES")],
        data_time=now,
        generated_at=now,
        request_id="req-1",
    )
    found_result = OperationReceiptResult(found=True, receipt=receipt, result_meta=meta)
    assert found_result.found is True
    assert found_result.receipt is not None

    missing_result = OperationReceiptResult(found=False, receipt=None, result_meta=meta)
    assert missing_result.found is False

    with pytest.raises(ValidationError):
        OperationReceiptResult(found=True, receipt=None, result_meta=meta)
    with pytest.raises(ValidationError):
        OperationReceiptResult(found=False, receipt=receipt, result_meta=meta)

    err = OperationConflictError("fingerprint mismatch")
    assert isinstance(err, Exception)


def test_exposed_mcp_tool_and_decision_validation():
    from app.extensions import (
        ExposedMCPTool,
        MCPAccessDecision,
        OutputContext,
        QueryLimits,
    )

    def sample_tool() -> BaseModel:
        raise NotImplementedError

    class NarrowPolicy:
        def apply(self, result: BaseModel, context: OutputContext) -> BaseModel:
            return result

    wrapped = ExposedMCPTool(
        sample_tool,
        required_scopes=("alarm.read",),
        output_policy=NarrowPolicy(),
        max_output_bytes=4096,
        summary_builder=lambda result: "summary",
        query_limits=QueryLimits(max_rows=50),
    )
    assert wrapped.function is sample_tool
    assert wrapped.required_scopes == ("alarm.read",)
    assert wrapped.max_output_bytes == 4096

    decision = MCPAccessDecision(allowed=True, result_scope={"plant": "P1"})
    assert decision.allowed is True
    assert decision.result_scope == {"plant": "P1"}
    with pytest.raises(TypeError):
        decision.result_scope["plant"] = "P2"  # type: ignore[index]

    with pytest.raises(ValueError):
        ExposedMCPTool(sample_tool, max_output_bytes=0)
    with pytest.raises(ValueError):
        ExposedMCPTool(sample_tool, required_scopes=("",))
    with pytest.raises(ValueError):
        MCPAccessDecision(allowed="yes")  # type: ignore[arg-type]


def test_memory_mcp_store_atomic_jti_replay_and_expiration_and_audit():
    from app.framework.mcp_service.store import InboundAuditRecord, MemoryMCPStore

    async def scenario():
        store = MemoryMCPStore()
        t0 = datetime(2026, 12, 25, 12, 0, tzinfo=UTC)
        exp1 = t0 + timedelta(seconds=60)
        exp2 = t0 + timedelta(seconds=120)

        assert await store.consume_confirmation_jti(
            issuer="iss-a", audience="svc-b", jti="jti-1", expires_at=exp1, now=t0
        ) is True
        # Replay within window fails.
        assert await store.consume_confirmation_jti(
            issuer="iss-a", audience="svc-b", jti="jti-1", expires_at=exp1, now=t0 + timedelta(seconds=10)
        ) is False
        # Distinct issuer/audience/jti succeeds.
        assert await store.consume_confirmation_jti(
            issuer="iss-a", audience="svc-b", jti="jti-2", expires_at=exp2, now=t0 + timedelta(seconds=10)
        ) is True
        # After exp1 passes, consuming jti-3 cleans expired jti-1 while keeping active jti-2.
        t_after = exp1 + timedelta(seconds=1)
        assert await store.consume_confirmation_jti(
            issuer="iss-a", audience="svc-b", jti="jti-3", expires_at=t_after + timedelta(seconds=60), now=t_after
        ) is True
        assert ("iss-a", "svc-b", "jti-1") not in store.jtis
        assert ("iss-a", "svc-b", "jti-2") in store.jtis
        assert ("iss-a", "svc-b", "jti-3") in store.jtis

        record = InboundAuditRecord(
            app_name="sample-agent",
            app_version="1.0.0",
            run_no="run-1",
            invocation_id="mcp:abc123",
            related_invocation_id="call-9",
            owner_kind="service",
            owner_id="svc-caller",
            service_name="caller-agent",
            service_version="1.0.0",
            tool_name="list_alarms",
            effect="read",
            confirmation_mode="direct",
            operation_id=None,
            request_id="req-1",
            authorization="allowed",
            basis="mcp_authorize",
            dispatch="dispatched",
            outcome="success",
            duration_ms=12,
            upstream_state="completed",
        )
        await store.record_inbound_audit(record)
        assert store.audits == [record]

    asyncio.run(scenario())


EXPECTED_MCP_ENV_KEYS = (
    "AGENT_MCP_SERVICE_ENABLED",
    "AGENT_MCP_SERVICE_NAME",
    "AGENT_MCP_CONTRACT_VERSION",
    "AGENT_MCP_BEARER_TOKEN",
    "AGENT_MCP_DELEGATION_SECRET",
    "AGENT_MCP_ALLOWED_ISSUERS",
    "AGENT_MCP_ALLOWED_HOSTS",
    "AGENT_MCP_ALLOWED_ORIGINS",
    "AGENT_MCP_DELEGATION_MAX_TTL_SECONDS",
    "AGENT_MCP_CONFIRMATION_MAX_TTL_SECONDS",
    "AGENT_MCP_ACCESS_CLOCK_SKEW_SECONDS",
    "AGENT_MCP_MAX_OUTPUT_BYTES",
    "AGENT_MCP_NACOS_ENABLED",
    "AGENT_MCP_NACOS_REQUIRED",
    "AGENT_MCP_NACOS_PUBLIC_HOST",
    "AGENT_MCP_NACOS_ENDPOINT_PORT",
    "AGENT_MCP_NACOS_ENDPOINT_SCHEME",
)


def test_all_17_mcp_env_keys_in_whitelist_and_env_example():
    from app.framework.config import paths
    from app.framework.config.environment import CONFIG_KEYS, read_example

    assert len(EXPECTED_MCP_ENV_KEYS) == 17
    for key in EXPECTED_MCP_ENV_KEYS:
        assert key in CONFIG_KEYS

    example = read_example(paths.ROOT)
    assert example["AGENT_MCP_SERVICE_ENABLED"] == "false"
    assert example["AGENT_MCP_BEARER_TOKEN"] == ""
    assert example["AGENT_MCP_DELEGATION_SECRET"] == ""
    assert example["AGENT_MCP_ALLOWED_ISSUERS"] == "agent-service-template"
    assert example["AGENT_MCP_DELEGATION_MAX_TTL_SECONDS"] == "300"
    assert example["AGENT_MCP_CONFIRMATION_MAX_TTL_SECONDS"] == "300"
    assert example["AGENT_MCP_ACCESS_CLOCK_SKEW_SECONDS"] == "30"
    assert example["AGENT_MCP_MAX_OUTPUT_BYTES"] == "65536"
    assert example["AGENT_MCP_NACOS_ENABLED"] == "false"
    assert example["AGENT_MCP_NACOS_REQUIRED"] == "false"
    assert example["AGENT_MCP_NACOS_ENDPOINT_SCHEME"] == "http"


def test_mcp_service_settings_disabled_by_default_and_local_loopback_defaults():
    from app.framework.mcp_service.config import load_mcp_service_settings

    disabled = load_mcp_service_settings({}, app_env="production", app_name="demo-agent", api_prefix="/api")
    assert disabled.enabled is False
    assert disabled.service_name == "demo-agent"
    assert disabled.bearer_token is None
    assert disabled.delegation_secret is None

    # Local loopback allows omitting bearer & hosts and falls back to MCP_DELEGATION_SECRET.
    secret = "s" * 32
    local = load_mcp_service_settings(
        {
            "AGENT_MCP_SERVICE_ENABLED": "true",
            "SERVER_HOST": "127.0.0.1",
            "SERVER_PORT": "15002",
            "MCP_DELEGATION_SECRET": secret,
        },
        app_env="local",
        app_name="demo-agent",
        api_prefix="/api",
    )
    assert local.enabled is True
    assert local.service_name == "demo-agent"
    assert local.bearer_token is None
    assert local.delegation_secret == secret
    assert local.allowed_issuers == ("agent-service-template",)
    assert "127.0.0.1:*" in local.allowed_hosts
    assert "localhost:*" in local.allowed_hosts
    assert "http://127.0.0.1:*" in local.allowed_origins
    assert local.nacos_endpoint_port == 15002

    # Custom verifier without confirm write tools may omit shared secret.
    custom = load_mcp_service_settings(
        {"AGENT_MCP_SERVICE_ENABLED": "true"},
        app_env="local",
        app_name="demo-agent",
        api_prefix="/api",
        has_custom_verifier=True,
        requires_confirmation_secret=False,
    )
    assert custom.delegation_secret is None

    # Custom verifier WITH confirm write tools still requires 32-char secret.
    with pytest.raises(ValueError, match=r"^AGENT_MCP_DELEGATION_SECRET\b"):
        load_mcp_service_settings(
            {"AGENT_MCP_SERVICE_ENABLED": "true"},
            app_env="local",
            app_name="demo-agent",
            api_prefix="/api",
            has_custom_verifier=True,
            requires_confirmation_secret=True,
        )


@pytest.mark.parametrize(
    ("env", "app_env", "api_prefix", "expected_key"),
    [
        ({"AGENT_MCP_SERVICE_ENABLED": "yes"}, "local", "/api", "AGENT_MCP_SERVICE_ENABLED"),
        ({"AGENT_MCP_NACOS_ENABLED": "true"}, "local", "/api", "AGENT_MCP_NACOS_ENABLED"),
        (
            {"AGENT_MCP_SERVICE_ENABLED": "true", "AGENT_MCP_DELEGATION_SECRET": "x" * 32},
            "local",
            "/mcp",
            "AGENT_API_PREFIX",
        ),
        (
            {"AGENT_MCP_SERVICE_ENABLED": "true", "AGENT_MCP_DELEGATION_SECRET": "x" * 32},
            "local",
            "/mcp/v1",
            "AGENT_API_PREFIX",
        ),
        (
            {
                "AGENT_MCP_SERVICE_ENABLED": "true",
                "SERVER_HOST": "0.0.0.0",
                "AGENT_MCP_DELEGATION_SECRET": "x" * 32,
                "AGENT_MCP_ALLOWED_HOSTS": "svc.internal:15002",
            },
            "local",
            "/api",
            "AGENT_MCP_BEARER_TOKEN",
        ),
        (
            {
                "AGENT_MCP_SERVICE_ENABLED": "true",
                "SERVER_HOST": "127.0.0.1",
                "AGENT_MCP_DELEGATION_SECRET": "x" * 32,
                "AGENT_MCP_ALLOWED_HOSTS": "svc.internal:15002",
            },
            "production",
            "/api",
            "AGENT_MCP_BEARER_TOKEN",
        ),
        (
            {
                "AGENT_MCP_SERVICE_ENABLED": "true",
                "AGENT_MCP_BEARER_TOKEN": "too-short",
                "AGENT_MCP_DELEGATION_SECRET": "x" * 32,
            },
            "local",
            "/api",
            "AGENT_MCP_BEARER_TOKEN",
        ),
        (
            {
                "AGENT_MCP_SERVICE_ENABLED": "true",
                "SERVER_HOST": "0.0.0.0",
                "AGENT_MCP_BEARER_TOKEN": "token-0123456789abcdef",
                "AGENT_MCP_DELEGATION_SECRET": "x" * 32,
            },
            "local",
            "/api",
            "AGENT_MCP_ALLOWED_HOSTS",
        ),
        (
            {
                "AGENT_MCP_SERVICE_ENABLED": "true",
                "SERVER_HOST": "127.0.0.1",
                "AGENT_MCP_BEARER_TOKEN": "token-0123456789abcdef",
                "AGENT_MCP_DELEGATION_SECRET": "x" * 32,
            },
            "production",
            "/api",
            "AGENT_MCP_ALLOWED_HOSTS",
        ),
        (
            {"AGENT_MCP_SERVICE_ENABLED": "true", "AGENT_MCP_DELEGATION_SECRET": "short-secret"},
            "local",
            "/api",
            "AGENT_MCP_DELEGATION_SECRET",
        ),
        (
            {"AGENT_MCP_SERVICE_ENABLED": "true", "MCP_DELEGATION_SECRET": "short-fallback"},
            "local",
            "/api",
            "AGENT_MCP_DELEGATION_SECRET",
        ),
        (
            {
                "AGENT_MCP_SERVICE_ENABLED": "true",
                "AGENT_MCP_DELEGATION_SECRET": "x" * 32,
                "AGENT_MCP_CONTRACT_VERSION": "latest",
            },
            "local",
            "/api",
            "AGENT_MCP_CONTRACT_VERSION",
        ),
        (
            {
                "AGENT_MCP_SERVICE_ENABLED": "true",
                "AGENT_MCP_DELEGATION_SECRET": "x" * 32,
                "AGENT_MCP_CONTRACT_VERSION": "1.x",
            },
            "local",
            "/api",
            "AGENT_MCP_CONTRACT_VERSION",
        ),
        (
            {
                "AGENT_MCP_SERVICE_ENABLED": "true",
                "AGENT_MCP_DELEGATION_SECRET": "x" * 32,
                "AGENT_MCP_DELEGATION_MAX_TTL_SECONDS": "3601",
            },
            "local",
            "/api",
            "AGENT_MCP_DELEGATION_MAX_TTL_SECONDS",
        ),
        (
            {
                "AGENT_MCP_SERVICE_ENABLED": "true",
                "AGENT_MCP_DELEGATION_SECRET": "x" * 32,
                "AGENT_MCP_CONFIRMATION_MAX_TTL_SECONDS": "0",
            },
            "local",
            "/api",
            "AGENT_MCP_CONFIRMATION_MAX_TTL_SECONDS",
        ),
        (
            {
                "AGENT_MCP_SERVICE_ENABLED": "true",
                "AGENT_MCP_DELEGATION_SECRET": "x" * 32,
                "AGENT_MCP_ACCESS_CLOCK_SKEW_SECONDS": "301",
            },
            "local",
            "/api",
            "AGENT_MCP_ACCESS_CLOCK_SKEW_SECONDS",
        ),
        (
            {
                "AGENT_MCP_SERVICE_ENABLED": "true",
                "AGENT_MCP_DELEGATION_SECRET": "x" * 32,
                "AGENT_MCP_MAX_OUTPUT_BYTES": "10485760",
            },
            "local",
            "/api",
            "AGENT_MCP_MAX_OUTPUT_BYTES",
        ),
        (
            {
                "AGENT_MCP_SERVICE_ENABLED": "true",
                "AGENT_MCP_DELEGATION_SECRET": "x" * 32,
                "AGENT_MCP_NACOS_ENABLED": "true",
                "NACOS_BASE_URL": "http://127.0.0.1:8848",
                "AGENT_MCP_NACOS_PUBLIC_HOST": "10.0.0.2",
            },
            "local",
            "/api",
            "AGENT_MCP_CONTRACT_VERSION",
        ),
        (
            {
                "AGENT_MCP_SERVICE_ENABLED": "true",
                "AGENT_MCP_DELEGATION_SECRET": "x" * 32,
                "AGENT_MCP_NACOS_ENABLED": "true",
                "NACOS_BASE_URL": "http://127.0.0.1:8848",
                "AGENT_MCP_CONTRACT_VERSION": "1.0.0",
                "AGENT_MCP_NACOS_PUBLIC_HOST": "0.0.0.0",
            },
            "local",
            "/api",
            "AGENT_MCP_NACOS_PUBLIC_HOST",
        ),
        (
            {
                "AGENT_MCP_SERVICE_ENABLED": "true",
                "AGENT_MCP_DELEGATION_SECRET": "x" * 32,
                "AGENT_MCP_NACOS_ENABLED": "true",
                "AGENT_MCP_CONTRACT_VERSION": "1.0.0",
                "AGENT_MCP_NACOS_PUBLIC_HOST": "10.0.0.2",
            },
            "local",
            "/api",
            "NACOS_BASE_URL",
        ),
        (
            {
                "AGENT_MCP_SERVICE_ENABLED": "true",
                "AGENT_MCP_DELEGATION_SECRET": "x" * 32,
                "AGENT_MCP_NACOS_ENDPOINT_SCHEME": "ftp",
            },
            "local",
            "/api",
            "AGENT_MCP_NACOS_ENDPOINT_SCHEME",
        ),
        (
            {
                "AGENT_MCP_SERVICE_ENABLED": "true",
                "AGENT_MCP_DELEGATION_SECRET": "x" * 32,
                "AGENT_MCP_NACOS_ENDPOINT_PORT": "70000",
            },
            "local",
            "/api",
            "AGENT_MCP_NACOS_ENDPOINT_PORT",
        ),
    ],
)
def test_mcp_service_settings_rejects_invalid_configurations(env, app_env, api_prefix, expected_key):
    from app.framework.mcp_service.config import load_mcp_service_settings

    with pytest.raises(ValueError) as exc_info:
        load_mcp_service_settings(env, app_env=app_env, app_name="demo-agent", api_prefix=api_prefix)
    assert str(exc_info.value).startswith(expected_key)


def test_validate_business_checks_new_mcp_fields():
    from dataclasses import replace
    from app.bootstrap import application, validate_business
    from app.extensions import ExposedMCPTool, MCPAccessDecision, ResultSource

    def valid_tool():
        return None

    class ValidVerifier:
        def verify(self, token: str):
            return None

    class ValidReceiptProvider:
        source = ResultSource(code="mes", name="MES")

        def authorize(self, context):
            return MCPAccessDecision(allowed=True)

        async def lookup(self, operation_id: str, *, principal):
            return None

    validate_business(
        replace(
            application,
            exposed_mcp_tools=(valid_tool, ExposedMCPTool(lambda: None)),
            mcp_delegation_verifier=ValidVerifier(),
            mcp_receipt_provider=ValidReceiptProvider(),
        )
    )

    with pytest.raises(ValueError, match="exposed_mcp_tools"):
        validate_business(replace(application, exposed_mcp_tools=["not-a-tuple"]))  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="exposed_mcp_tools"):
        validate_business(replace(application, exposed_mcp_tools=("not-callable",)))  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="mcp_delegation_verifier"):
        validate_business(replace(application, mcp_delegation_verifier=object()))  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="mcp_receipt_provider"):
        validate_business(replace(application, mcp_receipt_provider=object()))  # type: ignore[arg-type]


def test_check_production_preflight_for_embedded_mcp_settings(monkeypatch, tmp_path):
    from dataclasses import replace
    from app import bootstrap
    from app.framework.config import settings
    from app.framework.config.health import CheckError
    from support.access import TestAccess

    monkeypatch.setattr(settings, "APP_ENV", "production")
    monkeypatch.setattr(settings, "PROJECT", {"name": "fixture", "version": "1.2.3"})
    business = replace(bootstrap.application, access=TestAccess().policy)
    monkeypatch.setattr(bootstrap, "application", business)
    monkeypatch.setenv("AGENT_WORKSPACE_DIR", str(tmp_path))
    monkeypatch.setenv("OPENAI_API_KEY", "test-secret")
    monkeypatch.setenv("OPENAI_BASE_URL", "http://model.invalid")
    monkeypatch.setenv("OPENAI_MODEL", "fixture")
    monkeypatch.setenv("AGENT_AUTH_MODE", "required")
    monkeypatch.setenv("DATABASE_TYPE", "postgresql")
    monkeypatch.setenv("DATABASE_HOST", "db.invalid")
    monkeypatch.setenv("DATABASE_PORT", "5433")
    monkeypatch.setenv("DATABASE_NAME", "fixture")
    monkeypatch.setenv("DATABASE_SSL_MODE", "require")
    monkeypatch.setenv("DATABASE_USERNAME", "fixture")
    monkeypatch.setenv("DATABASE_PASSWORD", "test-secret")

    # Disabled by default -> passes cleanly.
    monkeypatch.setenv("AGENT_MCP_SERVICE_ENABLED", "false")
    bootstrap.check_production("fixture", "1.2.3")

    # Enabled with valid production settings -> passes cleanly.
    monkeypatch.setenv("AGENT_MCP_SERVICE_ENABLED", "true")
    monkeypatch.setenv("AGENT_MCP_BEARER_TOKEN", "prod-bearer-token-012345")
    monkeypatch.setenv("AGENT_MCP_DELEGATION_SECRET", "s" * 32)
    monkeypatch.setenv("AGENT_MCP_ALLOWED_HOSTS", "agent.internal:15002")
    bootstrap.check_production("fixture", "1.2.3")

    # Invalid cases must report invalid <CONFIG_KEY> without leaking secrets.
    for overrides, expected_key in (
        ({"AGENT_API_PREFIX": "/mcp"}, "AGENT_API_PREFIX"),
        ({"AGENT_MCP_BEARER_TOKEN": ""}, "AGENT_MCP_BEARER_TOKEN"),
        ({"AGENT_MCP_ALLOWED_HOSTS": ""}, "AGENT_MCP_ALLOWED_HOSTS"),
        ({"AGENT_MCP_DELEGATION_SECRET": "too-short-secret-value"}, "AGENT_MCP_DELEGATION_SECRET"),
        ({"AGENT_MCP_CONTRACT_VERSION": "latest"}, "AGENT_MCP_CONTRACT_VERSION"),
        ({"AGENT_MCP_MAX_OUTPUT_BYTES": "0"}, "AGENT_MCP_MAX_OUTPUT_BYTES"),
        ({"AGENT_MCP_DELEGATION_MAX_TTL_SECONDS": "0"}, "AGENT_MCP_DELEGATION_MAX_TTL_SECONDS"),
        ({"AGENT_MCP_CONFIRMATION_MAX_TTL_SECONDS": "9999"}, "AGENT_MCP_CONFIRMATION_MAX_TTL_SECONDS"),
        ({"AGENT_MCP_ACCESS_CLOCK_SKEW_SECONDS": "500"}, "AGENT_MCP_ACCESS_CLOCK_SKEW_SECONDS"),
        (
            {"AGENT_MCP_NACOS_ENABLED": "true", "NACOS_BASE_URL": "http://127.0.0.1:8848", "AGENT_MCP_NACOS_PUBLIC_HOST": "10.0.0.2"},
            "AGENT_MCP_CONTRACT_VERSION",
        ),
        (
            {"AGENT_MCP_NACOS_ENABLED": "true", "NACOS_BASE_URL": "http://127.0.0.1:8848", "AGENT_MCP_CONTRACT_VERSION": "1.0.0"},
            "AGENT_MCP_NACOS_PUBLIC_HOST",
        ),
        (
            {"AGENT_MCP_NACOS_ENABLED": "true", "AGENT_MCP_CONTRACT_VERSION": "1.0.0", "AGENT_MCP_NACOS_PUBLIC_HOST": "10.0.0.2"},
            "NACOS_BASE_URL",
        ),
    ):
        with monkeypatch.context() as mp:
            for k, v in overrides.items():
                mp.setenv(k, v)
            with pytest.raises(CheckError) as err:
                bootstrap.check_production("fixture", "1.2.3")
            assert f"invalid {expected_key}" == str(err.value)
            assert "too-short-secret-value" not in str(err.value)


def test_default_disabled_mcp_service_exposes_no_mcp_route():
    from fastapi.testclient import TestClient
    from app.bootstrap import create_app

    app = create_app()
    paths = {getattr(route, "path", None) for route in app.routes}
    assert "/mcp" not in paths
    client = TestClient(app)
    assert client.post("/mcp", json={}).status_code == 404


# ---------------------------------------------------------------------------
# Ticket 02: Credentials, Validation, Results, Compiler, Runtime Rules
# ---------------------------------------------------------------------------


def test_arguments_digest_matches_standard_signer_and_canonical_json():
    from hashlib import sha256
    from app.framework.mcp_service.credentials import arguments_digest

    # Known worked example: sorted keys, compact separators, UTF-8 without ASCII escaping.
    args_a = {"b": [1, "中文"], "a": None}
    args_b = {"a": None, "b": [1, "中文"]}
    expected = "sha256:" + sha256('{"a":null,"b":[1,"中文"]}'.encode("utf-8")).hexdigest()
    assert arguments_digest(args_a) == expected
    assert arguments_digest(args_b) == expected
    assert arguments_digest({"x": 1}) != arguments_digest({"x": "1"})
    assert arguments_digest({"x": 1}) != arguments_digest({"x": True})

    with pytest.raises(ValueError):
        arguments_digest("not-a-mapping")  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        arguments_digest({"bad": float("nan")})


def test_hs256_delegation_verifier_validates_claims_issuers_alg_ttl_and_skew():
    import base64
    import json
    import jwt
    from app.extensions import SubjectKind
    from app.framework.mcp_service.credentials import DelegationError, HS256DelegationVerifier

    secret = "k" * 32
    now = 1_700_000_000
    verifier = HS256DelegationVerifier(
        secret=secret,
        audience="equipment-agent",
        allowed_issuers=("agent-a", "agent-b"),
        max_ttl_seconds=300,
        clock_skew_seconds=30,
        clock=lambda: float(now),
    )

    def sign(claims: dict, *, key: str = secret, alg: str = "HS256") -> str:
        return jwt.encode(claims, key, algorithm=alg)

    base = {
        "typ": "delegation",
        "iss": "agent-b",
        "aud": "equipment-agent",
        "sub": "emp-07",
        "sub_type": "user",
        "app": "caller-agent",
        "scope": ["alarm.read", "status.read"],
        "iat": now - 10,
        "exp": now + 120,
    }

    principal = verifier.verify(sign(base))
    assert principal.subject_kind is SubjectKind.USER
    assert principal.subject_id == "emp-07"
    assert principal.application_id == "caller-agent"
    assert principal.scopes == frozenset({"alarm.read", "status.read"})

    # Service account & empty scope list.
    svc_claims = {**base, "sub": "svc-batch", "sub_type": "service", "scope": []}
    svc = verifier.verify(sign(svc_claims))
    assert svc.subject_kind is SubjectKind.SERVICE
    assert svc.scopes == frozenset()

    # Within clock skew (expired 20s ago, skew 30s -> allowed; expired 30s ago -> rejected).
    assert verifier.verify(sign({**base, "iat": now - 100, "exp": now - 20})).subject_id == "emp-07"
    assert verifier.verify(sign({**base, "iat": now + 25, "exp": now + 120})).subject_id == "emp-07"

    # Reject alg=none forged token.
    h = base64.urlsafe_b64encode(json.dumps({"alg": "none", "typ": "JWT"}).encode()).rstrip(b"=").decode()
    p = base64.urlsafe_b64encode(json.dumps(base).encode()).rstrip(b"=").decode()
    none_token = f"{h}.{p}."

    no_scope = {k: v for k, v in base.items() if k != "scope"}
    plural_only = {**no_scope, "scopes": ["alarm.read"]}

    bad_tokens = [
        "",
        "not.a.jwt",
        none_token,
        sign(base, key="wrong" + "k" * 28),
        sign(base, alg="HS384"),
        sign({**base, "typ": "confirmation"}),
        sign({**base, "iss": "unknown-issuer"}),
        sign({**base, "aud": "other-agent"}),
        sign({**base, "aud": ["equipment-agent"]}),
        sign({**base, "sub_type": "admin"}),
        sign({**base, "sub": "   "}),
        sign({**base, "app": ""}),
        sign(no_scope),
        sign(plural_only),
        sign({**base, "scope": "alarm.read"}),
        sign({**base, "scope": None}),
        sign({**base, "scope": ["ok", ""]}),
        sign({**base, "scope": ["alarm read"]}),
        sign({**base, "iat": float(now) - 10.5}),
        sign({**base, "exp": float(now) + 120.5}),
        sign({**base, "iat": now - 100, "exp": now - 30}),
        sign({**base, "iat": now + 31, "exp": now + 120}),
        sign({**base, "iat": now, "exp": now + 301}),
        sign({**base, "iat": now, "exp": now}),
        sign({**base, "nbf": now + 31}),
    ]
    for bad in bad_tokens:
        with pytest.raises(DelegationError):
            verifier.verify(bad)


class _RuleAlarmItem(BaseModel):
    model_config = ConfigDict(extra="forbid")
    alarm_id: str
    level: int
    detail: str | None = None


class _RuleGoodResult(BaseModel):
    model_config = ConfigDict(extra="forbid")
    item: _RuleAlarmItem
    result_meta: ResultMeta


def test_validation_strict_return_models_direct_tool_stripping_and_input_precheck():
    from typing import Any
    from pydantic import ConfigDict, Field
    from app.extensions import (
        HttpClient,
        ListResult,
        ReadOnly,
        ResultMeta,
        WriteOperation,
        direct_tool,
    )
    from app.framework.mcp_service.validation import (
        InputValidationError,
        build_tool_annotations,
        inspect_tool_contract,
        validate_and_bind_arguments,
        validate_strict_return_model,
    )

    class MissingMeta(BaseModel):
        model_config = ConfigDict(extra="forbid")
        value: str

    class OpenExtra(BaseModel):
        value: str
        result_meta: ResultMeta

    class NestedOpenExtra(BaseModel):
        value: str

    class OuterWithOpenChild(BaseModel):
        model_config = ConfigDict(extra="forbid")
        child: NestedOpenExtra
        result_meta: ResultMeta

    class WithDict(BaseModel):
        model_config = ConfigDict(extra="forbid")
        payload: dict[str, str]
        result_meta: ResultMeta

    class WithAny(BaseModel):
        model_config = ConfigDict(extra="forbid")
        payload: Any
        result_meta: ResultMeta

    class ArbitraryObj:
        pass

    class WithArbitrary(BaseModel):
        model_config = ConfigDict(extra="forbid", arbitrary_types_allowed=True)
        payload: ArbitraryObj
        result_meta: ResultMeta

    assert validate_strict_return_model(_RuleGoodResult) is _RuleGoodResult
    assert validate_strict_return_model(ListResult[_RuleAlarmItem]) is ListResult[_RuleAlarmItem]

    for bad_model in (MissingMeta, OpenExtra, OuterWithOpenChild, WithDict, WithAny, WithArbitrary, dict, str, None):
        with pytest.raises(ValueError):
            validate_strict_return_model(bad_model)

    # @direct_tool(resource=...) strips positional-only HttpClient parameter.
    @direct_tool(resource="equipment.http", operation=ReadOnly())
    async def get_alarm(
        client: HttpClient,
        /,
        alarm_id: str,
        limit: int = Field(default=10, ge=1, le=50),
        include_closed: bool = False,
        since: datetime | None = None,
    ) -> _RuleGoodResult:
        """Fetch a single equipment alarm."""
        raise NotImplementedError

    spec = inspect_tool_contract(get_alarm)
    assert spec.injected_resource == "equipment.http"
    assert "client" not in spec.input_schema["properties"]
    assert spec.input_schema["additionalProperties"] is False
    assert set(spec.input_schema["properties"]) == {"alarm_id", "limit", "include_closed", "since"}
    assert "result_meta" in spec.output_schema["properties"]

    # Legacy @direct_tool(http=factory) must be rejected.
    @direct_tool(http=lambda: None, operation=ReadOnly())
    async def legacy_tool(client, /, alarm_id: str) -> _RuleGoodResult:
        """Legacy direct tool."""
        raise NotImplementedError

    with pytest.raises(ValueError, match="resource"):
        inspect_tool_contract(legacy_tool)

    # Annotations for read vs write.
    ro_ann = build_tool_annotations(ReadOnly())
    assert ro_ann.read_only_hint is True
    assert ro_ann.destructive_hint is False
    assert ro_ann.idempotent_hint is True

    wo_confirm = build_tool_annotations(
        WriteOperation(identify=lambda ctx: None, describe=lambda ctx: None, confirmation="confirm")
    )
    assert wo_confirm.read_only_hint is False
    assert wo_confirm.destructive_hint is True

    wo_low_risk = build_tool_annotations(
        WriteOperation(identify=lambda ctx: None, confirmation="direct", low_risk=True)
    )
    assert wo_low_risk.read_only_hint is False
    assert wo_low_risk.destructive_hint is False

    # Strict pre-Pydantic raw JSON argument validation.
    bound = validate_and_bind_arguments(
        {"alarm_id": "A-1", "limit": 5, "include_closed": True, "since": "2026-12-25T10:00:00Z"},
        spec,
    )
    assert bound["alarm_id"] == "A-1"
    assert bound["limit"] == 5
    assert bound["include_closed"] is True
    assert isinstance(bound["since"], datetime)

    # Unknown top-level key rejected without echoing unknown key or secret value.
    with pytest.raises(InputValidationError) as unknown_err:
        validate_and_bind_arguments({"alarm_id": "A-1", "secret_unknown_field": "TOP_SECRET_VALUE"}, spec)
    assert "secret_unknown_field" not in str(unknown_err.value)
    assert "TOP_SECRET_VALUE" not in str(unknown_err.value)

    # Primitive type mismatches rejected before Pydantic coercion.
    for bad_args in (
        "not-an-object",
        ["list-not-object"],
        {"alarm_id": 12345},  # int for str
        {"alarm_id": "A-1", "limit": True},  # bool for int
        {"alarm_id": "A-1", "limit": "5"},  # str for int
        {"alarm_id": "A-1", "limit": 5.0},  # float for int
        {"alarm_id": "A-1", "include_closed": "true"},  # str for bool
        {"alarm_id": "A-1", "limit": 999},  # Field(le=50) constraint
        {},  # missing required alarm_id
    ):
        with pytest.raises(InputValidationError) as err:
            validate_and_bind_arguments(bad_args, spec)  # type: ignore[arg-type]
        assert "12345" not in str(err.value)
        assert "999" not in str(err.value)


def test_results_output_policy_truncation_summary_and_15_error_envelopes():
    from app.extensions import (
        ListResult,
        OutputContext,
        PageInfo,
        PublicErrorCode,
        QueryLimits,
        ResultMeta,
        ResultSource,
        TruncationReason,
        UpstreamExecutionState,
    )
    from app.framework.mcp_service.results import (
        build_error_result,
        build_success_result,
        measure_call_tool_result_bytes,
    )

    now = datetime(2026, 12, 25, 10, 0, tzinfo=UTC)
    meta = ResultMeta(
        sources=[ResultSource(code="mes", name="MES")],
        data_time=now,
        generated_at=now,
        request_id="req-res-1",
    )
    items = [_RuleAlarmItem(alarm_id=f"ALM-{i:03d}", level=i, detail="x" * 60) for i in range(1, 9)]
    non_paginated = ListResult[_RuleAlarmItem](
        items=items,
        count=len(items),
        total=len(items),
        truncated=False,
        page_info=None,
        result_meta=meta,
    )
    paginated = ListResult[_RuleAlarmItem](
        items=items,
        count=len(items),
        total=50,
        truncated=True,
        truncation_reason=TruncationReason.PAGINATION,
        page_info=PageInfo(has_next=True, next_cursor="cur-2"),
        result_meta=meta,
    )

    # 1. Valid OutputPolicy narrows optional detail field only.
    class StripDetailPolicy:
        def apply(self, result, context):
            return result.model_copy(
                update={"items": [item.model_copy(update={"detail": None}) for item in result.items]}
            )

    narrowed = build_success_result(
        non_paginated,
        expected_model=ListResult[_RuleAlarmItem],
        request_id="req-res-1",
        max_output_bytes=65536,
        output_policy=StripDetailPolicy(),
        output_context=OutputContext(tool_name="list_alarms", request_id="req-res-1"),
    )
    assert narrowed.is_error is False
    assert all(item["detail"] is None for item in narrowed.structured_content["items"])

    # 2. Tampering OutputPolicies (altering result_meta, item count, order, or total) -> INTERNAL_ERROR.
    class TamperMetaPolicy:
        def apply(self, result, context):
            bad_meta = result.result_meta.model_copy(update={"request_id": "forged"})
            return result.model_copy(update={"result_meta": bad_meta})

    class DropItemPolicy:
        def apply(self, result, context):
            return result.model_copy(update={"items": result.items[:-1], "count": len(result.items) - 1, "total": len(result.items) - 1})

    class ReorderPolicy:
        def apply(self, result, context):
            return result.model_copy(update={"items": list(reversed(result.items))})

    for bad_policy in (TamperMetaPolicy(), DropItemPolicy(), ReorderPolicy()):
        err_res = build_success_result(
            non_paginated,
            expected_model=ListResult[_RuleAlarmItem],
            request_id="req-res-1",
            max_output_bytes=65536,
            output_policy=bad_policy,
            output_context=OutputContext(tool_name="list_alarms", request_id="req-res-1"),
        )
        assert err_res.is_error is True
        assert err_res.structured_content is None
        assert err_res.meta["app/tool_error"]["code"] == PublicErrorCode.INTERNAL_ERROR.value
        assert err_res.meta["app/tool_error"]["execution_state"] == UpstreamExecutionState.COMPLETED.value

    # 3. Binary-search prefix truncation on non-paginated ListResult keeps page_info=None & original total.
    full_bytes = measure_call_tool_result_bytes(
        build_success_result(non_paginated, expected_model=ListResult[_RuleAlarmItem], request_id="req-res-1", max_output_bytes=65536)
    )
    three_item_model = ListResult[_RuleAlarmItem](
        items=items[:3],
        count=3,
        total=len(items),
        truncated=True,
        truncation_reason=TruncationReason.SIZE_LIMIT,
        page_info=None,
        result_meta=meta,
    )
    target_limit = measure_call_tool_result_bytes(
        build_success_result(three_item_model, expected_model=ListResult[_RuleAlarmItem], request_id="req-res-1", max_output_bytes=65536)
    ) + 5
    assert target_limit < full_bytes

    trunc_non_pag = build_success_result(
        non_paginated,
        expected_model=ListResult[_RuleAlarmItem],
        request_id="req-res-1",
        max_output_bytes=target_limit,
        query_limits=QueryLimits(max_rows=50, overflow_mode="truncate"),
    )
    assert trunc_non_pag.is_error is False
    assert measure_call_tool_result_bytes(trunc_non_pag) <= target_limit
    sc = trunc_non_pag.structured_content
    assert sc["count"] == 3
    assert sc["total"] == 8
    assert sc["truncated"] is True
    assert sc["truncation_reason"] == "size_limit"
    assert sc["page_info"] is None

    # 4. Paginated ListResult truncation resets page_info to PageInfo(has_next=True, next_cursor=None).
    trunc_pag = build_success_result(
        paginated,
        expected_model=ListResult[_RuleAlarmItem],
        request_id="req-res-1",
        max_output_bytes=target_limit + 40,
        query_limits=QueryLimits(max_rows=50, overflow_mode="truncate"),
    )
    assert trunc_pag.is_error is False
    assert trunc_pag.structured_content["total"] == 50
    assert trunc_pag.structured_content["truncation_reason"] == "size_limit"
    assert trunc_pag.structured_content["page_info"] == {"has_next": True, "next_cursor": None}

    # 5. Non-truncatable (overflow_mode="reject" or single item too large) -> OUTPUT_TOO_LARGE (completed), never empty list.
    rejected_limit = build_success_result(
        non_paginated,
        expected_model=ListResult[_RuleAlarmItem],
        request_id="req-res-1",
        max_output_bytes=target_limit,
        query_limits=QueryLimits(max_rows=50, overflow_mode="reject"),
    )
    assert rejected_limit.is_error is True
    assert rejected_limit.meta["app/tool_error"]["code"] == PublicErrorCode.OUTPUT_TOO_LARGE.value
    assert rejected_limit.meta["app/tool_error"]["execution_state"] == UpstreamExecutionState.COMPLETED.value

    too_small = build_success_result(
        non_paginated,
        expected_model=ListResult[_RuleAlarmItem],
        request_id="req-res-1",
        max_output_bytes=120,
        query_limits=QueryLimits(max_rows=50, overflow_mode="truncate"),
    )
    assert too_small.is_error is True
    assert too_small.meta["app/tool_error"]["code"] == PublicErrorCode.OUTPUT_TOO_LARGE.value

    # 6. summary_builder: included when fits, dropped when summary alone pushes over limit, INTERNAL_ERROR on exception.
    with_sum = build_success_result(
        three_item_model,
        expected_model=ListResult[_RuleAlarmItem],
        request_id="req-res-1",
        max_output_bytes=65536,
        summary_builder=lambda res: f"共 {res.count} 条告警",
    )
    assert with_sum.is_error is False
    assert len(with_sum.content) == 1
    assert with_sum.content[0].text == "共 3 条告警"

    dropped_sum = build_success_result(
        three_item_model,
        expected_model=ListResult[_RuleAlarmItem],
        request_id="req-res-1",
        max_output_bytes=target_limit,
        summary_builder=lambda res: "S" * 500,
    )
    assert dropped_sum.is_error is False
    assert dropped_sum.content == []
    assert dropped_sum.structured_content["count"] == 3

    broken_sum = build_success_result(
        three_item_model,
        expected_model=ListResult[_RuleAlarmItem],
        request_id="req-res-1",
        max_output_bytes=65536,
        summary_builder=lambda res: (_ for _ in ()).throw(RuntimeError("boom")),
    )
    assert broken_sum.is_error is True
    assert broken_sum.meta["app/tool_error"]["code"] == PublicErrorCode.INTERNAL_ERROR.value

    # 7. All 15 PublicErrorCode values produce valid native error envelopes.
    assert len(PublicErrorCode) == 15
    for code in PublicErrorCode:
        env = build_error_result(
            code=code,
            execution_state=UpstreamExecutionState.NOT_SENT,
            request_id="req-15",
            message=f"error {code.value}",
            business_code="ERR_CODE" if code is PublicErrorCode.BUSINESS_ERROR else None,
        )
        assert env.is_error is True
        assert env.structured_content is None
        assert len(env.content) == 1
        err_meta = env.meta["app/tool_error"]
        assert err_meta["code"] == code.value
        assert err_meta["execution_state"] == "not_sent"
        assert err_meta["request_id"] == "req-15"
        if code is PublicErrorCode.BUSINESS_ERROR:
            assert err_meta["business_code"] == "ERR_CODE"
        else:
            assert err_meta["business_code"] is None


def test_light_snapshot_and_bound_application_require_explicit_mcp_authorization(monkeypatch):
    from dataclasses import replace
    from app.business.agent import bind_application, build_application
    from app.extensions import ExposedMCPTool, MCPAccessDecision, ReadOnly, tool_policy
    from app.framework.mcp_service.compiler import compile_exposed_tools, export_tool_contracts
    from scripts.mcp_contract_snapshot import build_contract_snapshot

    for key, value in dict(AGENT_LIGHT_ENABLED="true", AGENT_AUTH_MODE="required", AGENT_ID="test",
                           AGENT_API_PREFIX="/api/agent", AUTH_LOGIN_MODE="local",
                           AUTH_WEB_ORIGINS="https://site.test", AUTH_COOKIE_PATH="/api").items():
        monkeypatch.setenv(key, value)

    @tool_policy(ReadOnly())
    async def read_alarm(site: str) -> _RuleGoodResult:
        """Read an alarm for the specified site."""
        raise NotImplementedError

    declaration = replace(build_application(include_tooling=False), exposed_mcp_tools=(read_alarm,))
    assert declaration.access is None
    bound, _, _ = bind_application(declaration, None, "/api/agent")
    with pytest.raises(ValueError, match="tool-level authorize"):
        build_contract_snapshot(declaration)
    with pytest.raises(ValueError, match="tool-level authorize"):
        compile_exposed_tools(bound)

    def authorize(context):
        return MCPAccessDecision(allowed=context.principal.subject_id == "alice")

    tool = ExposedMCPTool(read_alarm, authorize=authorize)
    explicit = replace(declaration, exposed_mcp_tools=(tool,))
    snapshot = build_contract_snapshot(explicit)
    bound, _, _ = bind_application(explicit, None, "/api/agent")
    compiled = compile_exposed_tools(bound)
    assert compiled[0].authorize is authorize
    assert snapshot == {"tools": export_tool_contracts(compiled)}


def test_compile_exposed_tools_validates_all_startup_invariants():
    from dataclasses import replace
    from app.bootstrap import application
    from app.extensions import (
        ExposedMCPTool,
        HttpClient,
        ListResult,
        MCPAccessDecision,
        QueryLimits,
        ReadOnly,
        direct_tool,
        tool_policy,
    )
    from app.framework.mcp_service.compiler import compile_exposed_tools, export_tool_contracts
    from support.access import TestAccess

    @tool_policy(ReadOnly())
    async def list_alarms(site: str) -> ListResult[_RuleAlarmItem]:
        """List alarms for a site."""
        raise NotImplementedError

    @direct_tool(resource="equipment.http", operation=ReadOnly())
    async def get_alarm(client: HttpClient, /, alarm_id: str) -> _RuleGoodResult:
        """Read one alarm."""
        raise NotImplementedError

    # Works when referencing both local_tools and pure integration functions.
    business = replace(
        application,
        access=TestAccess().policy,
        local_tools=(list_alarms,),
        exposed_mcp_tools=(
            ExposedMCPTool(list_alarms, required_scopes=("alarm.read",), query_limits=QueryLimits(max_rows=20)),
            get_alarm,
        ),
    )
    compiled = compile_exposed_tools(
        business,
        max_output_bytes=8192,
        registered_resources=frozenset({"equipment.http"}),
    )
    assert [t.name for t in compiled] == ["list_alarms", "get_alarm"]
    assert compiled[0].contract.is_list_result is True
    assert compiled[1].contract.injected_resource == "equipment.http"
    contracts = export_tool_contracts(compiled)
    assert [c["name"] for c in contracts] == ["list_alarms", "get_alarm"]
    assert contracts[1]["inputSchema"]["additionalProperties"] is False
    assert "client" not in contracts[1]["inputSchema"]["properties"]

    # Missing tool policy rejected.
    async def no_policy(alarm_id: str) -> _RuleGoodResult:
        """Missing policy."""
        raise NotImplementedError

    with pytest.raises(ValueError, match="policy"):
        compile_exposed_tools(
            replace(application, access=TestAccess().policy, exposed_mcp_tools=(no_policy,)),
            max_output_bytes=8192,
        )

    # Missing docstring rejected.
    @tool_policy(ReadOnly())
    async def no_doc(alarm_id: str) -> _RuleGoodResult:
        raise NotImplementedError

    with pytest.raises(ValueError, match="docstring"):
        compile_exposed_tools(
            replace(application, access=TestAccess().policy, exposed_mcp_tools=(no_doc,)),
            max_output_bytes=8192,
        )

    # Duplicate names rejected.
    with pytest.raises(ValueError, match="Duplicate"):
        compile_exposed_tools(
            replace(application, access=TestAccess().policy, exposed_mcp_tools=(list_alarms, list_alarms)),
            max_output_bytes=8192,
        )

    # Reserved name get_operation_receipt rejected.
    @tool_policy(ReadOnly())
    async def get_operation_receipt(operation_id: str) -> _RuleGoodResult:
        """Reserved conflict."""
        raise NotImplementedError

    with pytest.raises(ValueError, match="reserved"):
        compile_exposed_tools(
            replace(application, access=TestAccess().policy, exposed_mcp_tools=(get_operation_receipt,)),
            max_output_bytes=8192,
        )

    # Unregistered @direct_tool(resource=...) rejected when registered_resources is provided.
    with pytest.raises(ValueError, match="resource"):
        compile_exposed_tools(
            replace(application, access=TestAccess().policy, exposed_mcp_tools=(get_alarm,)),
            max_output_bytes=8192,
            registered_resources=frozenset(),
        )

    # max_output_bytes cannot exceed global limit.
    with pytest.raises(ValueError, match="max_output_bytes"):
        compile_exposed_tools(
            replace(
                application,
                access=TestAccess().policy,
                exposed_mcp_tools=(ExposedMCPTool(list_alarms, max_output_bytes=16384),),
            ),
            max_output_bytes=8192,
        )

    # query_limits only allowed on ListResult.
    with pytest.raises(ValueError, match="ListResult"):
        compile_exposed_tools(
            replace(
                application,
                access=TestAccess().policy,
                exposed_mcp_tools=(ExposedMCPTool(get_alarm, query_limits=QueryLimits(max_rows=10)),),
            ),
            max_output_bytes=8192,
            registered_resources=frozenset({"equipment.http"}),
        )

    # Tool without authorize when business.access is None rejected; WITH authorize passes.
    with pytest.raises(ValueError, match="authorize|access"):
        compile_exposed_tools(
            replace(application, access=None, exposed_mcp_tools=(list_alarms,)),
            max_output_bytes=8192,
        )
    ok_custom_auth = compile_exposed_tools(
        replace(
            application,
            access=None,
            exposed_mcp_tools=(
                ExposedMCPTool(list_alarms, authorize=lambda ctx: MCPAccessDecision(allowed=True)),
            ),
        ),
        max_output_bytes=8192,
    )
    assert len(ok_custom_auth) == 1


def test_mcp_tool_runtime_7_stage_pipeline_auth_bridge_service_redline_and_audit():
    import httpx
    import jwt
    from dataclasses import replace
    from app.bootstrap import application
    from app.extensions import (
        BusinessError,
        ExposedMCPTool,
        HttpClient,
        MCPAccessDecision,
        MCPPrincipal,
        PublicErrorCode,
        ReadOnly,
        ResourceRegistry,
        ResultSource,
        SubjectKind,
        UpstreamExecutionState,
        build_result_meta,
        current_mcp_access_context,
        current_tool_call,
        current_tool_principal,
        direct_tool,
        read_request_extensions,
        tool_policy,
        write_request_extensions,
    )
    from app.framework.integrations import AppResources, ExecutionPolicy, ExecutionSupervisor
    from app.framework.mcp_service.compiler import compile_exposed_tools
    from app.framework.mcp_service.credentials import HS256DelegationVerifier
    from app.framework.mcp_service.pipeline import MCPToolRuntime
    from app.framework.mcp_service.store import MemoryMCPStore
    from support.access import TestAccess

    secret = "p" * 32
    now = 1_700_000_000

    def make_token(*, sub="emp-1", sub_type="user", app_name="caller-a", scopes=None):
        return jwt.encode(
            {
                "typ": "delegation",
                "iss": "agent-service-template",
                "aud": "equip-svc",
                "sub": sub,
                "sub_type": sub_type,
                "app": app_name,
                "scope": list(scopes or ()),
                "iat": now - 5,
                "exp": now + 120,
            },
            secret,
            algorithm="HS256",
        )

    observed_contexts = []

    @direct_tool(resource="equipment.http", operation=ReadOnly())
    async def fetch_alarm(client: HttpClient, /, alarm_id: str, try_write_mark: bool = False) -> _RuleGoodResult:
        """Fetch an alarm through managed HttpClient."""
        observed_contexts.append(
            (
                current_tool_principal().user_id,
                current_tool_call().invocation_id,
                current_mcp_access_context().principal.application_id,
            )
        )
        exts = write_request_extensions() if try_write_mark else read_request_extensions()
        resp = await client.get(f"/alarms/{alarm_id}", extensions=exts)
        data = resp.json()
        return _RuleGoodResult(
            item=_RuleAlarmItem(alarm_id=data["id"], level=data["level"]),
            result_meta=build_result_meta(
                sources=[ResultSource(code="mes", name="MES")],
                data_time=datetime(2026, 12, 25, 10, 0, tzinfo=UTC),
            ),
        )

    @tool_policy(ReadOnly())
    async def public_catalog(code: str) -> _RuleGoodResult:
        """Publicly readable catalog item."""
        if code == "FAIL_BIZ":
            raise BusinessError(
                business_code="ITEM_NOT_FOUND",
                public_message="设备不存在",
                execution_state=UpstreamExecutionState.REJECTED,
            )
        return _RuleGoodResult(
            item=_RuleAlarmItem(alarm_id=code, level=1),
            result_meta=build_result_meta(
                sources=[ResultSource(code="mes", name="MES")],
                data_time=datetime(2026, 12, 25, 10, 0, tzinfo=UTC),
            ),
        )

    def service_public_authorize(ctx):
        if ctx.principal.subject_kind is SubjectKind.SERVICE:
            if ctx.arguments["code"] == "PUBLIC":
                return MCPAccessDecision(allowed=True, result_scope={"public_only": True})
            return MCPAccessDecision(allowed=True, result_scope={"public_only": False})
        return MCPAccessDecision(allowed=True)

    async def scenario():
        access = TestAccess()
        supervisor = ExecutionSupervisor(shutdown_timeout=5.0)
        policy = ExecutionPolicy().with_supervisor(supervisor)
        resources = AppResources()
        registry = ResourceRegistry(resources, execution=policy, environment="local")
        transport = httpx.MockTransport(
            lambda req: httpx.Response(200, json={"id": req.url.path.split("/")[-1], "level": 2})
        )
        registry.register(
            "equipment.http",
            factory=lambda: HttpClient("http://mes.invalid", policy=policy, name="equipment.http", transport=transport),
            required=True,
        )
        registry.freeze()
        await resources.start()

        try:
            business = replace(
                application,
                access=access.policy,
                exposed_mcp_tools=(
                    ExposedMCPTool(fetch_alarm, required_scopes=("alarm.read",)),
                    ExposedMCPTool(public_catalog, authorize=service_public_authorize),
                ),
            )
            compiled = compile_exposed_tools(business, max_output_bytes=65536, registered_resources=resources)
            store = MemoryMCPStore()
            verifier = HS256DelegationVerifier(
                secret=secret,
                audience="equip-svc",
                allowed_issuers=("agent-service-template",),
                max_ttl_seconds=300,
                clock_skew_seconds=30,
                clock=lambda: float(now),
            )
            runtime = MCPToolRuntime(
                tools=compiled,
                delegation_verifier=verifier,
                store=store,
                app_id="app-b",
                app_name="equip-agent",
                app_version="1.0.0",
                contract_version="1.0.0",
                resources=resources,
                execution_policy=policy,
                access_decide=access.policy.decide,
            )

            # 1. Missing delegation -> UNAUTHENTICATED (not_sent) + audit persisted.
            res_unauth = await runtime.call_tool("fetch_alarm", {"alarm_id": "A-1"}, {})
            assert res_unauth.is_error is True
            assert res_unauth.meta["app/tool_error"]["code"] == PublicErrorCode.UNAUTHENTICATED.value
            assert res_unauth.meta["app/tool_error"]["execution_state"] == "not_sent"
            assert store.audits[-1].owner_kind == "service"
            assert store.audits[-1].owner_id == "unauthenticated"
            assert store.audits[-1].reason == "mcp_unauthenticated"

            # 2. Missing required scope -> ACCESS_DENIED.
            tok_no_scope = make_token(sub="alice", scopes=())
            res_scope = await runtime.call_tool("fetch_alarm", {"alarm_id": "A-1"}, {"app/delegation": tok_no_scope})
            assert res_scope.is_error is True
            assert res_scope.meta["app/tool_error"]["code"] == PublicErrorCode.ACCESS_DENIED.value

            # 3. AccessPolicy.decide bridge denies when TestAccess denies alice.
            tok_alice = make_token(sub="alice", scopes=("alarm.read",))
            access.denied.add(("alice", "tool"))
            res_denied = await runtime.call_tool("fetch_alarm", {"alarm_id": "A-1"}, {"app/delegation": tok_alice})
            assert res_denied.is_error is True
            assert res_denied.meta["app/tool_error"]["code"] == PublicErrorCode.ACCESS_DENIED.value
            access.denied.discard(("alice", "tool"))

            # 4. Authorized @direct_tool(resource=...) injects HttpClient & binds contexts.
            res_ok = await runtime.call_tool(
                "fetch_alarm",
                {"alarm_id": "A-9"},
                {"app/delegation": tok_alice, "app/run_id": "run-77", "app/invocation_id": "call-88"},
            )
            assert res_ok.is_error is False
            assert res_ok.structured_content["item"]["alarm_id"] == "A-9"
            assert observed_contexts[-1][0] == "alice"
            assert observed_contexts[-1][1].startswith("mcp:")
            assert observed_contexts[-1][2] == "caller-a"
            audit = store.audits[-1]
            assert audit.source == "mcp_inbound"
            assert audit.run_no == "run-77"
            assert audit.related_invocation_id == "call-88"
            assert audit.invocation_id.startswith("mcp:")
            assert audit.request_id == res_ok.structured_content["result_meta"]["request_id"]
            assert audit.outcome == "success"

            # 5. Read-only before_http anti-write guard blocks write_request_extensions().
            res_write_guard = await runtime.call_tool(
                "fetch_alarm",
                {"alarm_id": "A-9", "try_write_mark": True},
                {"app/delegation": tok_alice},
            )
            assert res_write_guard.is_error is True
            assert res_write_guard.meta["app/tool_error"]["code"] == PublicErrorCode.ACCESS_DENIED.value
            assert res_write_guard.meta["app/tool_error"]["execution_state"] == "not_sent"

            # 6. Service account redline: allowed ONLY when authorize returns public_only=True.
            tok_svc = make_token(sub="svc-worker", sub_type="service", scopes=("alarm.read",))
            res_svc_ok = await runtime.call_tool("public_catalog", {"code": "PUBLIC"}, {"app/delegation": tok_svc})
            assert res_svc_ok.is_error is False
            assert store.audits[-1].owner_kind == "service"
            assert store.audits[-1].owner_id == "svc-worker"

            res_svc_non_public = await runtime.call_tool("public_catalog", {"code": "PRIVATE"}, {"app/delegation": tok_svc})
            assert res_svc_non_public.is_error is True
            assert res_svc_non_public.meta["app/tool_error"]["code"] == PublicErrorCode.ACCESS_DENIED.value

            # Service account calling tool without explicit tool.authorize (only AccessPolicy) -> denied!
            res_svc_no_hook = await runtime.call_tool("fetch_alarm", {"alarm_id": "A-9"}, {"app/delegation": tok_svc})
            assert res_svc_no_hook.is_error is True
            assert res_svc_no_hook.meta["app/tool_error"]["code"] == PublicErrorCode.ACCESS_DENIED.value

            # 7. BusinessError classification preserves business_code and execution_state.
            res_biz = await runtime.call_tool("public_catalog", {"code": "FAIL_BIZ"}, {"app/delegation": tok_alice})
            assert res_biz.is_error is True
            assert res_biz.meta["app/tool_error"]["code"] == PublicErrorCode.BUSINESS_ERROR.value
            assert res_biz.meta["app/tool_error"]["business_code"] == "ITEM_NOT_FOUND"
            assert res_biz.meta["app/tool_error"]["execution_state"] == "rejected"
        finally:
            await resources.close()

    asyncio.run(scenario())


def test_confirmation_consumer_verifies_claims_alg_digest_ttl_and_single_use_jti():
    import asyncio
    import jwt

    from app.framework.agentscope.confirmation_signer import StandardSigner
    from app.framework.extensions import ConfirmationGrant
    from app.framework.mcp_service.credentials import (
        ConfirmationConsumer,
        ConfirmationError,
        arguments_digest,
    )
    from app.framework.mcp_service.declarations import MCPPrincipal, SubjectKind
    from app.framework.mcp_service.store import MemoryMCPStore

    secret = "k" * 48
    now = 1_750_000_000.0
    principal = MCPPrincipal(
        subject_kind=SubjectKind.USER,
        subject_id="alice",
        application_id="caller-a",
        scopes=frozenset({"alarm.write"}),
    )
    raw_args = {"alarm_id": "A-101"}
    digest = arguments_digest(raw_args)

    def make_conf(overrides: dict | None = None, *, alg: str = "HS256", sign_secret: str = secret) -> str:
        claims = {
            "typ": "confirmation",
            "iss": "agent-a",
            "aud": "equip-svc",
            "sub": "alice",
            "app": "caller-a",
            "tool": "ack_alarm",
            "operation_id": "op-001",
            "args_digest": digest,
            "jti": "jti-001",
            "decision": "approved",
            "iat": int(now) - 5,
            "exp": int(now) + 120,
        }
        if overrides:
            claims.update(overrides)
        return jwt.encode(claims, sign_secret, algorithm=alg)

    async def scenario():
        store = MemoryMCPStore()
        consumer = ConfirmationConsumer(
            secret=secret,
            audience="equip-svc",
            allowed_issuers=("agent-a", "agent-b"),
            max_ttl_seconds=300,
            clock_skew_seconds=30,
            store=store,
            clock=lambda: now,
        )

        # 1. Valid confirmation token succeeds and atomically consumes jti.
        tok = make_conf()
        jti = await consumer.consume(
            tok,
            principal=principal,
            tool_name="ack_alarm",
            operation_id="op-001",
            args_digest=digest,
        )
        assert jti == "jti-001"
        assert ("agent-a", "equip-svc", "jti-001") in store.jtis

        # 2. Exact replay is rejected with ConfirmationError.
        with pytest.raises(ConfirmationError):
            await consumer.consume(
                tok,
                principal=principal,
                tool_name="ack_alarm",
                operation_id="op-001",
                args_digest=digest,
            )

        # 3. StandardSigner output is accepted by ConfirmationConsumer (using wall clock).
        live_consumer = ConfirmationConsumer(
            secret=secret,
            audience="equip-svc",
            allowed_issuers=("agent-a",),
            max_ttl_seconds=300,
            clock_skew_seconds=30,
            store=store,
        )
        signer = StandardSigner(secret)
        signed = await signer.sign(
            ConfirmationGrant(
                issuer="agent-a",
                ttl_seconds=60,
                audience="equip-svc",
                subject="alice",
                app="caller-a",
                tool="ack_alarm",
                operation_id="op-std-1",
                args_digest=digest,
            )
        )
        consumed_jti = await live_consumer.consume(
            signed,
            principal=principal,
            tool_name="ack_alarm",
            operation_id="op-std-1",
            args_digest=digest,
        )
        assert consumed_jti

        # 4. Omitted field vs explicit None changes args_digest and fails confirmation.
        signed_for_null = make_conf({"jti": "jti-null", "args_digest": arguments_digest({"alarm_id": "A-101", "note": None})})
        with pytest.raises(ConfirmationError):
            await consumer.consume(
                signed_for_null,
                principal=principal,
                tool_name="ack_alarm",
                operation_id="op-001",
                args_digest=digest,
            )

        # 5. Claim, signature, algorithm, and window rejections.
        bad_cases = [
            make_conf({"jti": "jti-bad-alg"}, alg="HS384"),
            make_conf({"jti": "jti-bad-sig"}, sign_secret="z" * 48),
            make_conf({"jti": "jti-bad-typ", "typ": "delegation"}),
            make_conf({"jti": "jti-bad-dec", "decision": "rejected"}),
            make_conf({"jti": "jti-bad-iss", "iss": "unknown-iss"}),
            make_conf({"jti": "jti-bad-aud", "aud": "other-svc"}),
            make_conf({"jti": "jti-bad-sub", "sub": "bob"}),
            make_conf({"jti": "jti-bad-app", "app": "caller-b"}),
            make_conf({"jti": "jti-bad-tool", "tool": "other_tool"}),
            make_conf({"jti": "jti-bad-op", "operation_id": "op-999"}),
            make_conf({"jti": "jti-bad-dig", "args_digest": arguments_digest({"alarm_id": "A-999"})}),
            make_conf({"jti": "   "}),
            make_conf({"jti": "jti-exp", "iat": int(now) - 200, "exp": int(now) - 31}),
            make_conf({"jti": "jti-ttl", "iat": int(now), "exp": int(now) + 301}),
            make_conf({"jti": "jti-fut", "iat": int(now) + 31, "exp": int(now) + 120}),
            "not.a.jwt",
            12345,
        ]
        for bad in bad_cases:
            with pytest.raises(ConfirmationError):
                await consumer.consume(
                    bad,  # type: ignore[arg-type]
                    principal=principal,
                    tool_name="ack_alarm",
                    operation_id="op-001",
                    args_digest=digest,
                )

    asyncio.run(scenario())


class _ReceiptTestAckResult(BaseModel):
    model_config = ConfigDict(extra="forbid")
    alarm_id: str
    result_meta: ResultMeta


def test_write_tool_requires_receipt_provider_and_auto_registers_get_operation_receipt():
    import asyncio
    from dataclasses import replace
    from datetime import UTC, datetime
    import time
    import jwt

    from app.bootstrap import application, create_app, validate_business
    from app.extensions import (
        ExposedMCPTool,
        MCPAccessContext,
        MCPAccessDecision,
        MCPPrincipal,
        OperationKey,
        OperationReceipt,
        Preview,
        PublicErrorCode,
        ReadOnly,
        ResultSource,
        SubjectKind,
        UpstreamExecutionState,
        WriteOperation,
        build_result_meta,
        tool_policy,
    )
    from app.framework.agentscope.mcp_receipts import receipt_evidence
    from app.framework.integrations import AppResources, ExecutionPolicy
    from app.framework.mcp_service.compiler import RESERVED_RECEIPT_TOOL_NAME, compile_exposed_tools
    from app.framework.mcp_service.credentials import HS256DelegationVerifier
    from app.framework.mcp_service.pipeline import MCPToolRuntime
    from app.framework.mcp_service.store import MemoryMCPStore
    from app.framework.tools.policy import Target, accepts_receipt
    from app.framework.tools.schema import checked_validator
    from support.access import TestAccess

    write_op = WriteOperation(
        identify=lambda ctx: OperationKey("alarm.ack", str(ctx.arguments["alarm_id"])),
        describe=lambda ctx: Preview("确认报警", str(ctx.arguments["alarm_id"]), {}, "确认报警"),
    )

    @tool_policy(write_op)
    async def ack_alarm(alarm_id: str) -> _ReceiptTestAckResult:
        """Acknowledge an alarm."""
        return _ReceiptTestAckResult(
            alarm_id=alarm_id,
            result_meta=build_result_meta(
                sources=[ResultSource(code="mes", name="MES")],
                data_time=datetime(2026, 12, 25, 10, 0, tzinfo=UTC),
            ),
        )

    @tool_policy(ReadOnly())
    async def read_alarm(alarm_id: str) -> _ReceiptTestAckResult:
        """Read an alarm."""
        return _ReceiptTestAckResult(
            alarm_id=alarm_id,
            result_meta=build_result_meta(
                sources=[ResultSource(code="mes", name="MES")],
                data_time=datetime(2026, 12, 25, 10, 0, tzinfo=UTC),
            ),
        )

    access = TestAccess()

    # Read-only only -> does NOT require mcp_receipt_provider and does NOT register get_operation_receipt.
    ro_business = replace(application, access=access.policy, exposed_mcp_tools=(read_alarm,), mcp_receipt_provider=None)
    ro_compiled = compile_exposed_tools(ro_business)
    assert [t.name for t in ro_compiled] == ["read_alarm"]

    # Write tool WITHOUT mcp_receipt_provider -> fails fast in compile_exposed_tools, validate_business, create_app.
    bad_business = replace(application, access=access.policy, exposed_mcp_tools=(ack_alarm,), mcp_receipt_provider=None)
    with pytest.raises(ValueError, match="mcp_receipt_provider"):
        compile_exposed_tools(bad_business)
    with pytest.raises(ValueError, match="mcp_receipt_provider"):
        validate_business(bad_business)
    with pytest.raises(ValueError, match="mcp_receipt_provider"):
        create_app(business=bad_business)

    # With mcp_receipt_provider -> auto-registers get_operation_receipt matching outbound receipt contract.
    receipts: dict[tuple[str, SubjectKind, str, str], OperationReceipt] = {
        ("caller-a", SubjectKind.USER, "alice", "210f4d1a254341b99ec37ff8d425b520"): OperationReceipt(
            operation_id="210f4d1a254341b99ec37ff8d425b520",
            execution_state=UpstreamExecutionState.COMPLETED,
            recorded_at=datetime(2026, 12, 25, 10, 5, tzinfo=UTC),
            public_message="报警已确认",
            business_reference="ACK-2026-001",
        ),
        ("caller-a", SubjectKind.USER, "alice", "op-buggy-mismatch"): OperationReceipt(
            operation_id="op-different-id",
            execution_state=UpstreamExecutionState.COMPLETED,
            recorded_at=datetime(2026, 12, 25, 10, 5, tzinfo=UTC),
        ),
    }

    class DemoReceiptProvider:
        source = ResultSource(code="mes", name="MES")

        def authorize(self, context: MCPAccessContext) -> MCPAccessDecision:
            if context.principal.subject_id == "blocked":
                return MCPAccessDecision(allowed=False, business_code="NO_RECEIPT_ACCESS")
            return MCPAccessDecision(allowed=True)

        async def lookup(self, operation_id: str, *, principal: MCPPrincipal) -> OperationReceipt | None:
            return receipts.get((principal.application_id, principal.subject_kind, principal.subject_id, operation_id))

    good_business = replace(
        application,
        access=access.policy,
        exposed_mcp_tools=(ExposedMCPTool(ack_alarm),),
        mcp_receipt_provider=DemoReceiptProvider(),
    )
    compiled = compile_exposed_tools(good_business)
    assert [t.name for t in compiled] == ["ack_alarm", RESERVED_RECEIPT_TOOL_NAME]
    receipt_tool = compiled[1]
    assert receipt_tool.is_internal_receipt_tool is True
    assert receipt_tool.effect == "read"
    assert receipt_tool.confirmation_mode == "direct"
    assert receipt_tool.annotations.read_only_hint is True
    assert receipt_tool.annotations.destructive_hint is False
    assert receipt_tool.annotations.idempotent_hint is True

    mcp_tool = receipt_tool.to_mcp_tool()
    assert mcp_tool.input_schema["additionalProperties"] is False
    assert mcp_tool.output_schema is not None
    # Verify outbound accepts_receipt() accepts this exact generated Tool schema!
    fake_target = Target(
        binding=None,  # type: ignore[arg-type]
        endpoint=None,  # type: ignore[arg-type]
        definition=mcp_tool,
        validator=checked_validator(dict(mcp_tool.input_schema)),
        watch=None,
    )
    assert accepts_receipt(fake_target) is True

    async def scenario():
        secret = "r" * 48
        verifier = HS256DelegationVerifier(
            secret=secret,
            audience="equip-svc",
            allowed_issuers=("agent-a",),
            max_ttl_seconds=300,
            clock_skew_seconds=30,
        )
        store = MemoryMCPStore()
        resources = AppResources()
        await resources.start()
        try:
            runtime = MCPToolRuntime(
                tools=compiled,
                delegation_verifier=verifier,
                store=store,
                app_id="app-b",
                app_name="equip-svc",
                app_version="1.0.0",
                contract_version="1.0.0",
                resources=resources,
                execution_policy=ExecutionPolicy(),
                access_decide=access.policy.decide,
            )

            def tok(sub: str, *, app_name: str = "caller-a", sub_type: str = "user") -> str:
                now = int(time.time())
                return jwt.encode(
                    {
                        "typ": "delegation",
                        "iss": "agent-a",
                        "aud": "equip-svc",
                        "sub": sub,
                        "sub_type": sub_type,
                        "app": app_name,
                        "scope": [],
                        "iat": now - 5,
                        "exp": now + 120,
                    },
                    secret,
                    algorithm="HS256",
                )

            # 1. Invalid operation_id rejected as INVALID_ARGUMENT / not_sent.
            for bad_args in ({}, {"operation_id": ""}, {"operation_id": "../evil"}, {"operation_id": "op with space"}):
                bad = await runtime.call_tool(RESERVED_RECEIPT_TOOL_NAME, bad_args, {"app/delegation": tok("alice")})
                assert bad.is_error is True
                assert bad.meta["app/tool_error"]["code"] == PublicErrorCode.INVALID_ARGUMENT.value
                assert bad.meta["app/tool_error"]["execution_state"] == "not_sent"

            # 2. Provider authorize denial -> ACCESS_DENIED / not_sent.
            denied = await runtime.call_tool(
                RESERVED_RECEIPT_TOOL_NAME,
                {"operation_id": "210f4d1a254341b99ec37ff8d425b520"},
                {"app/delegation": tok("blocked")},
            )
            assert denied.is_error is True
            assert denied.meta["app/tool_error"]["code"] == PublicErrorCode.ACCESS_DENIED.value
            assert denied.meta["app/tool_error"]["business_code"] == "NO_RECEIPT_ACCESS"

            # 3. Service account without public_only=True -> ACCESS_DENIED / not_sent.
            svc_denied = await runtime.call_tool(
                RESERVED_RECEIPT_TOOL_NAME,
                {"operation_id": "210f4d1a254341b99ec37ff8d425b520"},
                {"app/delegation": tok("svc-1", sub_type="service")},
            )
            assert svc_denied.is_error is True
            assert svc_denied.meta["app/tool_error"]["code"] == PublicErrorCode.ACCESS_DENIED.value

            # 4. Owner match returns full OperationReceiptResult compatible with outbound receipt_evidence!
            hit = await runtime.call_tool(
                RESERVED_RECEIPT_TOOL_NAME,
                {"operation_id": "210f4d1a254341b99ec37ff8d425b520"},
                {"app/delegation": tok("alice"), "app/operation_id": "ignored-meta-op"},
            )
            assert hit.is_error is False
            assert hit.structured_content["found"] is True
            assert hit.structured_content["receipt"]["business_reference"] == "ACK-2026-001"
            ev = receipt_evidence(hit, "210f4d1a254341b99ec37ff8d425b520")
            assert ev is not None
            assert ev.state == "completed"
            assert ev.source == "receipt"
            assert ev.business_reference == "ACK-2026-001"
            # Audit row captures input operation_id (not meta), read effect, request_id.
            audit = store.audits[-1]
            assert audit.tool_name == RESERVED_RECEIPT_TOOL_NAME
            assert audit.effect == "read"
            assert audit.confirmation_mode == "direct"
            assert audit.operation_id == "210f4d1a254341b99ec37ff8d425b520"
            assert audit.request_id == hit.structured_content["result_meta"]["request_id"]
            assert audit.upstream_state == "completed"

            # 5. Missing, cross-user, and cross-application queries all return identical found=False, receipt=None.
            for sub, app_name, op in (
                ("alice", "caller-a", "op-missing-999"),
                ("bob", "caller-a", "210f4d1a254341b99ec37ff8d425b520"),
                ("alice", "caller-other", "210f4d1a254341b99ec37ff8d425b520"),
            ):
                miss = await runtime.call_tool(
                    RESERVED_RECEIPT_TOOL_NAME,
                    {"operation_id": op},
                    {"app/delegation": tok(sub, app_name=app_name)},
                )
                assert miss.is_error is False
                assert miss.structured_content["found"] is False
                assert miss.structured_content["receipt"] is None
                assert receipt_evidence(miss, op) is None

            # 6. Buggy provider returning mismatched operation_id -> INTERNAL_ERROR.
            mismatch = await runtime.call_tool(
                RESERVED_RECEIPT_TOOL_NAME,
                {"operation_id": "op-buggy-mismatch"},
                {"app/delegation": tok("alice")},
            )
            assert mismatch.is_error is True
            assert mismatch.meta["app/tool_error"]["code"] == PublicErrorCode.INTERNAL_ERROR.value
        finally:
            await resources.close()

    asyncio.run(scenario())


def test_max_output_bytes_above_default_65536_allowed_by_create_app_and_enforced_at_runtime(
    monkeypatch, tmp_path
):
    from dataclasses import replace
    from app import bootstrap
    from app.extensions import ExposedMCPTool, ReadOnly, ResultSource, build_result_meta, tool_policy
    from app.framework.config import settings
    from app.framework.config.health import CheckError
    from support.access import TestAccess

    @tool_policy(ReadOnly())
    async def large_report(site_id: str) -> _RuleGoodResult:
        """Return a larger structured report within configured runtime byte limit."""
        return _RuleGoodResult(
            item=_RuleAlarmItem(alarm_id=site_id, level=1),
            result_meta=build_result_meta(
                sources=[ResultSource(code="mes", name="MES")],
                data_time=datetime(2026, 12, 25, 10, 0, tzinfo=UTC),
            ),
        )

    business = replace(
        bootstrap.application,
        access=TestAccess().policy,
        exposed_mcp_tools=(ExposedMCPTool(large_report, max_output_bytes=131072),),
    )

    # Pre-lifespan create_app() must accept valid tool max_output_bytes in (65536, 1048576].
    app = bootstrap.create_app(business=business)
    assert app is not None

    monkeypatch.setattr(settings, "APP_ENV", "production")
    monkeypatch.setattr(settings, "PROJECT", {"name": "fixture", "version": "1.2.3"})
    monkeypatch.setattr(bootstrap, "application", business)
    monkeypatch.setenv("AGENT_WORKSPACE_DIR", str(tmp_path))
    monkeypatch.setenv("OPENAI_API_KEY", "test-secret")
    monkeypatch.setenv("OPENAI_BASE_URL", "http://model.invalid")
    monkeypatch.setenv("OPENAI_MODEL", "fixture")
    monkeypatch.setenv("AGENT_AUTH_MODE", "required")
    monkeypatch.setenv("DATABASE_TYPE", "postgresql")
    monkeypatch.setenv("DATABASE_HOST", "db.invalid")
    monkeypatch.setenv("DATABASE_PORT", "5433")
    monkeypatch.setenv("DATABASE_NAME", "fixture")
    monkeypatch.setenv("DATABASE_SSL_MODE", "require")
    monkeypatch.setenv("DATABASE_USERNAME", "fixture")
    monkeypatch.setenv("DATABASE_PASSWORD", "test-secret")
    monkeypatch.setenv("AGENT_MCP_SERVICE_ENABLED", "true")
    monkeypatch.setenv("AGENT_MCP_BEARER_TOKEN", "prod-bearer-token-012345")
    monkeypatch.setenv("AGENT_MCP_DELEGATION_SECRET", "s" * 32)
    monkeypatch.setenv("AGENT_MCP_ALLOWED_HOSTS", "agent.internal:15002")

    # With AGENT_MCP_MAX_OUTPUT_BYTES=262144, both _runtime_settings and check_production succeed.
    monkeypatch.setenv("AGENT_MCP_MAX_OUTPUT_BYTES", "262144")
    runtime = bootstrap._runtime_settings(app, business, False, None)
    assert runtime.compiled_mcp_tools[0].max_output_bytes == 131072
    bootstrap.check_production("fixture", "1.2.3")

    # With default 65536, runtime enforcement still rejects tool max_output_bytes=131072.
    monkeypatch.delenv("AGENT_MCP_MAX_OUTPUT_BYTES", raising=False)
    with pytest.raises(ValueError, match="AGENT_MCP_MAX_OUTPUT_BYTES"):
        bootstrap._runtime_settings(app, business, False, None)
    with pytest.raises(CheckError):
        bootstrap.check_production("fixture", "1.2.3")


class _SiteAlarmListResult(ListResult[_RuleAlarmItem]):
    model_config = ConfigDict(extra="forbid")
    site_id: str
    generated_by: str


class _FloatMetricResult(BaseModel):
    model_config = ConfigDict(extra="forbid")
    reading: float
    result_meta: ResultMeta


def test_list_result_subclass_truncation_preserves_extra_required_fields():
    from app.extensions import QueryLimits, ResultSource, TruncationReason
    from app.framework.mcp_service.results import build_success_result, measure_call_tool_result_bytes

    now = datetime(2026, 12, 25, 10, 0, tzinfo=UTC)
    meta = ResultMeta(
        sources=[ResultSource(code="mes", name="MES")],
        data_time=now,
        generated_at=now,
        request_id="req-subclass-trunc",
    )
    items = [_RuleAlarmItem(alarm_id=f"ALM-{i:03d}", level=i, detail="x" * 80) for i in range(1, 9)]
    full = _SiteAlarmListResult(
        site_id="FAB-A",
        generated_by="mes-sync",
        items=items,
        count=len(items),
        total=len(items),
        truncated=False,
        result_meta=meta,
    )
    three_prefix = _SiteAlarmListResult(
        site_id="FAB-A",
        generated_by="mes-sync",
        items=items[:3],
        count=3,
        total=len(items),
        truncated=True,
        truncation_reason=TruncationReason.SIZE_LIMIT,
        result_meta=meta,
    )
    budget = measure_call_tool_result_bytes(
        build_success_result(
            three_prefix,
            expected_model=_SiteAlarmListResult,
            request_id="req-subclass-trunc",
            max_output_bytes=65536,
        )
    ) + 5

    truncated = build_success_result(
        full,
        expected_model=_SiteAlarmListResult,
        request_id="req-subclass-trunc",
        max_output_bytes=budget,
        query_limits=QueryLimits(max_rows=50, overflow_mode="truncate"),
    )
    assert truncated.is_error is False
    assert measure_call_tool_result_bytes(truncated) <= budget
    sc = truncated.structured_content
    assert sc is not None
    assert sc["site_id"] == "FAB-A"
    assert sc["generated_by"] == "mes-sync"
    assert sc["count"] == 3
    assert sc["total"] == 8
    assert sc["truncated"] is True
    assert sc["truncation_reason"] == "size_limit"


def test_pipeline_catches_unexpected_result_serialization_error_and_persists_audit():
    from dataclasses import replace
    import time
    import jwt

    from app.bootstrap import application
    from app.extensions import (
        PublicErrorCode,
        ReadOnly,
        ResultSource,
        UpstreamExecutionState,
        build_result_meta,
        tool_policy,
    )
    from app.framework.integrations import AppResources, ExecutionPolicy
    from app.framework.mcp_service.compiler import compile_exposed_tools
    from app.framework.mcp_service.credentials import HS256DelegationVerifier
    from app.framework.mcp_service.pipeline import MCPToolRuntime
    from app.framework.mcp_service.store import MemoryMCPStore
    from support.access import TestAccess

    @tool_policy(ReadOnly())
    async def read_nan_metric(sensor_id: str) -> _FloatMetricResult:
        """Return a float reading that triggers JSON NaN serialization failure."""
        return _FloatMetricResult(
            reading=float("nan"),
            result_meta=build_result_meta(
                sources=[ResultSource(code="mes", name="MES")],
                data_time=datetime(2026, 12, 25, 10, 0, tzinfo=UTC),
            ),
        )

    access = TestAccess()
    business = replace(application, access=access.policy, exposed_mcp_tools=(read_nan_metric,))
    compiled = compile_exposed_tools(business)

    async def scenario():
        secret = "z" * 48
        verifier = HS256DelegationVerifier(
            secret=secret,
            audience="metric-svc",
            allowed_issuers=("agent-a",),
            max_ttl_seconds=300,
            clock_skew_seconds=30,
        )
        store = MemoryMCPStore()
        resources = AppResources()
        await resources.start()
        try:
            runtime = MCPToolRuntime(
                tools=compiled,
                delegation_verifier=verifier,
                store=store,
                app_id="app-b",
                app_name="metric-svc",
                app_version="1.0.0",
                contract_version="1.0.0",
                resources=resources,
                execution_policy=ExecutionPolicy(),
                access_decide=access.policy.decide,
            )
            now = int(time.time())
            token = jwt.encode(
                {
                    "typ": "delegation",
                    "iss": "agent-a",
                    "aud": "metric-svc",
                    "sub": "alice",
                    "sub_type": "user",
                    "app": "caller-a",
                    "scope": [],
                    "iat": now - 5,
                    "exp": now + 120,
                },
                secret,
                algorithm="HS256",
            )
            result = await runtime.call_tool("read_nan_metric", {"sensor_id": "S-1"}, {"app/delegation": token})
            assert result.is_error is True
            assert result.structured_content is None
            assert result.meta["app/tool_error"]["code"] == PublicErrorCode.INTERNAL_ERROR.value
            assert result.meta["app/tool_error"]["execution_state"] == UpstreamExecutionState.COMPLETED.value

            assert len(store.audits) == 1
            audit = store.audits[0]
            assert audit.tool_name == "read_nan_metric"
            assert audit.dispatch == "dispatched"
            assert audit.outcome == "failed"
            assert audit.reason == "mcp_internal_error"
            assert audit.upstream_state == UpstreamExecutionState.COMPLETED.value
        finally:
            await resources.close()

    asyncio.run(scenario())


def test_mcp_runtime_access_policy_bridge_permit_validation_permission_error_and_timeout():
    """R02: AccessPolicy.decide bridge rejects bare Permit(), invalid Permit combos, handles PermissionError & timeout."""
    import asyncio
    from dataclasses import replace
    import time

    import jwt

    from app.bootstrap import application
    from app.extensions import (
        AccessPolicy,
        ExecutionPolicy,
        Permit,
        PublicErrorCode,
        ReadOnly,
        ResultSource,
        UpstreamExecutionState,
        build_result_meta,
        tool_policy,
    )
    from app.framework.integrations import AppResources
    from app.framework.mcp_service import (
        HS256DelegationVerifier,
        MCPToolRuntime,
        MemoryMCPStore,
        compile_exposed_tools,
    )

    @tool_policy(ReadOnly())
    async def read_item(item_id: str) -> _RuleGoodResult:
        """Read a single item."""
        return _RuleGoodResult(
            item=_RuleAlarmItem(alarm_id=item_id, level=1),
            result_meta=build_result_meta(sources=[ResultSource(code="mes", name="MES")], data_time=None),
        )

    secret = "r" * 32
    verifier = HS256DelegationVerifier(
        secret=secret,
        audience="item-svc",
        allowed_issuers=("agent-a",),
        max_ttl_seconds=300,
        clock_skew_seconds=30,
    )

    def make_token(sub: str = "alice") -> str:
        now = int(time.time())
        return jwt.encode(
            {
                "typ": "delegation",
                "iss": "agent-a",
                "aud": "item-svc",
                "sub": sub,
                "sub_type": "user",
                "app": "caller-a",
                "scope": [],
                "iat": now - 5,
                "exp": now + 120,
            },
            secret,
            algorithm="HS256",
        )

    async def scenario():
        mode = {"value": "bare"}

        async def decide(_login, _target):
            val = mode["value"]
            if val == "bare":
                return Permit()
            if val == "conflict":
                return Permit(public=True, scope_ref="plant-a")
            if val == "blank_scope":
                return Permit(scope_ref="   ")
            if val == "permission_error":
                raise PermissionError("explicitly denied")
            if val == "timeout":
                await asyncio.sleep(0.5)
                return Permit(public=True)
            if val == "public":
                return Permit(public=True)
            return Permit(scope_ref="plant-a")

        async def resolve(_req):
            return None

        business = replace(
            application,
            access=AccessPolicy(resolve=resolve, decide=decide),
            exposed_mcp_tools=(read_item,),
        )
        compiled = compile_exposed_tools(business, max_output_bytes=65536)
        store = MemoryMCPStore()
        resources = AppResources()
        await resources.start()
        try:
            runtime = MCPToolRuntime(
                tools=compiled,
                delegation_verifier=verifier,
                store=store,
                app_id="app-r02",
                app_name="item-svc",
                app_version="1.0.0",
                contract_version=None,
                resources=resources,
                execution_policy=ExecutionPolicy(),
                access_decide=decide,
                access_timeout=0.05,
            )
            tok = make_token()

            # 1. Bare Permit() must be denied (ACCESS_DENIED, authorization="denied").
            mode["value"] = "bare"
            res_bare = await runtime.call_tool("read_item", {"item_id": "I-1"}, {"app/delegation": tok})
            assert res_bare.is_error is True
            assert res_bare.meta["app/tool_error"]["code"] == PublicErrorCode.ACCESS_DENIED.value
            assert store.audits[-1].authorization == "denied"
            assert store.audits[-1].basis == "access_policy"

            # 2. Invalid Permit(public=True, scope_ref="plant-a") & blank scope_ref fail closed (unavailable).
            for invalid_mode in ("conflict", "blank_scope"):
                mode["value"] = invalid_mode
                res_bad = await runtime.call_tool("read_item", {"item_id": "I-1"}, {"app/delegation": tok})
                assert res_bad.is_error is True
                assert res_bad.meta["app/tool_error"]["code"] == PublicErrorCode.INTERNAL_ERROR.value
                assert store.audits[-1].authorization == "unavailable"

            # 3. PermissionError maps to ACCESS_DENIED (authorization="denied").
            mode["value"] = "permission_error"
            res_perm = await runtime.call_tool("read_item", {"item_id": "I-1"}, {"app/delegation": tok})
            assert res_perm.is_error is True
            assert res_perm.meta["app/tool_error"]["code"] == PublicErrorCode.ACCESS_DENIED.value
            assert store.audits[-1].authorization == "denied"
            assert store.audits[-1].basis == "access_policy"

            # 4. Timeout exceeds access_timeout -> DEPENDENCY_TIMEOUT & authorization="unavailable".
            mode["value"] = "timeout"
            res_to = await runtime.call_tool("read_item", {"item_id": "I-1"}, {"app/delegation": tok})
            assert res_to.is_error is True
            assert res_to.meta["app/tool_error"]["code"] == PublicErrorCode.DEPENDENCY_TIMEOUT.value
            assert res_to.meta["app/tool_error"]["execution_state"] == UpstreamExecutionState.NOT_SENT.value
            assert store.audits[-1].authorization == "unavailable"
            assert store.audits[-1].basis == "access_policy_timeout"

            # 5. Valid Permit(public=True) and Permit(scope_ref="plant-a") succeed.
            for ok_mode in ("public", "scoped"):
                mode["value"] = ok_mode
                res_ok = await runtime.call_tool("read_item", {"item_id": "I-1"}, {"app/delegation": tok})
                assert res_ok.is_error is False
                assert res_ok.structured_content["item"]["alarm_id"] == "I-1"
        finally:
            await resources.close()

    asyncio.run(scenario())


def test_mcp_unknown_error_drops_not_sent_wording_and_appends_retry_warning():
    """R04: Write promoted NOT_SENT->UNKNOWN drops '请求未发出', and all UNKNOWN errors include UNKNOWN_RETRY_WARNING."""
    import asyncio
    from dataclasses import replace
    from datetime import datetime, timezone
    import time

    import jwt

    from app.bootstrap import application
    from app.extensions import (
        DependencyError,
        DependencyErrorCode,
        ExecutionPolicy,
        ExposedMCPTool,
        MCPAccessDecision,
        OperationKey,
        OperationReceipt,
        Preview,
        PublicErrorCode,
        ResultSource,
        UpstreamExecutionState,
        WriteOperation,
        tool_policy,
    )
    from app.framework.integrations import AppResources, current_integration_context
    from app.framework.integrations.errors import UNKNOWN_RETRY_WARNING
    from app.framework.mcp_service import (
        HS256DelegationVerifier,
        MCPToolRuntime,
        MemoryMCPStore,
        build_error_result,
        compile_exposed_tools,
    )
    from app.framework.mcp_service.results import MAX_ERROR_TEXT_LENGTH

    # Direct build_error_result checks for UNKNOWN (including long message truncation).
    long_msg = "上游写入响应异常" + "x" * 350
    err_long = build_error_result(
        code=PublicErrorCode.INTERNAL_ERROR,
        execution_state=UpstreamExecutionState.UNKNOWN,
        request_id="req-u1",
        message=long_msg,
    )
    assert len(err_long.content[0].text) <= MAX_ERROR_TEXT_LENGTH
    assert err_long.content[0].text.endswith(UNKNOWN_RETRY_WARNING)

    err_default = build_error_result(
        code=PublicErrorCode.INTERNAL_ERROR,
        execution_state=UpstreamExecutionState.UNKNOWN,
        request_id="req-u2",
    )
    assert UNKNOWN_RETRY_WARNING in err_default.content[0].text

    write_op = WriteOperation(
        identify=lambda ctx: OperationKey("item.write", str(ctx.arguments["item_id"])),
        describe=lambda ctx: Preview("写入测试", str(ctx.arguments["item_id"]), {}, "写入"),
        confirmation="direct",
        low_risk=True,
    )

    @tool_policy(write_op)
    async def flaky_write(item_id: str, mode: str) -> _RuleGoodResult:
        """Write tool that fails after marking write_dispatched."""
        ctx = current_integration_context()
        assert ctx is not None and ctx.on_write_dispatch is not None
        ctx.on_write_dispatch()
        if mode == "not_sent_dep":
            raise DependencyError(
                DependencyErrorCode.DEPENDENCY_CONNECTION_FAILED,
                UpstreamExecutionState.NOT_SENT,
                "无法连接上游依赖，请求未发出。",
            )
        raise RuntimeError("unexpected boom after dispatch")

    class _DummyProvider:
        source = ResultSource(code="mes", name="MES")

        def authorize(self, _ctx):
            return MCPAccessDecision(allowed=True)

        async def lookup(self, _operation_id, *, principal):
            return OperationReceipt(
                operation_id="op-1",
                execution_state=UpstreamExecutionState.UNKNOWN,
                recorded_at=datetime.now(timezone.utc),
            )

    secret = "w" * 32
    verifier = HS256DelegationVerifier(
        secret=secret,
        audience="write-svc",
        allowed_issuers=("agent-a",),
        max_ttl_seconds=300,
        clock_skew_seconds=30,
    )
    now = int(time.time())
    token = jwt.encode(
        {
            "typ": "delegation",
            "iss": "agent-a",
            "aud": "write-svc",
            "sub": "alice",
            "sub_type": "user",
            "app": "caller-a",
            "scope": [],
            "iat": now - 5,
            "exp": now + 120,
        },
        secret,
        algorithm="HS256",
    )

    async def scenario():
        business = replace(
            application,
            exposed_mcp_tools=(ExposedMCPTool(flaky_write, authorize=lambda _ctx: MCPAccessDecision(allowed=True)),),
            mcp_receipt_provider=_DummyProvider(),
        )
        compiled = compile_exposed_tools(business, max_output_bytes=65536)
        store = MemoryMCPStore()
        resources = AppResources()
        await resources.start()
        try:
            runtime = MCPToolRuntime(
                tools=compiled,
                delegation_verifier=verifier,
                store=store,
                app_id="app-r04",
                app_name="write-svc",
                app_version="1.0.0",
                contract_version=None,
                resources=resources,
                execution_policy=ExecutionPolicy(),
            )
            # Case 1: write_dispatched=True + NOT_SENT DependencyError -> UNKNOWN without "请求未发出".
            res1 = await runtime.call_tool(
                "flaky_write",
                {"item_id": "A-1", "mode": "not_sent_dep"},
                {"app/delegation": token, "app/operation_id": "op-r04-1"},
            )
            assert res1.is_error is True
            assert res1.meta["app/tool_error"]["code"] == PublicErrorCode.DEPENDENCY_UNAVAILABLE.value
            assert res1.meta["app/tool_error"]["execution_state"] == UpstreamExecutionState.UNKNOWN.value
            assert "未发出" not in res1.content[0].text
            assert UNKNOWN_RETRY_WARNING in res1.content[0].text

            # Case 2: write_dispatched=True + unexpected RuntimeError -> INTERNAL_ERROR / UNKNOWN with warning.
            res2 = await runtime.call_tool(
                "flaky_write",
                {"item_id": "A-1", "mode": "unexpected"},
                {"app/delegation": token, "app/operation_id": "op-r04-2"},
            )
            assert res2.is_error is True
            assert res2.meta["app/tool_error"]["code"] == PublicErrorCode.INTERNAL_ERROR.value
            assert res2.meta["app/tool_error"]["execution_state"] == UpstreamExecutionState.UNKNOWN.value
            assert UNKNOWN_RETRY_WARNING in res2.content[0].text
        finally:
            await resources.close()

    asyncio.run(scenario())


def test_mcp_log_sanitizer_strips_httpx_httpcore_exc_info_and_child_loggers():
    """R05: MCPLogSanitizer strips httpx/httpcore exception tracebacks and redacts httpcore.* child debug logs."""
    import logging

    from app.framework.mcp_service.security import install_mcp_log_sanitizer

    bearer_secret = "svc-bearer-secret-99887766"
    compact_jwt = "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiJhbGljZSJ9.c2lnbmF0dXJlMTIzNDU2"
    formatted: list[str] = []

    class _CaptureHandler(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            formatted.append(self.format(record))

    handler = _CaptureHandler()
    handler.setFormatter(logging.Formatter("%(name)s %(levelname)s %(message)s"))

    httpx_logger = logging.getLogger("httpx")
    http11_logger = logging.getLogger("httpcore.http11")
    httpcore_logger = logging.getLogger("httpcore")
    orig_levels = (httpx_logger.level, http11_logger.level, httpcore_logger.level)
    orig_prop = (httpx_logger.propagate, http11_logger.propagate, httpcore_logger.propagate)
    for lg in (httpx_logger, http11_logger, httpcore_logger):
        lg.setLevel(logging.DEBUG)
        lg.propagate = False
        lg.addHandler(handler)
    try:
        with install_mcp_log_sanitizer():
            # 1. httpx logger.exception with clean message but sensitive Bearer/JWT inside exc_info.
            try:
                raise RuntimeError(f"failed with Authorization: Bearer {bearer_secret} and {compact_jwt}")
            except RuntimeError:
                httpx_logger.exception("upstream request failed")

            # 2. httpcore.http11 debug wire-level log containing Bearer header.
            http11_logger.debug("send_request_headers.started headers=[('authorization', 'Bearer %s')]", bearer_secret)

            # 3. Pre-formatted exc_text with exc_info=None on httpcore warning record.
            rec = httpcore_logger.makeRecord(
                "httpcore",
                logging.WARNING,
                __file__,
                1,
                "connection error",
                (),
                None,
            )
            rec.exc_text = f"Traceback: Bearer {bearer_secret} {compact_jwt}"
            httpcore_logger.handle(rec)
    finally:
        for lg, lvl, prop in zip((httpx_logger, http11_logger, httpcore_logger), orig_levels, orig_prop):
            lg.removeHandler(handler)
            lg.setLevel(lvl)
            lg.propagate = prop

    assert len(formatted) == 3
    joined = "\n".join(formatted)
    assert bearer_secret not in joined
    assert compact_jwt not in joined
    assert "Bearer [REDACTED]" in formatted[1]


def test_build_success_result_rejects_output_policy_nulling_required_field_and_subclass_extra_fields():
    from datetime import UTC, datetime

    from app.framework.integrations import PublicErrorCode, ResultMeta, ResultSource, UpstreamExecutionState
    from app.framework.mcp_service.declarations import OutputContext
    from app.framework.mcp_service.results import build_success_result

    class StrictPayload(BaseModel):
        model_config = ConfigDict(extra="forbid")
        alarm_id: str
        note: str | None = None
        result_meta: ResultMeta

    class LeakySubclass(StrictPayload):
        secret_field: str = "classified"

    meta = ResultMeta(
        sources=[ResultSource(code="mes", name="MES")],
        data_time=None,
        generated_at=datetime.now(UTC),
        request_id="req-strict-1",
    )
    schema = StrictPayload.model_json_schema()

    # 1. OutputPolicy nulling a required non-optional field via model_copy(update=...) must fail as INTERNAL_ERROR.
    class NullRequiredPolicy:
        def apply(self, result: BaseModel, context: OutputContext) -> BaseModel:
            return result.model_copy(update={"alarm_id": None})

    base_model = StrictPayload(alarm_id="A-1", note="ok", result_meta=meta)
    for opt_schema in (None, schema):
        bad = build_success_result(
            base_model,
            expected_model=StrictPayload,
            request_id="req-strict-1",
            max_output_bytes=65536,
            output_policy=NullRequiredPolicy(),
            output_context=OutputContext(tool_name="t", request_id="req-strict-1", scope={}),
            output_schema=opt_schema,
        )
        assert bad.is_error is True
        assert bad.meta["app/tool_error"]["code"] == PublicErrorCode.INTERNAL_ERROR.value
        assert bad.meta["app/tool_error"]["execution_state"] == UpstreamExecutionState.COMPLETED.value

    # Optional field redaction still succeeds.
    class NullOptionalPolicy:
        def apply(self, result: BaseModel, context: OutputContext) -> BaseModel:
            return result.model_copy(update={"note": None})

    good = build_success_result(
        base_model,
        expected_model=StrictPayload,
        request_id="req-strict-1",
        max_output_bytes=65536,
        output_policy=NullOptionalPolicy(),
        output_context=OutputContext(tool_name="t", request_id="req-strict-1", scope={}),
        output_schema=schema,
    )
    assert good.is_error is False
    assert good.structured_content["note"] is None
    assert good.structured_content["alarm_id"] == "A-1"

    # 2. Unregistered subclass with extra fields must be rejected as INTERNAL_ERROR and never leak extra fields.
    leaky = LeakySubclass(alarm_id="A-2", note="ok", result_meta=meta, secret_field="top-secret")
    for opt_schema in (None, schema):
        rejected = build_success_result(
            leaky,
            expected_model=StrictPayload,
            request_id="req-strict-1",
            max_output_bytes=65536,
            output_schema=opt_schema,
        )
        assert rejected.is_error is True
        assert rejected.structured_content is None
        assert rejected.meta["app/tool_error"]["code"] == PublicErrorCode.INTERNAL_ERROR.value


def test_build_success_result_enforces_query_limits_row_overflow_and_reject_mode():
    from datetime import UTC, datetime

    from app.framework.integrations import (
        ListResult,
        PageInfo,
        PublicErrorCode,
        QueryLimits,
        ResultMeta,
        ResultSource,
        TruncationReason,
        UpstreamExecutionState,
    )
    from app.framework.mcp_service.results import build_success_result

    meta = ResultMeta(
        sources=[ResultSource(code="mes", name="MES")],
        data_time=None,
        generated_at=datetime.now(UTC),
        request_id="req-ql-1",
    )
    items = [_RuleAlarmItem(alarm_id=f"A-{i}", level=1, detail="ok") for i in range(4)]
    full_list = ListResult[_RuleAlarmItem](
        items=items,
        count=4,
        total=4,
        truncated=False,
        truncation_reason=None,
        page_info=None,
        result_meta=meta,
    )
    paginated_list = ListResult[_RuleAlarmItem](
        items=items,
        count=4,
        total=10,
        truncated=True,
        truncation_reason=TruncationReason.PAGINATION,
        page_info=PageInfo(has_next=True, next_cursor="c-4"),
        result_meta=meta,
    )

    # 1. overflow_mode="reject" rejects row count > max_rows with LIMIT_EXCEEDED.
    rejected_rows = build_success_result(
        full_list,
        expected_model=ListResult[_RuleAlarmItem],
        request_id="req-ql-1",
        max_output_bytes=65536,
        query_limits=QueryLimits(max_rows=2, overflow_mode="reject"),
    )
    assert rejected_rows.is_error is True
    assert rejected_rows.meta["app/tool_error"]["code"] == PublicErrorCode.LIMIT_EXCEEDED.value
    assert rejected_rows.meta["app/tool_error"]["execution_state"] == UpstreamExecutionState.COMPLETED.value

    # 2. overflow_mode="reject" also rejects an already-truncated list even when count <= max_rows.
    rejected_trunc = build_success_result(
        paginated_list,
        expected_model=ListResult[_RuleAlarmItem],
        request_id="req-ql-1",
        max_output_bytes=65536,
        query_limits=QueryLimits(max_rows=10, overflow_mode="reject"),
    )
    assert rejected_trunc.is_error is True
    assert rejected_trunc.meta["app/tool_error"]["code"] == PublicErrorCode.LIMIT_EXCEEDED.value

    # 3. overflow_mode="truncate" trims to max_rows with ROW_LIMIT, preserves total, keeps page_info=None.
    trimmed = build_success_result(
        full_list,
        expected_model=ListResult[_RuleAlarmItem],
        request_id="req-ql-1",
        max_output_bytes=65536,
        query_limits=QueryLimits(max_rows=2, overflow_mode="truncate"),
    )
    assert trimmed.is_error is False
    assert trimmed.structured_content["count"] == 2
    assert trimmed.structured_content["total"] == 4
    assert trimmed.structured_content["truncated"] is True
    assert trimmed.structured_content["truncation_reason"] == "row_limit"
    assert trimmed.structured_content["page_info"] is None

    # 4. Paginated list trimmed by max_rows clears unsafe next_cursor.
    trimmed_pag = build_success_result(
        paginated_list,
        expected_model=ListResult[_RuleAlarmItem],
        request_id="req-ql-1",
        max_output_bytes=65536,
        query_limits=QueryLimits(max_rows=2, overflow_mode="truncate"),
    )
    assert trimmed_pag.is_error is False
    assert trimmed_pag.structured_content["count"] == 2
    assert trimmed_pag.structured_content["total"] == 10
    assert trimmed_pag.structured_content["truncation_reason"] == "row_limit"
    assert trimmed_pag.structured_content["page_info"] == {"has_next": True, "next_cursor": None}

    # 5. Empty truncated list is rejected as INTERNAL_ERROR.
    empty_trunc = ListResult[_RuleAlarmItem](
        items=[],
        count=0,
        total=5,
        truncated=True,
        truncation_reason=TruncationReason.ROW_LIMIT,
        page_info=None,
        result_meta=meta,
    )
    bad_empty = build_success_result(
        empty_trunc,
        expected_model=ListResult[_RuleAlarmItem],
        request_id="req-ql-1",
        max_output_bytes=65536,
        query_limits=QueryLimits(max_rows=5, overflow_mode="truncate"),
    )
    assert bad_empty.is_error is True
    assert bad_empty.meta["app/tool_error"]["code"] == PublicErrorCode.INTERNAL_ERROR.value


def test_nacos_enabled_requires_allowed_hosts_to_cover_advertised_endpoint():
    from app.framework.mcp_service.config import load_mcp_service_settings

    base = {
        "AGENT_MCP_SERVICE_ENABLED": "true",
        "AGENT_MCP_DELEGATION_SECRET": "x" * 32,
        "AGENT_MCP_NACOS_ENABLED": "true",
        "AGENT_MCP_CONTRACT_VERSION": "1.0.0",
        "NACOS_BASE_URL": "http://127.0.0.1:8848",
        "AGENT_MCP_NACOS_PUBLIC_HOST": "10.20.30.40",
        "AGENT_MCP_NACOS_ENDPOINT_PORT": "9100",
        "AGENT_MCP_NACOS_ENDPOINT_SCHEME": "http",
    }

    # Missing advertised host in allowed_hosts (defaults to loopback only) must fail fast.
    with pytest.raises(ValueError, match="AGENT_MCP_ALLOWED_HOSTS"):
        load_mcp_service_settings(base, app_env="local", app_name="demo", api_prefix="/api", server_host="127.0.0.1", server_port=8000)

    # Exact host:port and wildcard host:* both pass.
    for allowed in ("10.20.30.40:9100", "10.20.30.40:*"):
        cfg = load_mcp_service_settings(
            {**base, "AGENT_MCP_ALLOWED_HOSTS": allowed},
            app_env="local",
            app_name="demo",
            api_prefix="/api",
            server_host="127.0.0.1",
            server_port=8000,
        )
        assert cfg.nacos_public_host == "10.20.30.40"

    # Bare hostname is accepted when using default port (http:80 / https:443), rejected on non-default port.
    with pytest.raises(ValueError, match="AGENT_MCP_ALLOWED_HOSTS"):
        load_mcp_service_settings(
            {**base, "AGENT_MCP_NACOS_PUBLIC_HOST": "mcp.internal", "AGENT_MCP_ALLOWED_HOSTS": "mcp.internal"},
            app_env="local",
            app_name="demo",
            api_prefix="/api",
            server_host="127.0.0.1",
            server_port=8000,
        )
    cfg_default = load_mcp_service_settings(
        {
            **base,
            "AGENT_MCP_NACOS_PUBLIC_HOST": "mcp.internal",
            "AGENT_MCP_NACOS_ENDPOINT_PORT": "443",
            "AGENT_MCP_NACOS_ENDPOINT_SCHEME": "https",
            "AGENT_MCP_ALLOWED_HOSTS": "mcp.internal",
        },
        app_env="local",
        app_name="demo",
        api_prefix="/api",
        server_host="127.0.0.1",
        server_port=8000,
    )
    assert cfg_default.nacos_endpoint_port == 443











