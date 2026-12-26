"""Tests for shared graceful shutdown budget, listener preflight, and Linux service.sh wait records."""
from __future__ import annotations

import asyncio
import os
import shutil
import subprocess
import sys
import threading
import time
from dataclasses import replace
from pathlib import Path
from unittest.mock import MagicMock, patch

import httpx
import pytest

BACKEND_ROOT = Path(__file__).resolve().parents[2]
LINUX_SERVICE_SH = BACKEND_ROOT / "scripts" / "linux" / "service.sh"


def test_agent_server_reads_shutdown_timeout_from_environment(monkeypatch):
    from app.serve import AgentServer

    monkeypatch.delenv("AGENT_SHUTDOWN_TIMEOUT_SECONDS", raising=False)
    with patch("uvicorn.Config.configure_logging"):
        assert AgentServer(object()).config.timeout_graceful_shutdown == 10.0

    monkeypatch.setenv("AGENT_SHUTDOWN_TIMEOUT_SECONDS", "45.5")
    with patch("uvicorn.Config.configure_logging"):
        assert AgentServer(object()).config.timeout_graceful_shutdown == 45.5

    monkeypatch.setenv("AGENT_SHUTDOWN_TIMEOUT_SECONDS", "60")
    with patch("uvicorn.Config.configure_logging"):
        assert AgentServer(object()).config.timeout_graceful_shutdown == 60.0

    monkeypatch.setenv("AGENT_SHUTDOWN_TIMEOUT_SECONDS", "61")
    with pytest.raises(ValueError, match="AGENT_SHUTDOWN_TIMEOUT_SECONDS"):
        AgentServer(object())

    monkeypatch.setenv("AGENT_SHUTDOWN_TIMEOUT_SECONDS", "0.5")
    with pytest.raises(ValueError, match="AGENT_SHUTDOWN_TIMEOUT_SECONDS"):
        AgentServer(object())


def test_agent_server_shutdown_marks_unhealthy_stops_admission_and_drains_before_reverse_close(monkeypatch):
    from app.bootstrap import application, create_app
    from app.framework.integrations.errors import (
        DependencyError,
        DependencyErrorCode,
        UpstreamExecutionState,
    )
    from app.framework.integrations.runner import CallRunner
    from app.serve import AgentServer
    from support.runs import model_environment

    events: list[str] = []
    runners: dict[str, CallRunner] = {}
    blocking_started = threading.Event()
    blocking_release = threading.Event()

    class _OrderedResource:
        def __init__(self, label: str, policy, *, blocking: bool = False) -> None:
            self.label = label
            self.blocking = blocking
            self.runner = CallRunner(policy, name=label, max_concurrency=1, queue_max_size=2, queue_timeout_ms=2000)
            runners[label] = self.runner

        async def start(self) -> None:
            events.append(f"start:{self.label}")

        async def close(self) -> None:
            events.append(f"close:{self.label}")
            await self.runner.finish_with(lambda: events.append(f"finalized:{self.label}"))

    def register(registry) -> None:
        registry.register("svc.first", factory=lambda: _OrderedResource("first", registry.execution), required=True)
        registry.register(
            "svc.second",
            factory=lambda: _OrderedResource("second", registry.execution, blocking=True),
            required=True,
        )

    async def exercise() -> None:
        monkeypatch.setenv("AGENT_SHUTDOWN_TIMEOUT_SECONDS", "1")
        business = replace(application, resources=register)
        app = create_app(business=business)
        with patch("uvicorn.Config.configure_logging"):
            server = AgentServer(app)
        assert server.config.timeout_graceful_shutdown == 1.0

        async with app.router.lifespan_context(app):
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
                # Healthy before shutdown.
                before = await client.get("/api/health")
                assert before.status_code == 200
                assert before.json()["status"] == "ok"

                first_runner = runners["first"]
                second_runner = runners["second"]

                # 1. Start an in-flight async call that finishes within shutdown budget.
                inflight_started = asyncio.Event()
                inflight_release = asyncio.Event()

                async def inflight_fast() -> str:
                    inflight_started.set()
                    await inflight_release.wait()
                    return "drained"

                fast_task = asyncio.create_task(first_runner.run_async(inflight_fast))
                await inflight_started.wait()

                # 2. Queue a waiter behind the in-flight call.
                queued_task = asyncio.create_task(first_runner.run_async(lambda: asyncio.sleep(0)))
                await asyncio.sleep(0.01)

                # 3. Start an over-budget cancellable async call on second runner.
                stuck_started = asyncio.Event()
                stuck_cancelled = False

                async def stuck_async() -> str:
                    nonlocal stuck_cancelled
                    stuck_started.set()
                    try:
                        await asyncio.sleep(10.0)
                        return "never"
                    except asyncio.CancelledError:
                        stuck_cancelled = True
                        raise

                stuck_task = asyncio.create_task(second_runner.run_async(stuck_async))
                await stuck_started.wait()

                # 4. Start a slow blocking call that outlives shutdown (tests deferred finish_with).
                def slow_blocking() -> str:
                    blocking_started.set()
                    blocking_release.wait(timeout=5.0)
                    return "late"

                blocking_task = asyncio.create_task(second_runner.run_blocking(slow_blocking))
                assert await asyncio.to_thread(blocking_started.wait, 2.0)

                # Intercept super().shutdown so we can observe immediate state before HTTP drain finishes.
                observed_during_super: dict[str, object] = {}

                async def fake_super_shutdown(self, sockets=None) -> None:
                    observed_during_super["shutting_down"] = app.state.shutting_down
                    observed_during_super["supervisor_stopping"] = app.state.supervisor.stopping
                    # Health endpoint must ALREADY return 503 during shutdown!
                    health_resp = await client.get("/api/health")
                    observed_during_super["health_status"] = health_resp.status_code
                    observed_during_super["health_body"] = health_resp.json()
                    # New admission must ALREADY be rejected with DEPENDENCY_UNAVAILABLE / NOT_SENT.
                    try:
                        await first_runner.run_async(lambda: asyncio.sleep(0))
                    except DependencyError as err:
                        observed_during_super["new_admission_error"] = (err.code, err.execution_state)
                    # Queued waiter must ALREADY have woken with DEPENDENCY_UNAVAILABLE / NOT_SENT.
                    try:
                        await queued_task
                    except DependencyError as err:
                        observed_during_super["queued_error"] = (err.code, err.execution_state)
                    # Let the fast in-flight call complete cleanly during drain window.
                    inflight_release.set()
                    observed_during_super["fast_result"] = await fast_task

                runs_mock = MagicMock(wraps=app.state.runs)
                app.state.runs = runs_mock
                with patch("uvicorn.Server.shutdown", new=fake_super_shutdown):
                    await server.shutdown()

                assert runs_mock.begin_shutdown.called
                assert observed_during_super["shutting_down"] is True
                assert observed_during_super["supervisor_stopping"] is True
                assert observed_during_super["health_status"] == 503
                assert observed_during_super["health_body"]["status"] == "unavailable"
                assert observed_during_super["new_admission_error"] == (
                    DependencyErrorCode.DEPENDENCY_UNAVAILABLE,
                    UpstreamExecutionState.NOT_SENT,
                )
                assert observed_during_super["queued_error"] == (
                    DependencyErrorCode.DEPENDENCY_UNAVAILABLE,
                    UpstreamExecutionState.NOT_SENT,
                )
                assert observed_during_super["fast_result"] == "drained"

        # Lifespan has now exited:
        # - Stuck async call was cancelled after remaining budget expired.
        assert stuck_cancelled is True
        with pytest.raises(asyncio.CancelledError):
            await stuck_task
        # - Resources closed in reverse order: second before first; first finalized immediately;
        #   second deferred finalization without blocking shutdown while slow_blocking is still running!
        assert events == ["start:first", "start:second", "close:second", "close:first", "finalized:first"]

        # Release the late blocking thread -> second finalizes cleanly afterwards.
        blocking_release.set()
        assert await blocking_task == "late"
        deadline = time.monotonic() + 2.0
        while "finalized:second" not in events and time.monotonic() < deadline:
            await asyncio.sleep(0.01)
        assert events == [
            "start:first",
            "start:second",
            "close:second",
            "close:first",
            "finalized:first",
            "finalized:second",
        ]

    with model_environment(monkeypatch):
        asyncio.run(exercise())


def _run_listener(**extra_env: str) -> subprocess.CompletedProcess[str]:
    env = dict(os.environ)
    env["APP_ENV"] = "test"
    env["PYTHON_DOTENV_DISABLED"] = "1"
    env["SERVER_HOST"] = "127.0.0.1"
    env["SERVER_PORT"] = "15432"
    env["AGENT_API_PREFIX"] = "/api"
    env["AGENT_AUTH_MODE"] = "required"
    for key in list(env):
        if key == "AGENT_SHUTDOWN_TIMEOUT_SECONDS" or key.startswith("AGENT_INTEGRATION_"):
            env.pop(key, None)
    env.update(extra_env)
    return subprocess.run(
        [sys.executable, "-m", "scripts.listener"],
        cwd=BACKEND_ROOT,
        env=env,
        text=True,
        capture_output=True,
    )


def test_listener_outputs_four_lines_including_shutdown_seconds():
    default_run = _run_listener()
    assert default_run.returncode == 0, default_run.stderr
    assert default_run.stdout.splitlines() == [
        "127.0.0.1",
        "15432",
        "http://127.0.0.1:15432/api/health",
        "10",
    ]

    for configured, expected in (("1", "1"), ("1.5", "1.5"), ("2.5", "2.5"), ("60", "60")):
        result = _run_listener(AGENT_SHUTDOWN_TIMEOUT_SECONDS=configured)
        assert result.returncode == 0, result.stderr
        assert result.stdout.splitlines() == [
            "127.0.0.1",
            "15432",
            "http://127.0.0.1:15432/api/health",
            expected,
        ]


@pytest.mark.parametrize(
    ("key", "bad_value"),
    [
        ("AGENT_SHUTDOWN_TIMEOUT_SECONDS", "0"),
        ("AGENT_SHUTDOWN_TIMEOUT_SECONDS", "0.5"),
        ("AGENT_SHUTDOWN_TIMEOUT_SECONDS", "0.999"),
        ("AGENT_SHUTDOWN_TIMEOUT_SECONDS", "61"),
        ("AGENT_SHUTDOWN_TIMEOUT_SECONDS", "secret-shutdown"),
        ("AGENT_INTEGRATION_TIMEOUT_SECONDS", "61"),
        ("AGENT_INTEGRATION_HTTP_CONNECT_TIMEOUT_SECONDS", "0"),
        ("AGENT_INTEGRATION_HTTP_READ_TIMEOUT_SECONDS", "nan"),
        ("AGENT_INTEGRATION_HTTP_MAX_CONCURRENCY", "101"),
        ("AGENT_INTEGRATION_ASYNC_MAX_CONCURRENCY", "0"),
        ("AGENT_INTEGRATION_BLOCKING_MAX_WORKERS", "33"),
        ("AGENT_INTEGRATION_QUEUE_MAX_SIZE", "-1"),
        ("AGENT_INTEGRATION_QUEUE_TIMEOUT_MS", "secret-ms"),
        ("AGENT_INTEGRATION_QUERY_MAX_ROWS", "1001"),
        ("AGENT_INTEGRATION_HTTP_MAX_RESPONSE_BYTES", "10485761"),
    ],
)
def test_listener_rejects_invalid_shutdown_or_integration_policy(key: str, bad_value: str):
    result = _run_listener(**{key: bad_value})
    assert result.returncode != 0
    assert key in result.stderr
    if bad_value.startswith("secret-"):
        assert bad_value not in result.stderr


def _find_bash() -> str | None:
    if os.name != "nt":
        return shutil.which("bash")
    git = shutil.which("git")
    if git:
        git_root = Path(git).resolve().parents[1]
        for candidate in (git_root / "usr" / "bin" / "bash.exe", git_root / "bin" / "bash.exe"):
            if candidate.is_file():
                return str(candidate)
    return None


def _run_linux_service_bash(tmp_path: Path, body: str) -> subprocess.CompletedProcess[str]:
    bash = _find_bash()
    if bash is None:
        pytest.skip("bash executable not available on host")
    service_root = tmp_path / "svc"
    service_root.mkdir(exist_ok=True)
    env = dict(os.environ)
    env["PATH"] = str(Path(bash).parent) + os.pathsep + env.get("PATH", "")
    script = (
        "set -euo pipefail\n"
        f'SERVICE_ROOT="{service_root.as_posix()}"\n'
        f'source "{LINUX_SERVICE_SH.as_posix()}"\n'
        'mkdir -p "$RUNTIME_DIR"\n'
        'PID_FILE="${RUNTIME_DIR}/demo.pid"\n'
        'WAIT_FILE="${RUNTIME_DIR}/demo.wait-seconds"\n'
        'PROCESS_LOG_FILE="${RUNTIME_DIR}/demo.log"\n'
        f"{body}\n"
    )
    return subprocess.run([bash, "-c", script], capture_output=True, text=True, env=env)


def test_linux_service_sh_computes_and_validates_wait_seconds(tmp_path):
    result = _run_linux_service_bash(
        tmp_path,
        """
        for pair in "1:17" "1.5:18" "1.6:19" "10:35" "60:135" "2.5:20" "2.25:20" "2.6:21" "010:35"; do
          in_val="${pair%%:*}"
          expected="${pair##*:}"
          got="$(compute_wait_seconds "$in_val")"
          if [ "$got" != "$expected" ]; then
            echo "mismatch for $in_val: got=$got expected=$expected" >&2
            exit 1
          fi
        done
        for bad in "" "0" "0.0" "0.5" "0.999" "0.0001" "60.1" "61" "-5" "abc" "10a" "1e2"; do
          if compute_wait_seconds "$bad" >/dev/null 2>&1; then
            echo "expected failure for $bad" >&2
            exit 1
          fi
        done
        """,
    )
    assert result.returncode == 0, result.stderr


def test_linux_service_sh_atomic_wait_record_and_validation(tmp_path):
    result = _run_linux_service_bash(
        tmp_path,
        """
        # Missing wait file falls back to 45s.
        [ "$(read_wait_seconds)" = "45" ]

        # Atomic write produces exact file with no leftover .next file.
        WAIT_SECONDS=135
        write_wait_seconds
        [ -f "$WAIT_FILE" ] && [ ! -e "$WAIT_FILE.next" ]
        [ "$(read_wait_seconds)" = "135" ]

        # check_process_records accepts running service's own PID + wait-seconds files.
        printf '12345\\n' > "$PID_FILE"
        check_process_records "$PID_FILE" "$WAIT_FILE"

        # Calling check_process_records with no args (require_stopped) flags wait-seconds.
        rm -f -- "$PID_FILE"
        if check_process_records 2>/dev/null; then
          echo "expected require_stopped to reject orphan wait-seconds" >&2
          exit 1
        fi

        # Leftover .wait-seconds.next is rejected even when own PID + wait-seconds are passed.
        printf '12345\\n' > "$PID_FILE"
        printf '35\\n' > "$WAIT_FILE.next"
        if check_process_records "$PID_FILE" "$WAIT_FILE" 2>/dev/null; then
          echo "expected .wait-seconds.next to be rejected" >&2
          exit 1
        fi
        rm -f -- "$WAIT_FILE.next"

        # Another project's .wait-seconds is rejected.
        printf '35\\n' > "${RUNTIME_DIR}/other.wait-seconds"
        if check_process_records "$PID_FILE" "$WAIT_FILE" 2>/dev/null; then
          echo "expected other project wait-seconds to be rejected" >&2
          exit 1
        fi
        rm -f -- "${RUNTIME_DIR}/other.wait-seconds"

        # Non-positive-integer wait-seconds content is rejected by both check_process_records and read_wait_seconds.
        for bad in "0" "-5" "abc" ""; do
          printf '%s\\n' "$bad" > "$WAIT_FILE"
          if check_process_records "$PID_FILE" "$WAIT_FILE" 2>/dev/null; then
            echo "expected invalid content '$bad' to be rejected by check_process_records" >&2
            exit 1
          fi
          if read_wait_seconds >/dev/null 2>&1; then
            echo "expected invalid content '$bad' to be rejected by read_wait_seconds" >&2
            exit 1
          fi
        done
        """,
    )
    assert result.returncode == 0, result.stderr


def test_linux_service_sh_rejects_symlink_wait_record(tmp_path):
    # Verify symlink rejection both statically in script and dynamically if OS permits symlinks.
    script_text = LINUX_SERVICE_SH.read_text(encoding="utf-8")
    assert 'wait-seconds' in script_text
    assert '[ -L "${WAIT_FILE}" ]' in script_text or '[ -L "$WAIT_FILE" ]' in script_text

    target = tmp_path / "outside.txt"
    target.write_text("35\n", encoding="utf-8")
    link_probe = tmp_path / "probe-link"
    try:
        link_probe.symlink_to(target)
    except OSError:
        # Windows without Developer Mode / SeCreateSymbolicLinkPrivilege: static + non-symlink paths covered.
        return
    link_probe.unlink()

    result = _run_linux_service_bash(
        tmp_path,
        f"""
        ln -s "{target.as_posix()}" "$WAIT_FILE"
        if check_process_records "$PID_FILE" "$WAIT_FILE" 2>/dev/null; then
          echo "expected symlink wait-seconds to be rejected by check_process_records" >&2
          exit 1
        fi
        if read_wait_seconds >/dev/null 2>&1; then
          echo "expected symlink wait-seconds to be rejected by read_wait_seconds" >&2
          exit 1
        fi
        """,
    )
    assert result.returncode == 0, result.stderr


def test_linux_service_sh_stop_waits_beyond_30s_and_cleans_wait_file(tmp_path):
    # Case 1: process exits after 45 iterations (> old 30s cap) within 135s wait-seconds -> succeeds & cleans both files.
    result_ok = _run_linux_service_bash(
        tmp_path,
        """
        printf '42424\\n' > "$PID_FILE"
        printf '135\\n' > "$WAIT_FILE"
        polls=0
        sleeps=0
        process_alive() { return 0; }
        managed_process() { return 0; }
        sleep() { sleeps=$((sleeps + 1)); }
        kill() {
          if [ "$1" = "-TERM" ]; then return 0; fi
          if [ "$1" = "-0" ]; then
            polls=$((polls + 1))
            if [ "$polls" -gt 45 ]; then return 1; fi
            return 0
          fi
          return 1
        }
        stop_service
        [ ! -e "$PID_FILE" ]
        [ ! -e "$WAIT_FILE" ]
        [ "$sleeps" -eq 45 ]
        """,
    )
    assert result_ok.returncode == 0, result_ok.stderr

    # Case 2: process never exits -> loops full 135s and retains PID & wait-seconds for diagnosis.
    result_timeout = _run_linux_service_bash(
        tmp_path,
        """
        printf '42424\\n' > "$PID_FILE"
        printf '135\\n' > "$WAIT_FILE"
        : > "$RUNTIME_DIR/sleeps.log"
        process_alive() { return 0; }
        managed_process() { return 0; }
        sleep() { echo 1 >> "$RUNTIME_DIR/sleeps.log"; }
        kill() { return 0; }
        if ( stop_service ) 2>"$RUNTIME_DIR/stop.err"; then
          echo "expected stop timeout" >&2
          exit 1
        fi
        grep -F "after 135 seconds" "$RUNTIME_DIR/stop.err" >/dev/null
        [ "$(wc -l < "$RUNTIME_DIR/sleeps.log" | tr -d '[:space:]')" -eq 135 ]
        [ -f "$PID_FILE" ]
        [ -f "$WAIT_FILE" ]
        """,
    )
    assert result_timeout.returncode == 0, result_timeout.stderr

    # Case 3: stale PID cleanup removes both PID_FILE and WAIT_FILE.
    result_stale = _run_linux_service_bash(
        tmp_path,
        """
        printf '42424\\n' > "$PID_FILE"
        printf '35\\n' > "$WAIT_FILE"
        process_alive() { return 1; }
        stop_service
        [ ! -e "$PID_FILE" ]
        [ ! -e "$WAIT_FILE" ]
        """,
    )
    assert result_stale.returncode == 0, result_stale.stderr

    # Case 4: missing PID_FILE with orphan WAIT_FILE cleans WAIT_FILE.
    result_orphan = _run_linux_service_bash(
        tmp_path,
        """
        printf '35\\n' > "$WAIT_FILE"
        stop_service
        [ ! -e "$WAIT_FILE" ]
        """,
    )
    assert result_orphan.returncode == 0, result_orphan.stderr


def test_linux_service_sh_prepare_start_parses_4_line_and_3_line_listener(tmp_path):
    stub_py = tmp_path / "fake-python.sh"
    stub_py.write_text(
        "#!/usr/bin/env bash\n"
        'printf "%s\\n" "$FAKE_LISTENER_OUTPUT"\n',
        encoding="utf-8",
    )
    stub_py.chmod(0o755)
    result = _run_linux_service_bash(
        tmp_path,
        f"""
        action=start
        uname() {{ echo Linux; }}
        command() {{ return 0; }}
        lock_runtime() {{ return 0; }}
        set_process_paths() {{ return 0; }}
        VENV_PYTHON="{stub_py.as_posix()}"

        export FAKE_LISTENER_OUTPUT=$'127.0.0.1\\n15432\\nhttp://127.0.0.1:15432/api/health\\n60'
        prepare_start local
        [ "$WAIT_SECONDS" = "135" ]

        export FAKE_LISTENER_OUTPUT=$'127.0.0.1\\n15432\\nhttp://127.0.0.1:15432/api/health'
        prepare_start local
        [ "$WAIT_SECONDS" = "35" ]

        export FAKE_LISTENER_OUTPUT=$'127.0.0.1\\n15432\\nhttp://127.0.0.1:15432/api/health\\n61'
        if ( prepare_start local ) 2>/dev/null; then
          echo "expected 61s to be rejected" >&2
          exit 1
        fi
        """,
    )
    assert result.returncode == 0, result.stderr


