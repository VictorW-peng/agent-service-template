import asyncio
import contextvars
import pytest

from app.framework.integrations.context import (
    app_resources_context,
    current_resource,
    current_resources,
)
from app.framework.integrations.errors import (
    CapabilityDisabledError,
    CapabilityNotReadyError,
    CapabilityStartupError,
    UpstreamExecutionState,
)
from app.framework.integrations.policy import ExecutionPolicy
from app.framework.integrations.resources import (
    AppResources,
    CapabilityStatus,
    ResourceRegistry,
)


class _SyncClient:
    def __init__(self, name: str, events: list[str], *, fail_start: Exception | None = None,
                 fail_close: Exception | None = None):
        self.name = name
        self.events = events
        self.fail_start = fail_start
        self.fail_close = fail_close

    def start(self) -> None:
        self.events.append(f"start:{self.name}")
        if self.fail_start is not None:
            raise self.fail_start

    def close(self) -> None:
        self.events.append(f"close:{self.name}")
        if self.fail_close is not None:
            raise self.fail_close


class _AsyncClient:
    def __init__(self, name: str, events: list[str], *, fail_start: Exception | None = None,
                 fail_close: Exception | None = None):
        self.name = name
        self.events = events
        self.fail_start = fail_start
        self.fail_close = fail_close

    async def start(self) -> None:
        await asyncio.sleep(0)
        self.events.append(f"start:{self.name}")
        if self.fail_start is not None:
            raise self.fail_start

    async def close(self) -> None:
        await asyncio.sleep(0)
        self.events.append(f"close:{self.name}")
        if self.fail_close is not None:
            raise self.fail_close


def test_registry_validation_and_exposed_metadata():
    policy = ExecutionPolicy(timeout_seconds=15.0)
    resources = AppResources()
    registry = ResourceRegistry(resources, execution=policy, environment="local")
    assert registry.execution == policy
    assert registry.environment == "local"

    registry.register("mes.http", factory=lambda: _SyncClient("mes", []), required=True)
    with pytest.raises(ValueError):
        registry.register("mes.http", factory=lambda: _SyncClient("mes2", []), required=True)
    with pytest.raises(ValueError):
        registry.register("InvalidName", factory=lambda: _SyncClient("bad", []), required=True)

    async def async_factory():
        return _SyncClient("async", [])

    with pytest.raises(ValueError):
        registry.register("bad.async", factory=async_factory, required=True)  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        registry.register("bad.req", factory=lambda: _SyncClient("x", []), required="yes")  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        registry.register("bad.en", factory=lambda: _SyncClient("x", []), required=True, enabled=1)  # type: ignore[arg-type]


def test_resources_start_in_order_close_in_reverse_and_isolate_close_errors():
    events: list[str] = []
    resources = AppResources()
    registry = ResourceRegistry(resources, execution=ExecutionPolicy(), environment="test")
    disabled_constructed = False

    def disabled_factory():
        nonlocal disabled_constructed
        disabled_constructed = True
        return _SyncClient("disabled", events)

    registry.register("first.sync", factory=lambda: _SyncClient("first", events), required=True)
    registry.register(
        "second.async",
        factory=lambda: _AsyncClient("second", events, fail_close=RuntimeError("boom-secret")),
        required=True,
    )
    registry.register("third.disabled", factory=disabled_factory, required=False, enabled=False)
    registry.register("fourth.sync", factory=lambda: _SyncClient("fourth", events), required=False)

    # Before start: enabled resources are not ready; disabled resource raises CapabilityDisabledError.
    assert not resources.ready()
    assert resources.statuses() == {
        "first.sync": CapabilityStatus.CONFIGURED.value,
        "second.async": CapabilityStatus.CONFIGURED.value,
        "third.disabled": CapabilityStatus.DISABLED.value,
        "fourth.sync": CapabilityStatus.CONFIGURED.value,
    }
    with pytest.raises(CapabilityNotReadyError) as err_before:
        resources.get("first.sync")
    assert err_before.value.execution_state is UpstreamExecutionState.NOT_SENT
    assert "first.sync" not in str(err_before.value)

    with pytest.raises(CapabilityDisabledError) as err_dis:
        resources.get("third.disabled")
    assert err_dis.value.execution_state is UpstreamExecutionState.NOT_SENT
    assert "third.disabled" not in str(err_dis.value)

    asyncio.run(resources.start())
    assert not disabled_constructed
    assert events == ["start:first", "start:second", "start:fourth"]
    assert resources.ready() is True
    assert resources.statuses() == {
        "first.sync": "ready",
        "second.async": "ready",
        "third.disabled": "disabled",
        "fourth.sync": "ready",
    }
    assert isinstance(resources.get("first.sync"), _SyncClient)
    assert isinstance(resources.get("second.async"), _AsyncClient)

    asyncio.run(resources.close())
    assert events == [
        "start:first", "start:second", "start:fourth",
        "close:fourth", "close:second", "close:first",
    ]
    assert resources.ready() is False
    with pytest.raises(CapabilityNotReadyError):
        resources.get("first.sync")


def test_required_startup_failure_rolls_back_in_reverse_and_hides_credentials():
    events: list[str] = []
    resources = AppResources()
    registry = ResourceRegistry(resources, execution=ExecutionPolicy(), environment="production")
    secret = "postgres://admin:super_secret_pw@db.internal/mes"

    registry.register("r1.client", factory=lambda: _SyncClient("r1", events), required=True)
    registry.register("r2.client", factory=lambda: _AsyncClient("r2", events), required=True)
    registry.register(
        "r3.broken",
        factory=lambda: _AsyncClient("r3", events, fail_start=RuntimeError(f"failed {secret}")),
        required=True,
    )
    registry.register("r4.never", factory=lambda: _SyncClient("r4", events), required=False)

    with pytest.raises(CapabilityStartupError) as exc_info:
        asyncio.run(resources.start())

    err = exc_info.value
    assert err.execution_state is UpstreamExecutionState.NOT_SENT
    assert secret not in str(err)
    assert "r3.broken" not in str(err)
    assert err.__cause__ is None
    # r3 itself was closed after failing start, then r2 and r1 rolled back in reverse order; r4 never started.
    assert events == ["start:r1", "start:r2", "start:r3", "close:r3", "close:r2", "close:r1"]
    assert resources.ready() is False
    assert resources.statuses()["r3.broken"] == "error"


def test_optional_startup_failure_marks_error_and_allows_app_to_be_ready():
    events: list[str] = []
    resources = AppResources()
    registry = ResourceRegistry(resources, execution=ExecutionPolicy(), environment="local")
    secret = "token=top-secret-999"

    registry.register("core.mes", factory=lambda: _SyncClient("core", events), required=True)
    registry.register(
        "opt.fdc",
        factory=lambda: _AsyncClient("opt", events, fail_start=RuntimeError(secret)),
        required=False,
    )

    asyncio.run(resources.start())
    assert resources.ready() is True
    assert resources.statuses() == {"core.mes": "ready", "opt.fdc": "error"}
    assert isinstance(resources.get("core.mes"), _SyncClient)

    with pytest.raises(CapabilityStartupError) as exc_info:
        resources.get("opt.fdc")
    assert exc_info.value.execution_state is UpstreamExecutionState.NOT_SENT
    assert secret not in str(exc_info.value)
    assert "opt.fdc" not in str(exc_info.value)

    asyncio.run(resources.close())
    assert events == ["start:core", "start:opt", "close:opt", "close:core"]


def test_resource_access_during_close_raises_not_ready_and_marks_unready():
    closing_entered = asyncio.Event()
    release_close = asyncio.Event()

    class _SlowCloseClient:
        async def start(self) -> None:
            return None

        async def close(self) -> None:
            closing_entered.set()
            await release_close.wait()

    async def exercise() -> None:
        resources = AppResources()
        registry = ResourceRegistry(resources, execution=ExecutionPolicy(), environment="local")
        registry.register("slow.client", factory=_SlowCloseClient, required=True)
        await resources.start()
        assert resources.ready() is True

        close_task = asyncio.create_task(resources.close())
        await closing_entered.wait()
        try:
            assert resources.ready() is False
            with pytest.raises(CapabilityNotReadyError) as err:
                resources.get("slow.client")
            assert err.value.execution_state is UpstreamExecutionState.NOT_SENT
            assert "slow.client" not in str(err.value)
        finally:
            release_close.set()
            await close_task

    asyncio.run(exercise())


def test_app_resources_context_binds_and_revokes_copied_contexts():
    resources = AppResources()
    registry = ResourceRegistry(resources, execution=ExecutionPolicy(), environment="local")
    client = _SyncClient("mes", [])
    registry.register("mes.http", factory=lambda: client, required=True)
    asyncio.run(resources.start())

    assert current_resources() is None
    with pytest.raises(CapabilityNotReadyError):
        current_resource("mes.http")

    copied: contextvars.Context | None = None
    with app_resources_context(resources):
        assert current_resources() is resources
        assert current_resource("mes.http") is client
        copied = contextvars.copy_context()

    assert current_resources() is None
    assert copied is not None
    assert copied.run(current_resources) is None
    with pytest.raises(CapabilityNotReadyError):
        copied.run(current_resource, "mes.http")


def test_public_extensions_export_all_ticket_01_integration_symbols():
    from app import extensions

    expected = {
        "CapabilityDisabledError",
        "CapabilityNotReadyError",
        "CapabilityStartupError",
        "CapabilityStatus",
        "CapabilityUnavailableError",
        "DependencyError",
        "DependencyErrorCode",
        "ExecutionPolicy",
        "ManagedClient",
        "PublicErrorCode",
        "ResourceRegistry",
        "UpstreamExecutionState",
        "current_resource",
        "resource_for",
    }
    assert expected <= set(extensions.__all__)
    for symbol in expected:
        assert hasattr(extensions, symbol)


def test_validate_business_rejects_invalid_resources_callback():
    from dataclasses import replace
    from app.bootstrap import application, create_app

    async def async_register(registry):
        return None

    class AsyncCallable:
        async def __call__(self, registry):
            return None

    for bad in (123, async_register, AsyncCallable(), lambda: None, lambda a, b: None):
        with pytest.raises(ValueError, match=r"app\.business\.application\.resources"):
            create_app(business=replace(application, resources=bad))  # type: ignore[arg-type]


@pytest.mark.parametrize(("key", "bad_value"), [
    ("AGENT_SHUTDOWN_TIMEOUT_SECONDS", "61"),
    ("AGENT_SHUTDOWN_TIMEOUT_SECONDS", "secret-bad"),
    ("AGENT_INTEGRATION_TIMEOUT_SECONDS", "0"),
    ("AGENT_INTEGRATION_HTTP_MAX_CONCURRENCY", "101"),
    ("AGENT_INTEGRATION_BLOCKING_MAX_WORKERS", "33"),
    ("AGENT_INTEGRATION_QUERY_MAX_ROWS", "1001"),
    ("AGENT_INTEGRATION_HTTP_MAX_RESPONSE_BYTES", "10485761"),
])
def test_startup_and_check_production_reject_invalid_integration_env(monkeypatch, tmp_path, key, bad_value):
    from dataclasses import replace
    from fastapi.testclient import TestClient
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
    monkeypatch.setenv("DATABASE_USERNAME", "fixture")
    monkeypatch.setenv("DATABASE_PASSWORD", "test-secret")
    monkeypatch.setenv(key, bad_value)

    with pytest.raises(CheckError) as check_err:
        bootstrap.check_production("fixture", "1.2.3")
    assert key in str(check_err.value)
    assert "secret-bad" not in str(check_err.value)

    with pytest.raises(ValueError, match=key):
        with TestClient(bootstrap.create_app(business=business)):
            pytest.fail("app startup should fail on invalid integration config")


def test_app_health_and_resource_lifecycle_for_default_optional_required_and_shutting_down():
    from dataclasses import replace
    from app.bootstrap import application
    from support.runs import with_model

    # 1. Zero-resource default assistant remains 100% compatible.
    with with_model(None, business=application) as client:
        resp = client.get("/api/health")
        assert resp.status_code == 200
        body = resp.json()
        assert body["status"] == "ok"
        assert body["model_configured"] is True
        assert body["resources"] == {}

        # Setting shutting_down switches /api/health to HTTP 503 immediately.
        client.app.state.shutting_down = True
        draining = client.get("/api/health")
        assert draining.status_code == 503
        assert draining.json()["status"] == "unavailable"
        assert draining.json()["resources"] == {}

    # 2. Required ready + optional error + disabled -> HTTP 200, reverse close isolates failures.
    events: list[str] = []

    def register_mixed(registry: ResourceRegistry):
        assert registry.environment in ("local", "test", "production")
        assert isinstance(registry.execution, ExecutionPolicy)
        registry.register("core.mes", factory=lambda: _SyncClient("core", events), required=True)
        registry.register(
            "opt.fdc",
            factory=lambda: _AsyncClient("opt", events, fail_start=RuntimeError("opt-secret-pw")),
            required=False,
        )
        registry.register("legacy.sdk", factory=lambda: _SyncClient("legacy", events), required=False, enabled=False)
        registry.register(
            "tail.cache",
            factory=lambda: _SyncClient("tail", events, fail_close=RuntimeError("close-fail")),
            required=True,
        )

    with with_model(None, business=replace(application, resources=register_mixed)) as client:
        resp = client.get("/api/health")
        assert resp.status_code == 200
        body = resp.json()
        assert body["status"] == "ok"
        assert body["resources"] == {
            "core.mes": "ready",
            "opt.fdc": "error",
            "legacy.sdk": "disabled",
            "tail.cache": "ready",
        }
        assert "opt-secret-pw" not in resp.text
    assert events == [
        "start:core", "start:opt", "close:opt", "start:tail",
        "close:tail", "close:core",
    ]

    # 3. Required resource disabled -> HTTP 503 (required resource not ready).
    def register_required_disabled(registry: ResourceRegistry):
        registry.register("core.mes", factory=lambda: _SyncClient("core", []), required=True, enabled=False)

    with with_model(None, business=replace(application, resources=register_required_disabled)) as client:
        resp = client.get("/api/health")
        assert resp.status_code == 503
        body = resp.json()
        assert body["status"] == "unavailable"
        assert body["resources"] == {"core.mes": "disabled"}

    # 4. Required resource startup failure -> rollback and block startup.
    rollback_events: list[str] = []

    def register_required_broken(registry: ResourceRegistry):
        registry.register("first.ok", factory=lambda: _SyncClient("first", rollback_events), required=True)
        registry.register(
            "second.broken",
            factory=lambda: _AsyncClient("second", rollback_events, fail_start=RuntimeError("dsn://user:pw@host")),
            required=True,
        )

    with pytest.raises(CapabilityStartupError) as err:
        with with_model(None, business=replace(application, resources=register_required_broken)):
            pytest.fail("startup must fail when required resource fails")
    assert "dsn://user:pw@host" not in str(err.value)
    assert "second.broken" not in str(err.value)
    assert rollback_events == ["start:first", "start:second", "close:second", "close:first"]


def test_check_health_probe_accepts_200_with_resources_and_rejects_503(monkeypatch):
    import json
    from http.server import BaseHTTPRequestHandler, HTTPServer
    from threading import Thread
    from app.framework.config import health, settings

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(self.server.status)
            self.end_headers()
            self.wfile.write(json.dumps(self.server.body).encode())

        def log_message(self, format, *args):
            return

    monkeypatch.setattr(settings, "PROJECT", {"name": "fixture", "version": "1.0.0"})
    with HTTPServer(("127.0.0.1", 0), Handler) as server:
        server.status = 200
        server.body = {
            "status": "ok",
            "app": "fixture",
            "version": "1.0.0",
            "model_configured": True,
            "template_version": "0.2.0",
            "resources": {"core.mes": "ready", "opt.fdc": "error"},
        }
        thread = Thread(target=server.serve_forever, args=(0.01,))
        thread.start()
        try:
            health.check_health("127.0.0.1", str(server.server_port), "fixture", "1.0.0")
            server.status = 503
            server.body["status"] = "unavailable"
            with pytest.raises(health.CheckError, match="HTTP 503"):
                health.check_health("127.0.0.1", str(server.server_port), "fixture", "1.0.0")
        finally:
            server.shutdown()
            thread.join()


def test_cross_layer_resource_sharing_and_multi_app_isolation():
    import json
    from dataclasses import replace
    from fastapi import APIRouter, Request
    from app.bootstrap import application
    from app.extensions import (
        ReadOnly,
        RunHooks,
        current_resource as public_current_resource,
        direct_tool,
        resource_for,
        tool_policy,
    )
    from support.runs import find_first, model_stream, wait_run, with_model

    class _TagClient:
        def __init__(self, tag: str):
            self.tag = tag
            self.started = False

        def start(self) -> None:
            self.started = True

        def close(self) -> None:
            self.started = False

    def make_app_business(tag: str, seen: dict[str, int]):
        router = APIRouter()

        @router.get("/resource-id")
        async def get_resource_id(request: Request):
            client = resource_for(request, "mes.client")
            seen["router"] = id(client)
            return {"tag": client.tag, "id": id(client)}

        @direct_tool(operation=ReadOnly(), public_result=lambda value: value)
        async def direct_async_probe() -> dict:
            client = public_current_resource("mes.client")
            seen["direct_async"] = id(client)
            return {"tag": client.tag, "id": id(client)}

        @direct_tool(operation=ReadOnly(), public_result=lambda value: value)
        def direct_sync_probe() -> dict:
            client = public_current_resource("mes.client")
            seen["direct_sync"] = id(client)
            return {"tag": client.tag, "id": id(client)}

        @tool_policy(ReadOnly())
        async def local_async_probe() -> dict:
            client = public_current_resource("mes.client")
            seen["local_async"] = id(client)
            return {"tag": client.tag, "id": id(client)}

        @tool_policy(ReadOnly())
        def local_sync_probe() -> dict:
            client = public_current_resource("mes.client")
            seen["local_sync"] = id(client)
            return {"tag": client.tag, "id": id(client)}

        captured_run = []

        def bind(run):
            captured_run.append(run)
            seen["bind"] = id(run.resource("mes.client"))

            async def after_result(_result):
                seen["after_result"] = id(run.resource("mes.client"))

            return RunHooks(after_result=after_result)

        def register(registry: ResourceRegistry):
            registry.register("mes.client", factory=lambda: _TagClient(tag), required=True)

        business = replace(
            application,
            resources=register,
            router=router,
            bind=bind,
            local_tools=(direct_async_probe, direct_sync_probe, local_async_probe, local_sync_probe),
        )
        return business, captured_run

    seen_a: dict[str, int] = {}
    seen_b: dict[str, int] = {}
    biz_a, runs_a = make_app_business("app-a", seen_a)
    biz_b, _ = make_app_business("app-b", seen_b)

    step = 0

    @find_first("direct_async_probe", "direct_sync_probe", "local_async_probe")
    def respond(request):
        nonlocal step
        step += 1
        if step == 1:
            calls = [
                {"index": 0, "id": "c1", "type": "function",
                 "function": {"name": "direct_async_probe", "arguments": "{}"}},
                {"index": 1, "id": "c2", "type": "function",
                 "function": {"name": "direct_sync_probe", "arguments": "{}"}},
                {"index": 2, "id": "c3", "type": "function",
                 "function": {"name": "local_async_probe", "arguments": "{}"}},
            ]
            return model_stream({"role": "assistant", "tool_calls": calls}, "tool_calls")
        if step == 2:
            return model_stream({"role": "assistant", "tool_calls": [
                {"index": 0, "id": "find-sync", "type": "function",
                 "function": {"name": "discover_capabilities",
                              "arguments": json.dumps({"mode": "find", "kind": "tool", "query": "local_sync_probe"})}},
            ]}, "tool_calls")
        if step == 3:
            return model_stream({"role": "assistant", "tool_calls": [
                {"index": 0, "id": "c4", "type": "function",
                 "function": {"name": "local_sync_probe", "arguments": "{}"}},
            ]}, "tool_calls")
        return model_stream({"content": "done"}, "stop")

    with with_model(None, business=biz_b) as client_b, with_model(respond, business=biz_a) as client_a:
        res_a = client_a.get("/api/business/resource-id")
        res_b = client_b.get("/api/business/resource-id")
        assert res_a.status_code == 200
        assert res_b.status_code == 200
        assert res_a.json()["tag"] == "app-a"
        assert res_b.json()["tag"] == "app-b"
        assert res_a.json()["id"] != res_b.json()["id"]

        rid = client_a.post("/api/runs", json={"input": "check resources"}).json()["run_id"]
        final = wait_run(client_a, rid)
        assert final["status"] == "completed"

        expected_id = res_a.json()["id"]
        assert seen_a == {
            "router": expected_id,
            "bind": expected_id,
            "direct_async": expected_id,
            "direct_sync": expected_id,
            "local_async": expected_id,
            "local_sync": expected_id,
            "after_result": expected_id,
        }
        assert seen_b == {"router": res_b.json()["id"]}
        assert seen_a["router"] != seen_b["router"]

        # Inactive run rejects Run.resource(...)
        assert len(runs_a) == 1
        with pytest.raises(RuntimeError):
            runs_a[0].resource("mes.client")


def test_app_resources_start_cancellation_rolls_back_started_and_partial_clients():
    events: list[str] = []

    class _StartedClient:
        def __init__(self, tag: str) -> None:
            self._tag = tag

        async def start(self) -> None:
            events.append(f"{self._tag}:start")

        async def close(self) -> None:
            events.append(f"{self._tag}:close")

    class _CancellingClient:
        async def start(self) -> None:
            events.append("r2:start")
            raise asyncio.CancelledError()

        async def close(self) -> None:
            events.append("r2:close")

    async def exercise() -> None:
        resources = AppResources()
        registry = ResourceRegistry(resources, execution=ExecutionPolicy(), environment="local")
        registry.register("mes.r1", factory=lambda: _StartedClient("r1"), required=True)
        registry.register("mes.r2", factory=_CancellingClient, required=False)

        with pytest.raises(asyncio.CancelledError):
            await resources.start()

        assert events == ["r1:start", "r2:start", "r2:close", "r1:close"]
        assert resources.statuses() == {"mes.r1": "configured", "mes.r2": "configured"}

    asyncio.run(exercise())

