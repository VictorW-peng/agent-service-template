"""Fast unit tests for embedded MCP service declarations, config, precheck, and store port."""
from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta, timezone

import pytest
from pydantic import BaseModel, ValidationError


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
    monkeypatch.setenv("POSTGRESQL_DATABASE_URL", "postgresql+asyncpg://user:test-secret@db.invalid/app")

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


