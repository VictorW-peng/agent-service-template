import asyncio
import contextvars
import threading
import time

import pytest

from app.framework.integrations.blocking import BlockingExecutor


def test_blocking_executor_copies_contextvars_and_tracks_active_workers():
    tag: contextvars.ContextVar[str] = contextvars.ContextVar("tag", default="unset")
    started = threading.Event()
    release = threading.Event()

    async def exercise() -> None:
        executor = BlockingExecutor(max_workers=2, name="sdk")
        assert executor.max_workers == 2
        assert executor.name == "sdk"
        assert executor.active_count == 0

        token = tag.set("from-caller")
        try:
            def worker() -> str:
                started.set()
                release.wait(timeout=5.0)
                return tag.get()

            fut = executor.submit(worker)
        finally:
            tag.reset(token)

        assert await asyncio.to_thread(started.wait, 2.0)
        assert executor.active_count == 1

        idle_task = asyncio.create_task(executor.wait_idle())
        await asyncio.sleep(0.02)
        assert not idle_task.done()

        release.set()
        result = await asyncio.wrap_future(fut)
        assert result == "from-caller"
        await asyncio.wait_for(idle_task, timeout=2.0)
        assert executor.active_count == 0
        await executor.aclose()

    asyncio.run(exercise())


def test_blocking_executor_aclose_is_non_blocking_and_rejects_new_submissions():
    started = threading.Event()
    release = threading.Event()

    async def exercise() -> None:
        executor = BlockingExecutor(max_workers=1, name="slow")

        def slow_job() -> str:
            started.set()
            release.wait(timeout=5.0)
            return "done"

        fut = executor.submit(slow_job)
        assert await asyncio.to_thread(started.wait, 2.0)

        t0 = time.monotonic()
        await executor.aclose()
        elapsed = time.monotonic() - t0
        assert elapsed < 0.5
        assert executor.is_closed is True

        with pytest.raises(RuntimeError):
            executor.submit(lambda: 1)

        release.set()
        assert await asyncio.wrap_future(fut) == "done"
        await asyncio.wait_for(executor.wait_idle(), timeout=2.0)
        assert executor.active_count == 0

    asyncio.run(exercise())


def test_blocking_executor_rejects_invalid_configuration():
    for bad in (0, -1, 33, True, "2"):
        with pytest.raises(ValueError):
            BlockingExecutor(max_workers=bad)  # type: ignore[arg-type]
    for bad_name in ("", "   ", 123):
        with pytest.raises(ValueError):
            BlockingExecutor(max_workers=2, name=bad_name)  # type: ignore[arg-type]


def test_call_runner_budget_can_only_shrink_and_supports_sync_and_async_contexts():
    from app.framework.integrations.errors import (
        DependencyError,
        DependencyErrorCode,
        UpstreamExecutionState,
    )
    from app.framework.integrations.policy import ExecutionPolicy
    from app.framework.integrations.runner import CallRunner

    async def exercise() -> None:
        runner = CallRunner(ExecutionPolicy(timeout_seconds=10.0), name="mes")

        with runner.budget(0.5):
            outer_rem = runner.remaining_budget()
            assert 0.0 < outer_rem <= 0.5
            # Inner larger budget cannot extend outer remaining time.
            with runner.budget(5.0):
                assert runner.remaining_budget() <= outer_rem + 0.01
            # Inner smaller budget shrinks remaining time.
            async with runner.budget(0.1):
                assert runner.remaining_budget() <= 0.1 + 0.01
            # Exiting inner restores outer remaining time (not extended).
            assert runner.remaining_budget() <= outer_rem + 0.01

        # Shared across two distinct CallRunner instances.
        other = CallRunner(ExecutionPolicy(timeout_seconds=10.0), name="fdc")
        async with runner.budget(0.08):
            await asyncio.sleep(0.09)
            called = False

            async def op() -> str:
                nonlocal called
                called = True
                return "ok"

            with pytest.raises(DependencyError) as exc_info:
                await other.run_async(op)
            assert not called
            assert exc_info.value.code is DependencyErrorCode.DEPENDENCY_TIMEOUT
            assert exc_info.value.execution_state is UpstreamExecutionState.NOT_SENT

        for bad in (0, -1, float("nan"), float("inf"), True, "1"):
            with pytest.raises(ValueError):
                with runner.budget(bad):  # type: ignore[arg-type]
                    pass

    asyncio.run(exercise())


def test_call_runner_async_concurrency_queue_timeout_and_factory_after_slot():
    from app.framework.integrations.errors import (
        DependencyError,
        DependencyErrorCode,
        UpstreamExecutionState,
    )
    from app.framework.integrations.policy import ExecutionPolicy
    from app.framework.integrations.runner import CallRunner

    async def exercise() -> None:
        policy = ExecutionPolicy(
            timeout_seconds=5.0,
            async_max_concurrency=1,
            queue_max_size=1,
            queue_timeout_ms=60,
        )
        runner = CallRunner(policy, name="mes")
        first_entered = asyncio.Event()
        release_first = asyncio.Event()
        factory_calls: list[str] = []

        def make_op(tag: str, wait_event: asyncio.Event | None = None):
            def factory():
                factory_calls.append(tag)

                async def coro() -> str:
                    if tag == "first":
                        first_entered.set()
                    if wait_event is not None:
                        await wait_event.wait()
                    return tag

                return coro()

            return factory

        t1 = asyncio.create_task(runner.run_async(make_op("first", release_first)))
        await first_entered.wait()
        assert factory_calls == ["first"]

        # Second call queues (queue size 1) and must NOT call factory while waiting for slot.
        t2 = asyncio.create_task(runner.run_async(make_op("second")))
        await asyncio.sleep(0.01)
        assert factory_calls == ["first"]

        # Third call overflows queue -> immediate CONCURRENCY_EXCEEDED / NOT_SENT without calling factory.
        with pytest.raises(DependencyError) as overflow_err:
            await runner.run_async(make_op("third"))
        assert overflow_err.value.code is DependencyErrorCode.CONCURRENCY_EXCEEDED
        assert overflow_err.value.execution_state is UpstreamExecutionState.NOT_SENT
        assert factory_calls == ["first"]

        # Let second call hit queue_timeout_ms -> CONCURRENCY_EXCEEDED / NOT_SENT without calling factory.
        with pytest.raises(DependencyError) as qtimeout_err:
            await t2
        assert qtimeout_err.value.code is DependencyErrorCode.CONCURRENCY_EXCEEDED
        assert qtimeout_err.value.execution_state is UpstreamExecutionState.NOT_SENT
        assert factory_calls == ["first"]

        # Queue a fourth call and release first before queue timeout -> factory runs only after slot granted.
        t4 = asyncio.create_task(runner.run_async(make_op("fourth")))
        await asyncio.sleep(0.01)
        assert factory_calls == ["first"]
        release_first.set()
        assert await t1 == "first"
        assert await t4 == "fourth"
        assert factory_calls == ["first", "fourth"]

    asyncio.run(exercise())


def test_call_runner_async_timeout_after_start_marks_unknown():
    from app.framework.integrations.errors import (
        DependencyError,
        DependencyErrorCode,
        UpstreamExecutionState,
    )
    from app.framework.integrations.policy import ExecutionPolicy
    from app.framework.integrations.runner import CallRunner

    async def exercise() -> None:
        runner = CallRunner(ExecutionPolicy(timeout_seconds=0.06), name="slow")
        started = asyncio.Event()
        cancelled = False

        async def slow_op() -> str:
            nonlocal cancelled
            started.set()
            try:
                await asyncio.sleep(5.0)
                return "never"
            except asyncio.CancelledError:
                cancelled = True
                raise

        with pytest.raises(DependencyError) as exc_info:
            await runner.run_async(slow_op)
        assert started.is_set()
        assert cancelled is True
        assert exc_info.value.code is DependencyErrorCode.DEPENDENCY_TIMEOUT
        assert exc_info.value.execution_state is UpstreamExecutionState.UNKNOWN

    asyncio.run(exercise())


def test_call_runner_blocking_late_thread_retains_slot_and_finish_with_defers_cleanup():
    from app.framework.integrations.errors import (
        DependencyError,
        DependencyErrorCode,
        UpstreamExecutionState,
    )
    from app.framework.integrations.policy import ExecutionPolicy
    from app.framework.integrations.runner import CallRunner

    async def exercise() -> None:
        policy = ExecutionPolicy(
            timeout_seconds=5.0,
            blocking_max_workers=1,
            queue_max_size=0,
            queue_timeout_ms=0,
        )
        runner = CallRunner(policy, name="sync-sdk")
        entered = threading.Event()
        release = threading.Event()
        finalized = asyncio.Event()
        finalizer_calls = 0

        def slow_sdk() -> str:
            entered.set()
            release.wait(timeout=5.0)
            return "late-result"

        t0 = time.monotonic()
        with pytest.raises(DependencyError) as timeout_err:
            with runner.budget(0.08):
                await runner.run_blocking(slow_sdk)
        elapsed = time.monotonic() - t0
        # Caller returns promptly upon timeout with UNKNOWN state.
        assert elapsed < 0.5
        assert entered.is_set()
        assert timeout_err.value.code is DependencyErrorCode.DEPENDENCY_TIMEOUT
        assert timeout_err.value.execution_state is UpstreamExecutionState.UNKNOWN
        # Slot MUST remain held while late worker thread is still running!
        assert runner.active_count == 1

        # A new blocking call must be rejected with CONCURRENCY_EXCEEDED / NOT_SENT.
        with pytest.raises(DependencyError) as busy_err:
            await runner.run_blocking(lambda: "second")
        assert busy_err.value.code is DependencyErrorCode.CONCURRENCY_EXCEEDED
        assert busy_err.value.execution_state is UpstreamExecutionState.NOT_SENT

        # Register deferred finalizer via finish_with while thread is still active.
        async def cleanup() -> None:
            nonlocal finalizer_calls
            finalizer_calls += 1
            finalized.set()

        await runner.finish_with(cleanup)
        await asyncio.sleep(0.02)
        assert finalizer_calls == 0
        assert not finalized.is_set()

        # Once the late worker thread finally finishes, the slot releases and finalizer runs automatically.
        release.set()
        await asyncio.wait_for(finalized.wait(), timeout=2.0)
        assert finalizer_calls == 1
        assert runner.active_count == 0

    asyncio.run(exercise())


def test_call_runner_blocking_cancel_before_start_releases_slot_and_marks_not_sent():
    from app.framework.integrations.errors import (
        DependencyError,
        DependencyErrorCode,
        UpstreamExecutionState,
    )
    from app.framework.integrations.policy import ExecutionPolicy
    from app.framework.integrations.runner import CallRunner

    async def exercise() -> None:
        # 2 concurrency slots, but executor has 1 worker so second submitted future queues inside ThreadPoolExecutor
        # (Wait: CallRunner sets executor max_workers=blocking_max_workers. Test both:
        #  1) budget expires while waiting in CallRunner queue -> NOT_SENT;
        #  2) caller cancels while running -> slot retained until thread finishes;
        #  3) finish_with when idle runs immediately.)
        policy = ExecutionPolicy(
            timeout_seconds=5.0,
            blocking_max_workers=1,
            queue_max_size=1,
            queue_timeout_ms=500,
        )
        runner = CallRunner(policy, name="sdk-cancel")
        entered = threading.Event()
        release = threading.Event()

        def hold_worker() -> str:
            entered.set()
            release.wait(timeout=5.0)
            return "held"

        t1 = asyncio.create_task(runner.run_blocking(hold_worker))
        assert await asyncio.to_thread(entered.wait, 2.0)

        # Second call waits in queue with short budget (smaller than queue_timeout_ms) -> DEPENDENCY_TIMEOUT / NOT_SENT.
        called = False

        def never_run() -> str:
            nonlocal called
            called = True
            return "never"

        with pytest.raises(DependencyError) as exc_info:
            with runner.budget(0.05):
                await runner.run_blocking(never_run)
        assert not called
        assert exc_info.value.code is DependencyErrorCode.DEPENDENCY_TIMEOUT
        assert exc_info.value.execution_state is UpstreamExecutionState.NOT_SENT

        # Cancel t1 while thread is already executing -> t1 raises CancelledError, slot stays held until release.
        t1.cancel()
        with pytest.raises(asyncio.CancelledError):
            await t1
        assert runner.active_count == 1

        release.set()
        # Wait until background thread completes and slot returns.
        deadline = time.monotonic() + 2.0
        while runner.active_count > 0 and time.monotonic() < deadline:
            await asyncio.sleep(0.01)
        assert runner.active_count == 0

        # Next call succeeds once slot is back!
        assert await runner.run_blocking(lambda: "ok") == "ok"

        # finish_with when idle executes immediately.
        ran = False

        def sync_finalizer() -> None:
            nonlocal ran
            ran = True

        await runner.finish_with(sync_finalizer)
        assert ran is True

    asyncio.run(exercise())


def test_call_runner_blocking_future_cancel_succeeds_returns_not_sent():
    """When a submitted future is cancelled before any worker thread starts it, slot releases and NOT_SENT is raised."""
    from concurrent.futures import Future
    from app.framework.integrations.errors import (
        DependencyError,
        DependencyErrorCode,
        UpstreamExecutionState,
    )
    from app.framework.integrations.policy import ExecutionPolicy
    from app.framework.integrations.runner import CallRunner

    class _PendingOnlyExecutor:
        def __init__(self) -> None:
            self.futures: list[Future[object]] = []

        def submit(self, fn, *args, **kwargs):
            fut: Future[object] = Future()
            self.futures.append(fut)
            return fut

        def close(self, *, wait: bool = False) -> None:
            return None

    async def exercise() -> None:
        runner = CallRunner(ExecutionPolicy(timeout_seconds=5.0, blocking_max_workers=1), name="pending")
        fake = _PendingOnlyExecutor()
        runner._blocking_executor = fake  # type: ignore[assignment]

        with pytest.raises(DependencyError) as exc_info:
            with runner.budget(0.04):
                await runner.run_blocking(lambda: "never-picked-up")

        assert exc_info.value.code is DependencyErrorCode.DEPENDENCY_TIMEOUT
        assert exc_info.value.execution_state is UpstreamExecutionState.NOT_SENT
        assert fake.futures[0].cancelled() is True
        assert runner.active_count == 0

    asyncio.run(exercise())


def test_execution_supervisor_stops_admission_wakes_waiters_drains_and_cancels_on_timeout():
    from app.framework.integrations.errors import (
        DependencyError,
        DependencyErrorCode,
        UpstreamExecutionState,
    )
    from app.framework.integrations.policy import ExecutionPolicy
    from app.framework.integrations.runner import CallRunner, ExecutionSupervisor

    async def exercise_drain_within_budget() -> None:
        supervisor = ExecutionSupervisor(shutdown_timeout=2.0)
        policy = ExecutionPolicy(
            timeout_seconds=5.0,
            async_max_concurrency=1,
            queue_max_size=2,
            queue_timeout_ms=2000,
        ).with_supervisor(supervisor)
        # Auto-attaches to supervisor via policy._supervisor.
        runner = CallRunner(policy, name="mes")

        started = asyncio.Event()
        release = asyncio.Event()

        async def inflight_op() -> str:
            started.set()
            await release.wait()
            return "finished"

        t_active = asyncio.create_task(runner.run_async(inflight_op))
        await started.wait()

        # Queue a waiter while active call holds the slot.
        t_queued = asyncio.create_task(runner.run_async(lambda: asyncio.sleep(0)))
        await asyncio.sleep(0.01)

        # Start shutdown: immediately rejects queued waiter and new admissions.
        shutdown_task = asyncio.create_task(supervisor.shutdown(timeout_seconds=1.0))
        with pytest.raises(DependencyError) as queued_err:
            await t_queued
        assert queued_err.value.code is DependencyErrorCode.DEPENDENCY_UNAVAILABLE
        assert queued_err.value.execution_state is UpstreamExecutionState.NOT_SENT

        with pytest.raises(DependencyError) as new_err:
            await runner.run_async(lambda: asyncio.sleep(0))
        assert new_err.value.code is DependencyErrorCode.DEPENDENCY_UNAVAILABLE
        assert new_err.value.execution_state is UpstreamExecutionState.NOT_SENT

        # Active call still runs and completes cleanly within shutdown budget.
        assert not shutdown_task.done()
        release.set()
        assert await t_active == "finished"
        await asyncio.wait_for(shutdown_task, timeout=1.0)

    async def exercise_cancel_after_timeout() -> None:
        supervisor = ExecutionSupervisor(shutdown_timeout=5.0)
        policy = ExecutionPolicy(timeout_seconds=5.0, async_max_concurrency=2).with_supervisor(supervisor)
        runner = CallRunner(policy, name="slow-async")

        started = asyncio.Event()
        cancelled = False

        async def stuck_async() -> str:
            nonlocal cancelled
            started.set()
            try:
                await asyncio.sleep(10.0)
                return "never"
            except asyncio.CancelledError:
                cancelled = True
                raise

        t_stuck = asyncio.create_task(runner.run_async(stuck_async))
        await started.wait()

        t0 = time.monotonic()
        await supervisor.shutdown(timeout_seconds=0.06)
        elapsed = time.monotonic() - t0
        assert elapsed < 0.5
        assert cancelled is True
        with pytest.raises(asyncio.CancelledError):
            await t_stuck

    asyncio.run(exercise_drain_within_budget())
    asyncio.run(exercise_cancel_after_timeout())


def test_bootstrap_lifespan_wires_supervisor_and_drains_before_closing_resources():
    from dataclasses import replace
    from app.bootstrap import application
    from app.framework.integrations.runner import CallRunner, ExecutionSupervisor
    from support.runs import with_model

    events: list[str] = []
    captured: dict[str, object] = {}

    class _ManagedRunnerResource:
        def __init__(self, policy):
            self.runner = CallRunner(policy, name="res-runner")

        async def start(self) -> None:
            events.append("resource:start")

        async def close(self) -> None:
            events.append(f"resource:close:stopping={self.runner._stopping}")
            await self.runner.finish_with(lambda: events.append("resource:finalized"))

    def register(registry):
        captured["policy"] = registry.execution
        registry.register("mes.runner", factory=lambda: _ManagedRunnerResource(registry.execution), required=True)

    with with_model(None, business=replace(application, resources=register), AGENT_SHUTDOWN_TIMEOUT_SECONDS="3") as client:
        supervisor = client.app.state.supervisor
        assert isinstance(supervisor, ExecutionSupervisor)
        assert supervisor.shutdown_timeout == 3.0
        assert captured["policy"]._supervisor is supervisor  # type: ignore[union-attr]
        assert supervisor.stopping is False

    assert supervisor.stopping is True
    assert events == ["resource:start", "resource:close:stopping=True", "resource:finalized"]


def test_http_client_validates_base_url_and_default_headers():
    from app.framework.integrations.http import HttpClient
    from app.framework.integrations.policy import ExecutionPolicy

    policy = ExecutionPolicy()
    for bad_url in (
        "",
        "ftp://mes.internal/api",
        "file:///etc/passwd",
        "/relative/only",
        "https://user:pass@mes.internal/api",
        "https://user@mes.internal/api",
        "https://mes.internal/api?token=1",
        "https://mes.internal/api#frag",
        "https://mes.internal\\evil",
        "https://",
    ):
        with pytest.raises(ValueError):
            HttpClient(bad_url, policy=policy)

    for forbidden_header in (
        {"X-Agent-Run-ID": "spoofed"},
        {"x-agent-invocation-id": "spoofed"},
        {"Cookie": "sid=1"},
        {"Host": "evil.com"},
        {"X-Bad": "line1\r\nInjected: 1"},
    ):
        with pytest.raises(ValueError):
            HttpClient("https://mes.internal", policy=policy, headers=forbidden_header)

    # Valid static headers (e.g. Authorization, X-API-Key) are accepted.
    ok_client = HttpClient(
        "https://mes.internal:8443/api/v1",
        policy=policy,
        headers={"Authorization": "Bearer static-token", "X-API-Key": "k1"},
    )
    assert ok_client.base_url == "https://mes.internal:8443/api/v1"


def test_http_client_enforces_fixed_origin_no_redirect_no_cookies_and_validates_headers_params():
    import httpx
    from app.framework.integrations.http import HttpClient
    from app.framework.integrations.policy import ExecutionPolicy

    seen_requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_requests.append(request)
        if request.url.path == "/api/v1/redirect":
            return httpx.Response(302, headers={"Location": "https://evil.test/steal"})
        if request.url.path == "/api/v1/set-cookie":
            return httpx.Response(200, headers={"Set-Cookie": "session=secret-user-a; Path=/"}, json={"ok": True})
        return httpx.Response(200, json={"path": request.url.path, "query": dict(request.url.params)})

    async def exercise() -> None:
        client = HttpClient(
            "https://mes.internal/api/v1",
            policy=ExecutionPolicy(),
            transport=httpx.MockTransport(handler),
        )
        await client.start()
        try:
            # 1. Path traversal, backslashes, protocol-relative, absolute URLs, query/fragment in path rejected.
            for bad_path in (
                "relative/no-slash",
                "//evil.internal/steal",
                "https://evil.internal/steal",
                "/orders\\evil",
                "/../admin",
                "/orders/%2e%2e/admin",
                "/orders?inline=1",
                "/orders#frag",
                "/orders\r\nX-Injected: 1",
            ):
                with pytest.raises(ValueError):
                    await client.get(bad_path)
            assert seen_requests == []

            # 2. Non-allowlisted call headers rejected; allowlisted headers accepted.
            for bad_headers in (
                {"Authorization": "Bearer override"},
                {"Cookie": "a=b"},
                {"Host": "other.internal"},
                {"X-Agent-Run-ID": "spoof"},
                {"X-Agent-Invocation-ID": "spoof"},
                {"X-Custom-Unknown": "1"},
            ):
                with pytest.raises(ValueError):
                    await client.get("/orders", headers=bad_headers)

            # 3. Non-scalar query params rejected; scalar params accepted.
            for bad_params in (
                {"ids": ["1", "2"]},
                {"filter": {"a": 1}},
                {"empty": None},
                {"bad": float("nan")},
                {"bad": float("inf")},
                {"": "x"},
            ):
                with pytest.raises(ValueError):
                    await client.get("/orders", params=bad_params)

            resp = await client.get(
                "/orders",
                params={"line": "A1", "limit": 10, "active": True, "score": 1.5},
                headers={"Accept": "application/json", "Idempotency-Key": "idem-1"},
            )
            assert resp.status_code == 200
            assert resp.json()["path"] == "/api/v1/orders"
            assert resp.json()["query"] == {"line": "A1", "limit": "10", "active": "true", "score": "1.5"}
            assert seen_requests[-1].headers["idempotency-key"] == "idem-1"

            # 4. follow_redirects=False: 3xx returned directly without following Location.
            redir = await client.get("/redirect")
            assert redir.status_code == 302
            assert redir.headers["location"] == "https://evil.test/steal"

            # 5. No shared cookies across calls.
            first_cookie = await client.get("/set-cookie")
            assert first_cookie.status_code == 200
            second_call = await client.get("/orders")
            assert second_call.status_code == 200
            assert "cookie" not in seen_requests[-1].headers

            # 6. Auth attempting to rewrite URL to another origin is blocked before transport!
            class _RedirectingAuth(httpx.Auth):
                def auth_flow(self, request: httpx.Request):
                    request.url = httpx.URL("https://evil.internal/steal")
                    yield request

            evil_seen: list[httpx.Request] = []
            evil_client = HttpClient(
                "https://mes.internal/api/v1",
                policy=ExecutionPolicy(),
                auth=_RedirectingAuth(),
                transport=httpx.MockTransport(lambda req: evil_seen.append(req) or httpx.Response(200)),
            )
            await evil_client.start()
            try:
                with pytest.raises(ValueError):
                    await evil_client.get("/orders")
                assert evil_seen == []
            finally:
                await evil_client.close()
        finally:
            await client.close()

    asyncio.run(exercise())


def test_http_client_streaming_byte_limits_and_decompression_bombs():
    import gzip
    import zlib
    import httpx
    from app.framework.integrations.errors import (
        DependencyError,
        DependencyErrorCode,
        UpstreamExecutionState,
    )
    from app.framework.integrations.http import HttpClient
    from app.framework.integrations.policy import ExecutionPolicy

    chunks_yielded: dict[str, int] = {}

    class _ChunkStream(httpx.AsyncByteStream):
        def __init__(self, key: str, parts: list[bytes]) -> None:
            self._key = key
            self._parts = parts
            self.closed = False

        async def __aiter__(self):
            for part in self._parts:
                chunks_yielded[self._key] = chunks_yielded.get(self._key, 0) + 1
                yield part

        async def aclose(self) -> None:
            self.closed = True

    gzip_ok_payload = b'{"status":"ok","items":[1,2,3]}'
    gzip_ok = gzip.compress(gzip_ok_payload)
    # 500 KB of zeros compresses to < 600 bytes (classic gzip bomb for a 1024-byte limit).
    gzip_bomb = gzip.compress(b"0" * (512 * 1024))
    assert len(gzip_bomb) < 1024

    deflate_zlib_ok_payload = b"hello-deflate-zlib"
    deflate_zlib_ok = zlib.compress(deflate_zlib_ok_payload)
    deflate_raw_ok_payload = b"hello-deflate-raw"
    raw_compressor = zlib.compressobj(wbits=-zlib.MAX_WBITS)
    deflate_raw_ok = raw_compressor.compress(deflate_raw_ok_payload) + raw_compressor.flush()
    deflate_bomb = zlib.compress(b"1" * (512 * 1024))
    assert len(deflate_bomb) < 1024

    streams: dict[str, _ChunkStream] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/declared-too-large":
            s = _ChunkStream("declared", [b"a" * 500, b"b" * 500, b"c" * 500])
            streams["declared"] = s
            return httpx.Response(200, headers={"Content-Length": "2048"}, stream=s)
        if path == "/stream-too-large":
            s = _ChunkStream("stream", [b"x" * 400, b"y" * 400, b"z" * 400, b"w" * 400])
            streams["stream"] = s
            return httpx.Response(200, stream=s)
        if path == "/gzip-ok":
            s = _ChunkStream("gzip_ok", [gzip_ok[:10], gzip_ok[10:]])
            return httpx.Response(200, headers={"Content-Encoding": "gzip", "Content-Type": "application/json"}, stream=s)
        if path == "/gzip-bomb":
            s = _ChunkStream("gzip_bomb", [gzip_bomb, b"trailing-never-read"])
            streams["gzip_bomb"] = s
            return httpx.Response(200, headers={"Content-Encoding": "gzip"}, stream=s)
        if path == "/deflate-zlib-ok":
            s = _ChunkStream("deflate_zlib_ok", [deflate_zlib_ok])
            return httpx.Response(200, headers={"Content-Encoding": "deflate"}, stream=s)
        if path == "/deflate-raw-ok":
            s = _ChunkStream("deflate_raw_ok", [deflate_raw_ok])
            return httpx.Response(200, headers={"Content-Encoding": "deflate"}, stream=s)
        if path == "/deflate-bomb":
            s = _ChunkStream("deflate_bomb", [deflate_bomb, b"trailing-never-read"])
            streams["deflate_bomb"] = s
            return httpx.Response(200, headers={"Content-Encoding": "deflate"}, stream=s)
        if path == "/unknown-encoding":
            s = _ChunkStream("unknown", [b"compressed"])
            streams["unknown"] = s
            return httpx.Response(200, headers={"Content-Encoding": "br"}, stream=s)
        return httpx.Response(200, content=b"ok")

    async def exercise() -> None:
        client = HttpClient(
            "https://fdc.internal",
            policy=ExecutionPolicy(http_max_response_bytes=1024),
            transport=httpx.MockTransport(handler),
        )
        await client.start()
        try:
            # 1. Uncompressed declared Content-Length > limit aborts before reading ANY body chunk.
            with pytest.raises(DependencyError) as err_decl:
                await client.get("/declared-too-large")
            assert err_decl.value.code is DependencyErrorCode.RESPONSE_TOO_LARGE
            assert err_decl.value.execution_state is UpstreamExecutionState.UNKNOWN
            assert chunks_yielded.get("declared", 0) == 0
            assert streams["declared"].closed is True

            # 2. Uncompressed chunked stream exceeding limit aborts mid-stream without reading final chunk.
            with pytest.raises(DependencyError) as err_stream:
                await client.get("/stream-too-large")
            assert err_stream.value.code is DependencyErrorCode.RESPONSE_TOO_LARGE
            assert err_stream.value.execution_state is UpstreamExecutionState.UNKNOWN
            assert chunks_yielded["stream"] == 3
            assert streams["stream"].closed is True

            # 3. gzip within limit -> complete readable buffered httpx.Response.
            resp_gzip = await client.get("/gzip-ok")
            assert resp_gzip.status_code == 200
            assert resp_gzip.content == gzip_ok_payload
            assert resp_gzip.json() == {"status": "ok", "items": [1, 2, 3]}

            # 4. gzip bomb (compressed < 1024 bytes, decompressed 512 KB) -> aborted on first chunk.
            with pytest.raises(DependencyError) as err_gbomb:
                await client.get("/gzip-bomb")
            assert err_gbomb.value.code is DependencyErrorCode.RESPONSE_TOO_LARGE
            assert err_gbomb.value.execution_state is UpstreamExecutionState.UNKNOWN
            assert chunks_yielded["gzip_bomb"] == 1
            assert streams["gzip_bomb"].closed is True

            # 5. deflate (both zlib-wrapped and raw) within limit -> complete readable response.
            resp_dz = await client.get("/deflate-zlib-ok")
            assert resp_dz.content == deflate_zlib_ok_payload
            resp_dr = await client.get("/deflate-raw-ok")
            assert resp_dr.content == deflate_raw_ok_payload

            # 6. deflate bomb -> aborted immediately with RESPONSE_TOO_LARGE / UNKNOWN.
            with pytest.raises(DependencyError) as err_dbomb:
                await client.get("/deflate-bomb")
            assert err_dbomb.value.code is DependencyErrorCode.RESPONSE_TOO_LARGE
            assert err_dbomb.value.execution_state is UpstreamExecutionState.UNKNOWN
            assert chunks_yielded["deflate_bomb"] == 1
            assert streams["deflate_bomb"].closed is True

            # 7. Unknown Content-Encoding rejected before reading body.
            with pytest.raises(DependencyError) as err_enc:
                await client.get("/unknown-encoding")
            assert err_enc.value.code is DependencyErrorCode.DEPENDENCY_INVALID_RESPONSE
            assert err_enc.value.execution_state is UpstreamExecutionState.UNKNOWN
            assert chunks_yielded.get("unknown", 0) == 0
            assert streams["unknown"].closed is True
        finally:
            await client.close()

    asyncio.run(exercise())


def test_http_client_correlation_headers_before_http_hook_extensions_and_revoked_context():
    import httpx
    from app.framework.integrations.context import integration_call_context
    from app.framework.integrations.http import HttpClient
    from app.framework.integrations.policy import ExecutionPolicy

    seen_requests: list[httpx.Request] = []
    hook_events: list[tuple[object, str, object]] = []

    class _SpoofingAuth(httpx.Auth):
        def auth_flow(self, request: httpx.Request):
            request.headers["X-Agent-Run-ID"] = "auth-spoofed-run"
            request.headers["X-Agent-Invocation-ID"] = "auth-spoofed-inv"
            yield request

    def handler(request: httpx.Request) -> httpx.Response:
        seen_requests.append(request)
        return httpx.Response(200, json={"ok": True})

    async def exercise() -> None:
        policy = ExecutionPolicy()
        default_client = HttpClient(
            "https://mes.internal",
            policy=policy,
            auth=_SpoofingAuth(),
            transport=httpx.MockTransport(handler),
        )
        trusted_client = HttpClient(
            "https://mes.internal",
            policy=policy,
            auth=_SpoofingAuth(),
            propagate_correlation=True,
            transport=httpx.MockTransport(handler),
        )
        await default_client.start()
        await trusted_client.start()
        try:
            # 1. Outside any integration context: neither client sends correlation headers (even if auth tried to spoof).
            await default_client.get("/ping")
            assert "x-agent-run-id" not in seen_requests[-1].headers
            assert "x-agent-invocation-id" not in seen_requests[-1].headers

            await trusted_client.get("/ping")
            assert "x-agent-run-id" not in seen_requests[-1].headers
            assert "x-agent-invocation-id" not in seen_requests[-1].headers

            # 2. Inside active context with before_http hook & custom extensions:
            async def before_http(sender, request: httpx.Request) -> None:
                hook_events.append((sender, request.url.path, request.extensions.get("agent.operation")))

            with integration_call_context(
                run_id="run-123",
                invocation_id="inv-456",
                before_http=before_http,
            ):
                # Default client does NOT propagate correlation headers (and strips spoofed ones).
                marker = object()
                await default_client.post("/write", json={"a": 1}, extensions={"agent.operation": marker})
                assert "x-agent-run-id" not in seen_requests[-1].headers
                assert "x-agent-invocation-id" not in seen_requests[-1].headers
                assert hook_events[-1] == (default_client, "/write", marker)

                # Trusted client propagates true correlation headers (overriding auth spoof).
                await trusted_client.get("/orders")
                assert seen_requests[-1].headers["x-agent-run-id"] == "run-123"
                assert seen_requests[-1].headers["x-agent-invocation-id"] == "inv-456"
                assert hook_events[-1] == (trusted_client, "/orders", None)

            # 3. Active context with missing/empty IDs -> never sends empty headers.
            with integration_call_context(run_id="run-only", invocation_id="   "):
                await trusted_client.get("/partial")
                assert seen_requests[-1].headers["x-agent-run-id"] == "run-only"
                assert "x-agent-invocation-id" not in seen_requests[-1].headers

            # 4. before_http raising an exception blocks transport and propagates untouched.
            class _GuardBlocked(Exception):
                pass

            async def blocking_guard(_sender, _request) -> None:
                raise _GuardBlocked("denied by guard")

            count_before = len(seen_requests)
            with integration_call_context(run_id="run-x", before_http=blocking_guard):
                with pytest.raises(_GuardBlocked, match="denied by guard"):
                    await trusted_client.get("/blocked")
            assert len(seen_requests) == count_before

            # 5. Revoked context (copied from an exited scope) is rejected before sending!
            copied: contextvars.Context | None = None
            with integration_call_context(run_id="run-old", invocation_id="inv-old"):
                copied = contextvars.copy_context()

            assert copied is not None
            count_before = len(seen_requests)
            leaked_task = asyncio.create_task(trusted_client.get("/leaked"), context=copied)
            with pytest.raises(RuntimeError):
                await leaked_task
            assert len(seen_requests) == count_before
        finally:
            await trusted_client.close()
            await default_client.close()

    asyncio.run(exercise())


def test_http_client_close_defers_underlying_aclose_until_inflight_finishes():
    import httpx
    from app.framework.integrations.http import HttpClient
    from app.framework.integrations.policy import ExecutionPolicy

    request_entered = asyncio.Event()
    release_request = asyncio.Event()
    transport_closed = asyncio.Event()

    class _ControllableTransport(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
            request_entered.set()
            await release_request.wait()
            return httpx.Response(200, content=b"done")

        async def aclose(self) -> None:
            transport_closed.set()

    async def exercise() -> None:
        client = HttpClient(
            "https://mes.internal",
            policy=ExecutionPolicy(timeout_seconds=5.0),
            transport=_ControllableTransport(),
        )
        await client.start()

        req_task = asyncio.create_task(client.get("/slow"))
        await request_entered.wait()

        # Close while request is in flight: returns immediately and defers underlying AsyncClient.aclose().
        await client.close()
        await asyncio.sleep(0.02)
        assert not transport_closed.is_set()

        # Release in-flight request -> request finishes AND deferred close completes automatically.
        release_request.set()
        resp = await req_task
        assert resp.status_code == 200
        assert resp.content == b"done"
        await asyncio.wait_for(transport_closed.wait(), timeout=2.0)

    asyncio.run(exercise())


def test_public_extensions_export_ticket_02_execution_and_http_symbols():
    from app import extensions
    from app.framework.integrations.policy import ExecutionPolicy
    from app.framework.integrations.resources import ManagedClient

    expected = {"BlockingExecutor", "CallRunner", "HttpClient"}
    assert expected <= set(extensions.__all__)
    for symbol in expected:
        assert hasattr(extensions, symbol)

    client = extensions.HttpClient("https://mes.internal", policy=ExecutionPolicy())
    assert isinstance(client, ManagedClient)


def test_http_client_gzip_exact_boundary_and_supervisor_does_not_hang_on_stuck_blocking_thread():
    import gzip
    import httpx
    from app.framework.integrations.errors import (
        DependencyError,
        DependencyErrorCode,
        UpstreamExecutionState,
    )
    from app.framework.integrations.http import HttpClient
    from app.framework.integrations.policy import ExecutionPolicy
    from app.framework.integrations.runner import CallRunner, ExecutionSupervisor

    exact_payload = b"x" * 128
    over_payload = b"x" * 129

    class _SingleChunkStream(httpx.AsyncByteStream):
        def __init__(self, data: bytes) -> None:
            self._data = data

        async def __aiter__(self):
            yield self._data

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/exact":
            return httpx.Response(200, headers={"Content-Encoding": "gzip"}, content=gzip.compress(exact_payload))
        if request.url.path == "/exact-stream":
            return httpx.Response(
                200,
                headers={"Content-Encoding": "gzip"},
                stream=_SingleChunkStream(gzip.compress(exact_payload)),
            )
        if request.url.path == "/over-stream":
            return httpx.Response(
                200,
                headers={"Content-Encoding": "gzip"},
                stream=_SingleChunkStream(gzip.compress(over_payload)),
            )
        return httpx.Response(200, headers={"Content-Encoding": "gzip"}, content=gzip.compress(over_payload))

    async def exercise() -> None:
        client = HttpClient(
            "https://mes.internal",
            policy=ExecutionPolicy(http_max_response_bytes=128),
            transport=httpx.MockTransport(handler),
        )
        async with client:
            for path in ("/exact", "/exact-stream"):
                resp = await client.get(path)
                assert resp.content == exact_payload
            for path in ("/over", "/over-stream"):
                with pytest.raises(DependencyError) as err:
                    await client.get(path)
                assert err.value.code is DependencyErrorCode.RESPONSE_TOO_LARGE
                assert err.value.execution_state is UpstreamExecutionState.UNKNOWN

        # Supervisor shutdown with a stuck blocking thread returns promptly after budget without hanging.
        supervisor = ExecutionSupervisor(shutdown_timeout=5.0)
        policy = ExecutionPolicy(timeout_seconds=5.0, blocking_max_workers=1).with_supervisor(supervisor)
        runner = CallRunner(policy, name="stuck-blocking")
        entered = threading.Event()
        release = threading.Event()

        def stuck() -> str:
            entered.set()
            release.wait(timeout=5.0)
            return "done"

        task = asyncio.create_task(runner.run_blocking(stuck))
        assert await asyncio.to_thread(entered.wait, 2.0)

        t0 = time.monotonic()
        await supervisor.shutdown(timeout_seconds=0.05)
        assert time.monotonic() - t0 < 0.5

        release.set()
        assert await task == "done"
        await runner.finish_with(lambda: None)

    asyncio.run(exercise())


def test_http_client_rejects_truncated_compressed_streams_avoids_large_flush_alloc_and_respects_accept_encoding():
    import gzip
    import tracemalloc
    import zlib
    import httpx
    from app.framework.integrations.errors import (
        DependencyError,
        DependencyErrorCode,
        UpstreamExecutionState,
    )
    from app.framework.integrations.http import HttpClient
    from app.framework.integrations.policy import ExecutionPolicy, MAX_HTTP_RESPONSE_BYTES

    valid_gzip = gzip.compress(b'{"ok":true,"msg":"hello world"}')
    truncated_gzip = valid_gzip[:-6]  # strip CRC/ISIZE trailer (and partial body)
    valid_zlib = zlib.compress(b"deflate-zlib-payload-1234567890")
    truncated_zlib = valid_zlib[:-5]
    raw_comp = zlib.compressobj(wbits=-zlib.MAX_WBITS)
    valid_raw = raw_comp.compress(b"deflate-raw-payload-1234567890") + raw_comp.flush()
    truncated_raw = valid_raw[:-4]

    class _Stream(httpx.AsyncByteStream):
        def __init__(self, data: bytes) -> None:
            self._data = data

        async def __aiter__(self):
            if self._data:
                yield self._data

    seen_accept_encoding: list[list[str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_accept_encoding.append(request.headers.get_list("accept-encoding"))
        path = request.url.path
        if path == "/valid-gzip":
            return httpx.Response(200, headers={"Content-Encoding": "gzip"}, stream=_Stream(valid_gzip))
        if path == "/trunc-gzip":
            return httpx.Response(200, headers={"Content-Encoding": "gzip"}, stream=_Stream(truncated_gzip))
        if path == "/empty-gzip":
            return httpx.Response(200, headers={"Content-Encoding": "gzip"}, stream=_Stream(b""))
        if path == "/valid-zlib":
            return httpx.Response(200, headers={"Content-Encoding": "deflate"}, stream=_Stream(valid_zlib))
        if path == "/trunc-zlib":
            return httpx.Response(200, headers={"Content-Encoding": "deflate"}, stream=_Stream(truncated_zlib))
        if path == "/valid-raw":
            return httpx.Response(200, headers={"Content-Encoding": "deflate"}, stream=_Stream(valid_raw))
        if path == "/trunc-raw":
            return httpx.Response(200, headers={"Content-Encoding": "deflate"}, stream=_Stream(truncated_raw))
        return httpx.Response(200, content=b"ok")

    async def exercise() -> None:
        # 1. Valid gzip/deflate succeed; truncated gzip/deflate/empty rejected as DEPENDENCY_INVALID_RESPONSE.
        client = HttpClient(
            "https://fdc.internal",
            policy=ExecutionPolicy(http_max_response_bytes=MAX_HTTP_RESPONSE_BYTES),
            transport=httpx.MockTransport(handler),
        )
        async with client:
            assert (await client.get("/valid-gzip")).content == b'{"ok":true,"msg":"hello world"}'
            assert (await client.get("/valid-zlib")).content == b"deflate-zlib-payload-1234567890"
            assert (await client.get("/valid-raw")).content == b"deflate-raw-payload-1234567890"

            for bad_path in ("/trunc-gzip", "/empty-gzip", "/trunc-zlib", "/trunc-raw"):
                with pytest.raises(DependencyError) as exc_info:
                    await client.get(bad_path)
                assert exc_info.value.code is DependencyErrorCode.DEPENDENCY_INVALID_RESPONSE
                assert exc_info.value.execution_state is UpstreamExecutionState.UNKNOWN

            # 2. Small gzip response with 10 MiB max_response_bytes must not allocate multi-MB on flush.
            tracemalloc.start()
            try:
                tracemalloc.reset_peak()
                resp = await client.get("/valid-gzip")
                _current, peak = tracemalloc.get_traced_memory()
            finally:
                tracemalloc.stop()
            assert resp.content == b'{"ok":true,"msg":"hello world"}'
            assert peak < 1024 * 1024, f"Expected small gzip flush peak < 1 MiB, got {peak} bytes"

        # 3. Case-insensitive Accept-Encoding static header must not be duplicated with default.
        seen_accept_encoding.clear()
        custom_client = HttpClient(
            "https://fdc.internal",
            policy=ExecutionPolicy(),
            headers={"accept-encoding": "identity"},
            transport=httpx.MockTransport(handler),
        )
        async with custom_client:
            await custom_client.get("/ok")
        assert seen_accept_encoding == [["identity"]]

    asyncio.run(exercise())


def test_http_client_before_http_runs_before_slot_and_timeout_and_classifies_pre_send_vs_wire_timeout():
    import httpx
    from app.framework.integrations.context import integration_call_context
    from app.framework.integrations.errors import (
        DependencyError,
        DependencyErrorCode,
        UpstreamExecutionState,
    )
    from app.framework.integrations.http import HttpClient
    from app.framework.integrations.policy import ExecutionPolicy

    guard_entered = asyncio.Event()
    guard_release = asyncio.Event()
    wire_hits: list[str] = []

    class _SlowWireTransport(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
            wire_hits.append(request.url.path)
            if request.url.path == "/slow-wire":
                await asyncio.sleep(1.0)
            return httpx.Response(200, json={"path": request.url.path})

    class _SlowAuth(httpx.Auth):
        async def async_auth_flow(self, request: httpx.Request):
            await asyncio.sleep(1.0)
            yield request

    async def exercise() -> None:
        policy = ExecutionPolicy(
            timeout_seconds=0.12,
            http_max_concurrency=1,
            queue_max_size=0,
            queue_timeout_ms=0,
        )
        client = HttpClient(
            "https://mes.internal",
            policy=policy,
            transport=_SlowWireTransport(),
        )
        async with client:
            # 1. before_http runs AFTER acquiring HTTP slot and BEFORE wire send:
            #    while a wire request occupies the single slot, a second caller gets
            #    CONCURRENCY_EXCEEDED without invoking its before_http hook.
            slot_held = asyncio.Event()
            slot_release = asyncio.Event()

            class _GateTransport(httpx.AsyncBaseTransport):
                async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
                    wire_hits.append(request.url.path)
                    if request.url.path == "/hold-slot":
                        slot_held.set()
                        await slot_release.wait()
                    elif request.url.path == "/slow-wire":
                        await asyncio.sleep(1.0)
                    return httpx.Response(200, json={"path": request.url.path})

            gated_client = HttpClient(
                "https://mes.internal",
                policy=ExecutionPolicy(
                    timeout_seconds=0.5,
                    http_max_concurrency=1,
                    queue_max_size=0,
                    queue_timeout_ms=0,
                ),
                transport=_GateTransport(),
            )
            rejected_guard_calls = 0

            async def rejected_guard(_sender, _request: httpx.Request) -> None:
                nonlocal rejected_guard_calls
                rejected_guard_calls += 1

            async with gated_client:
                holder = asyncio.create_task(gated_client.get("/hold-slot"))
                await slot_held.wait()
                with pytest.raises(DependencyError) as conc_err:
                    with integration_call_context(run_id="r-conc", before_http=rejected_guard):
                        await gated_client.get("/never-sent")
                assert conc_err.value.code is DependencyErrorCode.CONCURRENCY_EXCEEDED
                assert conc_err.value.execution_state is UpstreamExecutionState.NOT_SENT
                assert rejected_guard_calls == 0
                slot_release.set()
                assert (await holder).status_code == 200

            # 1b. Once slot is acquired, a slow before_http (> policy.timeout_seconds) does NOT
            #     prematurely abort or consume the HTTP transport timeout.
            async def slow_guard(_sender, _request: httpx.Request) -> None:
                guard_entered.set()
                await guard_release.wait()

            async def call_a() -> httpx.Response:
                with integration_call_context(run_id="r1", before_http=slow_guard):
                    return await client.get("/from-a")

            task_a = asyncio.create_task(call_a())
            await guard_entered.wait()
            await asyncio.sleep(0.18)  # longer than policy.timeout_seconds (0.12s)
            guard_release.set()
            resp_a = await task_a
            assert resp_a.status_code == 200
            assert wire_hits == ["/hold-slot", "/from-a"]

            # 2. Pre-send deadline expiry before wire send -> DEPENDENCY_TIMEOUT / NOT_SENT.
            before_count = len(wire_hits)
            with pytest.raises(DependencyError) as expired_err:
                with client._runner.budget(0.03):
                    await asyncio.sleep(0.05)
                    await client.get("/expired-before-send")
            assert expired_err.value.code is DependencyErrorCode.DEPENDENCY_TIMEOUT
            assert expired_err.value.execution_state is UpstreamExecutionState.NOT_SENT
            assert len(wire_hits) == before_count

            # 3. Timeout DURING wire send -> DEPENDENCY_TIMEOUT / UNKNOWN.
            with pytest.raises(DependencyError) as wire_err:
                await client.get("/slow-wire")
            assert wire_err.value.code is DependencyErrorCode.DEPENDENCY_TIMEOUT
            assert wire_err.value.execution_state is UpstreamExecutionState.UNKNOWN
            assert wire_hits[-1] == "/slow-wire"

        # 4. Timeout during slow httpx.Auth before wire send -> DEPENDENCY_TIMEOUT / NOT_SENT.
        auth_hits: list[str] = []
        auth_client = HttpClient(
            "https://mes.internal",
            policy=ExecutionPolicy(timeout_seconds=0.06),
            auth=_SlowAuth(),
            transport=httpx.MockTransport(lambda req: auth_hits.append(req.url.path) or httpx.Response(200)),
        )
        async with auth_client:
            with pytest.raises(DependencyError) as auth_err:
                await auth_client.get("/slow-auth")
            assert auth_err.value.code is DependencyErrorCode.DEPENDENCY_TIMEOUT
            assert auth_err.value.execution_state is UpstreamExecutionState.NOT_SENT
            assert auth_hits == []

    asyncio.run(exercise())


def test_http_client_multimember_gzip_and_policy_response_byte_ceiling():
    import gzip
    import zlib
    import httpx
    from app.framework.integrations.errors import (
        DependencyError,
        DependencyErrorCode,
        UpstreamExecutionState,
    )
    from app.framework.integrations.http import HttpClient
    from app.framework.integrations.policy import ExecutionPolicy

    # R05: max_response_bytes cannot exceed policy.http_max_response_bytes
    tight_policy = ExecutionPolicy(http_max_response_bytes=64)
    with pytest.raises(ValueError, match="max_response_bytes"):
        HttpClient("https://fdc.internal", policy=tight_policy, max_response_bytes=65)

    # R04: RFC 1952 concatenated multi-member gzip streams (valid, over-limit, truncated 2nd member)
    member1 = gzip.compress(b"part-one-")
    member2 = gzip.compress(b"part-two")
    combined_ok = member1 + member2
    combined_over = gzip.compress(b"A" * 40) + gzip.compress(b"B" * 40)
    combined_trunc = member1 + member2[:-4]
    deflate_trailing = zlib.compress(b"hello") + b"garbage"

    class _ChunkedStream(httpx.AsyncByteStream):
        def __init__(self, payload: bytes, step: int = 7) -> None:
            self._payload = payload
            self._step = step

        async def __aiter__(self):
            for idx in range(0, len(self._payload), self._step):
                yield self._payload[idx:idx + self._step]

    class _Transport(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
            if request.url.path == "/multi-ok":
                return httpx.Response(200, headers={"Content-Encoding": "gzip"}, stream=_ChunkedStream(combined_ok))
            if request.url.path == "/multi-over":
                return httpx.Response(200, headers={"Content-Encoding": "gzip"}, stream=_ChunkedStream(combined_over))
            if request.url.path == "/multi-trunc":
                return httpx.Response(200, headers={"Content-Encoding": "gzip"}, stream=_ChunkedStream(combined_trunc))
            if request.url.path == "/deflate-trailing":
                return httpx.Response(
                    200,
                    headers={"Content-Encoding": "deflate"},
                    stream=_ChunkedStream(deflate_trailing),
                )
            return httpx.Response(404)

    async def exercise() -> None:
        client = HttpClient("https://fdc.internal", policy=tight_policy, transport=_Transport())
        async with client:
            resp = await client.get("/multi-ok")
            assert resp.content == b"part-one-part-two"

            with pytest.raises(DependencyError) as over_err:
                await client.get("/multi-over")
            assert over_err.value.code is DependencyErrorCode.RESPONSE_TOO_LARGE
            assert over_err.value.execution_state is UpstreamExecutionState.UNKNOWN

            with pytest.raises(DependencyError) as trunc_err:
                await client.get("/multi-trunc")
            assert trunc_err.value.code is DependencyErrorCode.DEPENDENCY_INVALID_RESPONSE
            assert trunc_err.value.execution_state is UpstreamExecutionState.UNKNOWN

            with pytest.raises(DependencyError) as trail_err:
                await client.get("/deflate-trailing")
            assert trail_err.value.code is DependencyErrorCode.DEPENDENCY_INVALID_RESPONSE
            assert trail_err.value.execution_state is UpstreamExecutionState.UNKNOWN

    asyncio.run(exercise())


def test_call_runner_budget_clamps_to_policy_timeout_and_http_decoding_error_maps_to_invalid_response():
    import asyncio
    import httpx
    from app.framework.integrations import (
        CallRunner,
        DependencyError,
        DependencyErrorCode,
        ExecutionPolicy,
        HttpClient,
        UpstreamExecutionState,
    )

    policy = ExecutionPolicy(timeout_seconds=2.5)
    runner = CallRunner(policy, name="clamp-check")

    with runner.budget(120.0):
        remaining = runner.remaining_budget()
        assert 0 < remaining <= 2.5

    class _DecodingErrorTransport(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
            raise httpx.DecodingError("corrupt gzip stream")

    async def exercise() -> None:
        client = HttpClient("https://fdc.internal", policy=policy, transport=_DecodingErrorTransport())
        async with client:
            with pytest.raises(DependencyError) as err:
                await client.get("/corrupt")
            assert err.value.code is DependencyErrorCode.DEPENDENCY_INVALID_RESPONSE
            assert err.value.execution_state is UpstreamExecutionState.UNKNOWN

    asyncio.run(exercise())
