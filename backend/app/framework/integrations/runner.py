"""Bounded concurrency call runner, shrink-only monotonic budgets, and shutdown supervisor."""
from __future__ import annotations

import asyncio
import logging
import math
import time
import weakref
from collections import deque
from collections.abc import Awaitable, Callable, Iterator
from concurrent.futures import Future
from contextlib import contextmanager
from contextvars import ContextVar, Token
from dataclasses import dataclass, field
from inspect import isawaitable, iscoroutinefunction
from typing import Any, TypeVar

from .blocking import BlockingExecutor
from .context import current_integration_context
from .errors import (
    DependencyError,
    DependencyErrorCode,
    UpstreamExecutionState,
)
from .policy import (
    ExecutionPolicy,
    MAX_ASYNC_CONCURRENCY,
    MAX_BLOCKING_WORKERS,
    MAX_TIMEOUT_SECONDS,
)

logger = logging.getLogger(__name__)
T = TypeVar("T")

@dataclass(slots=True)
class _DeadlineSlot:
    deadline: float
    ceiling: float | None = None
    pausable: bool = False


_current_deadline: ContextVar[_DeadlineSlot | None] = ContextVar(
    "integration_execution_deadline",
    default=None,
)


def _validate_positive_timeout(value: float, *, name: str = "timeout_seconds") -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{name} must be a finite positive number")
    number = float(value)
    if not math.isfinite(number) or number <= 0:
        raise ValueError(f"{name} must be a finite positive number")
    return number


class _BudgetContext:
    """Sync and async context manager enforcing a shrink-only monotonic deadline."""

    def __init__(self, timeout_seconds: float, *, pausable: bool = False) -> None:
        self._timeout_seconds = _validate_positive_timeout(timeout_seconds)
        self._pausable = pausable
        self._token: Token[_DeadlineSlot | None] | None = None

    def _enter(self) -> float:
        candidate = time.monotonic() + self._timeout_seconds
        parent = _current_deadline.get()
        parent_deadline = parent.deadline if parent is not None else None
        effective = candidate if parent_deadline is None else min(parent_deadline, candidate)
        slot = _DeadlineSlot(deadline=effective, ceiling=parent_deadline, pausable=self._pausable)
        self._token = _current_deadline.set(slot)
        return effective

    def _exit(self) -> None:
        if self._token is not None:
            _current_deadline.reset(self._token)
            self._token = None

    def __enter__(self) -> float:
        return self._enter()

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self._exit()

    async def __aenter__(self) -> float:
        return self._enter()

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self._exit()


def execution_budget(timeout_seconds: float, *, pausable: bool = False) -> _BudgetContext:
    """Create a shrink-only monotonic execution deadline context."""
    return _BudgetContext(timeout_seconds, pausable=pausable)


@contextmanager
def pause_execution_budget() -> Iterator[None]:
    """Pause the active pausable tool transport budget while respecting any outer ceiling."""
    slot = _current_deadline.get()
    if slot is None or not slot.pausable:
        yield
        return
    started = time.monotonic()
    try:
        yield
    finally:
        elapsed = max(0.0, time.monotonic() - started)
        shifted = slot.deadline + elapsed
        slot.deadline = shifted if slot.ceiling is None else min(slot.ceiling, shifted)


@dataclass(slots=True)
class _SlotPool:
    limit: int
    active: int = 0
    waiters: deque[asyncio.Future[bool]] = field(default_factory=deque)


class CallRunner:
    """Bounded concurrency runner with shrink-only monotonic budgets and queue admission control."""

    def __init__(
        self,
        policy: ExecutionPolicy,
        name: str = "call",
        *,
        max_concurrency: int | None = None,
        queue_max_size: int | None = None,
        queue_timeout_ms: int | None = None,
        blocking_max_workers: int | None = None,
    ) -> None:
        if not isinstance(policy, ExecutionPolicy):
            raise TypeError("policy must be an ExecutionPolicy")
        if type(name) is not str or not name.strip():
            raise ValueError("name must be a non-empty string")
        resolved_max_concurrency = policy.async_max_concurrency if max_concurrency is None else max_concurrency
        if type(resolved_max_concurrency) is not int or not 1 <= resolved_max_concurrency <= MAX_ASYNC_CONCURRENCY:
            raise ValueError(f"max_concurrency must be an integer between 1 and {MAX_ASYNC_CONCURRENCY}")
        resolved_queue_max_size = policy.queue_max_size if queue_max_size is None else queue_max_size
        if type(resolved_queue_max_size) is not int or resolved_queue_max_size < 0:
            raise ValueError("queue_max_size must be an integer >= 0")
        resolved_queue_timeout_ms = policy.queue_timeout_ms if queue_timeout_ms is None else queue_timeout_ms
        if type(resolved_queue_timeout_ms) is not int or resolved_queue_timeout_ms < 0:
            raise ValueError("queue_timeout_ms must be an integer >= 0")
        resolved_blocking_workers = policy.blocking_max_workers if blocking_max_workers is None else blocking_max_workers
        if type(resolved_blocking_workers) is not int or not 1 <= resolved_blocking_workers <= MAX_BLOCKING_WORKERS:
            raise ValueError(f"blocking_max_workers must be an integer between 1 and {MAX_BLOCKING_WORKERS}")

        self._policy = policy
        self._name = name.strip()
        self._queue_max_size = resolved_queue_max_size
        self._queue_timeout_ms = resolved_queue_timeout_ms
        self._async_pool = _SlotPool(limit=resolved_max_concurrency)
        self._blocking_pool = _SlotPool(limit=resolved_blocking_workers)
        self._stopping = False
        self._closing = False
        self._active_async_tasks: set[asyncio.Task[Any]] = set()
        self._drain_waiters: list[asyncio.Event] = []
        self._blocking_executor: BlockingExecutor | None = None
        self._finalizers: list[Callable[[], Awaitable[None] | None]] = []
        self._finalizer_tasks: set[asyncio.Task[None]] = set()

        supervisor = policy._supervisor
        if supervisor is not None and hasattr(supervisor, "attach"):
            supervisor.attach(self)

    @property
    def policy(self) -> ExecutionPolicy:
        return self._policy

    @property
    def name(self) -> str:
        return self._name

    @property
    def active_count(self) -> int:
        return self._async_pool.active + self._blocking_pool.active

    def budget(self, timeout_seconds: float | None = None) -> _BudgetContext:
        if timeout_seconds is None:
            duration = self._policy.timeout_seconds
        else:
            duration = min(_validate_positive_timeout(timeout_seconds), self._policy.timeout_seconds)
        return _BudgetContext(duration)

    def _effective_deadline(self) -> float:
        candidate = time.monotonic() + self._policy.timeout_seconds
        outer = _current_deadline.get()
        return candidate if outer is None else min(outer.deadline, candidate)

    def remaining_budget(self) -> float:
        return max(0.0, self._effective_deadline() - time.monotonic())

    def _check_admission(self) -> None:
        if self._stopping or self._closing:
            raise DependencyError(
                DependencyErrorCode.DEPENDENCY_UNAVAILABLE,
                UpstreamExecutionState.NOT_SENT,
                "服务正在停机或外部资源已关闭，请求未发出。",
            )

    def _wake_waiters_unavailable(self, pool: _SlotPool) -> None:
        while pool.waiters:
            waiter = pool.waiters.popleft()
            if not waiter.done():
                waiter.set_exception(
                    DependencyError(
                        DependencyErrorCode.DEPENDENCY_UNAVAILABLE,
                        UpstreamExecutionState.NOT_SENT,
                        "服务正在停机或外部资源已关闭，请求未发出。",
                    )
                )

    def _close_blocking_executor(self) -> None:
        executor = self._blocking_executor
        if executor is not None:
            executor.close(wait=False)

    async def _run_pending_finalizers(self) -> None:
        self._close_blocking_executor()
        while self._finalizers:
            finalizer = self._finalizers.pop(0)
            try:
                result = finalizer()
                if isawaitable(result):
                    await result
            except Exception:
                logger.warning("CallRunner finalizer failed: runner=%s", self._name)

    def _notify_drained(self) -> None:
        if self.active_count != 0:
            return
        if self._drain_waiters:
            waiters = self._drain_waiters
            self._drain_waiters = []
            for event in waiters:
                event.set()
        if self._closing:
            if self._finalizers:
                try:
                    loop = asyncio.get_running_loop()
                except RuntimeError:
                    self._close_blocking_executor()
                else:
                    task = loop.create_task(self._run_pending_finalizers())
                    self._finalizer_tasks.add(task)
                    task.add_done_callback(self._finalizer_tasks.discard)
            else:
                self._close_blocking_executor()

    def _release_slot(self, pool: _SlotPool) -> None:
        while pool.waiters:
            waiter = pool.waiters.popleft()
            if not waiter.done():
                waiter.set_result(True)
                return
        if pool.active > 0:
            pool.active -= 1
        self._notify_drained()

    async def _acquire_slot(self, pool: _SlotPool, deadline: float) -> None:
        self._check_admission()
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise DependencyError(
                DependencyErrorCode.DEPENDENCY_TIMEOUT,
                UpstreamExecutionState.NOT_SENT,
                "调用执行预算已耗尽，请求未发出。",
            )
        if pool.active < pool.limit and not pool.waiters:
            pool.active += 1
            return

        if len(pool.waiters) >= self._queue_max_size:
            raise DependencyError(
                DependencyErrorCode.CONCURRENCY_EXCEEDED,
                UpstreamExecutionState.NOT_SENT,
                "外部依赖并发已满且排队已达上限，请求未发出。",
            )

        queue_timeout = self._queue_timeout_ms / 1000.0
        if queue_timeout <= 0:
            raise DependencyError(
                DependencyErrorCode.CONCURRENCY_EXCEEDED,
                UpstreamExecutionState.NOT_SENT,
                "外部依赖并发已满且未配置排队等待时间，请求未发出。",
            )

        loop = asyncio.get_running_loop()
        waiter: asyncio.Future[bool] = loop.create_future()
        pool.waiters.append(waiter)
        wait_limit = min(queue_timeout, remaining)

        try:
            await asyncio.wait_for(asyncio.shield(waiter), timeout=wait_limit)
        except TimeoutError:
            try:
                pool.waiters.remove(waiter)
            except ValueError:
                pass
            if waiter.done():
                if not waiter.cancelled() and waiter.exception() is None:
                    self._release_slot(pool)
                else:
                    # Waiter failed (e.g. stop_admission); surface that error.
                    waiter.result()
            if deadline - time.monotonic() <= 0 and remaining <= queue_timeout:
                raise DependencyError(
                    DependencyErrorCode.DEPENDENCY_TIMEOUT,
                    UpstreamExecutionState.NOT_SENT,
                    "等待并发名额期间调用预算已耗尽，请求未发出。",
                ) from None
            raise DependencyError(
                DependencyErrorCode.CONCURRENCY_EXCEEDED,
                UpstreamExecutionState.NOT_SENT,
                "等待外部依赖并发名额超时，请求未发出。",
            ) from None
        except asyncio.CancelledError:
            try:
                pool.waiters.remove(waiter)
            except ValueError:
                pass
            if waiter.done() and not waiter.cancelled() and waiter.exception() is None:
                self._release_slot(pool)
            raise

        # Slot has been handed to this caller. Verify admission & remaining budget before running.
        try:
            self._check_admission()
            if deadline - time.monotonic() <= 0:
                raise DependencyError(
                    DependencyErrorCode.DEPENDENCY_TIMEOUT,
                    UpstreamExecutionState.NOT_SENT,
                    "调用执行预算已耗尽，请求未发出。",
                )
        except BaseException:
            self._release_slot(pool)
            raise

    def _notify_write_dispatch(self, write: bool) -> None:
        if type(write) is not bool:
            raise ValueError("write must be a bool")
        if not write:
            return
        ctx = current_integration_context()
        if ctx is not None:
            if not ctx.active:
                raise RuntimeError("Integration call context is no longer active")
            if ctx.on_write_dispatch is not None:
                ctx.on_write_dispatch()

    async def run_async(
        self,
        operation: Callable[[], Awaitable[T]],
        *,
        write: bool = False,
        _pre_send: Callable[[], Awaitable[None]] | None = None,
    ) -> T:
        if not callable(operation):
            raise TypeError("operation must be a zero-argument callable returning an awaitable")
        if type(write) is not bool:
            raise ValueError("write must be a bool")
        deadline = self._effective_deadline()
        await self._acquire_slot(self._async_pool, deadline)
        task: asyncio.Task[T] | None = None
        try:
            self._notify_write_dispatch(write)
            if _pre_send is not None:
                self._check_admission()
                if deadline - time.monotonic() <= 0:
                    raise DependencyError(
                        DependencyErrorCode.DEPENDENCY_TIMEOUT,
                        UpstreamExecutionState.NOT_SENT,
                        "调用执行预算已耗尽，请求未发出。",
                    )
                await _pre_send()
                # Recompute effective deadline after _pre_send so pause_execution_budget()
                # and slow auth rechecks do not prematurely expire the HTTP transport timeout.
                deadline = self._effective_deadline()
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise DependencyError(
                    DependencyErrorCode.DEPENDENCY_TIMEOUT,
                    UpstreamExecutionState.NOT_SENT,
                    "调用执行预算已耗尽，请求未发出。",
                )
            awaitable = operation()
            task = asyncio.ensure_future(awaitable)
            self._active_async_tasks.add(task)
            try:
                return await asyncio.wait_for(task, timeout=remaining)
            except TimeoutError:
                raise DependencyError(
                    DependencyErrorCode.DEPENDENCY_TIMEOUT,
                    UpstreamExecutionState.UNKNOWN,
                    "外部依赖调用超时，执行结果未知。",
                ) from None
        finally:
            if task is not None:
                self._active_async_tasks.discard(task)
            self._release_slot(self._async_pool)

    async def run_blocking(
        self,
        operation: Callable[[], T],
        *,
        write: bool = False,
    ) -> T:
        if not callable(operation) or iscoroutinefunction(operation):
            raise TypeError("operation must be a synchronous zero-argument callable")
        if type(write) is not bool:
            raise ValueError("write must be a bool")

        deadline = self._effective_deadline()
        await self._acquire_slot(self._blocking_pool, deadline)

        try:
            self._notify_write_dispatch(write)
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise DependencyError(
                    DependencyErrorCode.DEPENDENCY_TIMEOUT,
                    UpstreamExecutionState.NOT_SENT,
                    "调用执行预算已耗尽，请求未发出。",
                )
            if self._blocking_executor is None:
                self._blocking_executor = BlockingExecutor(
                    max_workers=self._blocking_pool.limit,
                    name=self._name,
                )
            cf_future: Future[T] = self._blocking_executor.submit(operation)
        except BaseException:
            self._release_slot(self._blocking_pool)
            raise

        loop = asyncio.get_running_loop()
        async_fut: asyncio.Future[T] = loop.create_future()
        slot_released = False
        abandoned = False

        def _release_once() -> None:
            nonlocal slot_released
            if not slot_released:
                slot_released = True
                self._release_slot(self._blocking_pool)

        def _complete_on_loop(done_future: Future[T]) -> None:
            _release_once()
            if abandoned or async_fut.done():
                return
            if done_future.cancelled():
                async_fut.cancel()
                return
            exc = done_future.exception()
            if exc is not None:
                async_fut.set_exception(exc)
            else:
                async_fut.set_result(done_future.result())

        def _on_cf_done(done_future: Future[T]) -> None:
            if not loop.is_closed():
                try:
                    loop.call_soon_threadsafe(_complete_on_loop, done_future)
                except RuntimeError:
                    pass

        cf_future.add_done_callback(_on_cf_done)

        try:
            return await asyncio.wait_for(asyncio.shield(async_fut), timeout=remaining)
        except TimeoutError:
            cancelled = cf_future.cancel()
            abandoned = True
            if cancelled:
                _release_once()
                raise DependencyError(
                    DependencyErrorCode.DEPENDENCY_TIMEOUT,
                    UpstreamExecutionState.NOT_SENT,
                    "阻塞调用超时且未开始执行。",
                ) from None
            raise DependencyError(
                DependencyErrorCode.DEPENDENCY_TIMEOUT,
                UpstreamExecutionState.UNKNOWN,
                "阻塞调用超时，后台线程仍在运行，执行结果未知。",
            ) from None
        except asyncio.CancelledError:
            cancelled = cf_future.cancel()
            abandoned = True
            if cancelled:
                _release_once()
            raise

    def _stop_admission(self) -> None:
        self._stopping = True
        self._wake_waiters_unavailable(self._async_pool)
        self._wake_waiters_unavailable(self._blocking_pool)

    async def _wait_drained(self) -> None:
        while self.active_count > 0:
            event = asyncio.Event()
            self._drain_waiters.append(event)
            try:
                await event.wait()
            except BaseException:
                try:
                    self._drain_waiters.remove(event)
                except ValueError:
                    pass
                raise

    def _cancel_active_async(self) -> list[asyncio.Task[Any]]:
        tasks = [task for task in list(self._active_async_tasks) if not task.done()]
        for task in tasks:
            task.cancel()
        return tasks

    async def finish_with(
        self,
        finalizer: Callable[[], Awaitable[None] | None],
    ) -> None:
        if not callable(finalizer):
            raise TypeError("finalizer must be callable")
        self._closing = True
        self._wake_waiters_unavailable(self._async_pool)
        self._wake_waiters_unavailable(self._blocking_pool)
        self._finalizers.append(finalizer)
        if self.active_count == 0:
            await self._run_pending_finalizers()


class ExecutionSupervisor:
    """Application-level coordinator that drains and cancels attached CallRunners on shutdown."""

    def __init__(self, shutdown_timeout: float = 10.0) -> None:
        if isinstance(shutdown_timeout, bool) or not isinstance(shutdown_timeout, (int, float)):
            raise ValueError(f"shutdown_timeout must be a finite number in (0, {MAX_TIMEOUT_SECONDS:g}]")
        timeout = float(shutdown_timeout)
        if not math.isfinite(timeout) or not 0 < timeout <= MAX_TIMEOUT_SECONDS:
            raise ValueError(f"shutdown_timeout must be a finite number in (0, {MAX_TIMEOUT_SECONDS:g}]")
        self._shutdown_timeout = timeout
        self._runners: weakref.WeakSet[CallRunner] = weakref.WeakSet()
        self._stopping = False
        self._shutdown_started_at: float | None = None

    @property
    def shutdown_timeout(self) -> float:
        return self._shutdown_timeout

    @property
    def stopping(self) -> bool:
        return self._stopping

    def remaining_shutdown_seconds(self) -> float:
        if self._shutdown_started_at is None:
            return self._shutdown_timeout
        elapsed = time.monotonic() - self._shutdown_started_at
        return max(0.0, self._shutdown_timeout - elapsed)

    def attach(self, runner: CallRunner) -> None:
        self._runners.add(runner)
        if self._stopping:
            runner._stop_admission()

    def stop_admission(self) -> None:
        self._stopping = True
        if self._shutdown_started_at is None:
            self._shutdown_started_at = time.monotonic()
        for runner in list(self._runners):
            runner._stop_admission()

    async def shutdown(self, timeout_seconds: float | None = None) -> None:
        self.stop_admission()
        if timeout_seconds is None:
            budget = self.remaining_shutdown_seconds()
        else:
            if isinstance(timeout_seconds, bool) or not isinstance(timeout_seconds, (int, float)):
                raise ValueError("timeout_seconds must be a finite non-negative number")
            budget = float(timeout_seconds)
            if not math.isfinite(budget) or budget < 0:
                raise ValueError("timeout_seconds must be a finite non-negative number")

        runners = [runner for runner in list(self._runners) if runner.active_count > 0]
        if not runners:
            return

        drain_tasks = [asyncio.create_task(runner._wait_drained()) for runner in runners]
        try:
            if budget > 0:
                _done, pending = await asyncio.wait(drain_tasks, timeout=budget)
            else:
                pending = set(drain_tasks)
            for waiter in pending:
                waiter.cancel()
            if pending:
                await asyncio.gather(*pending, return_exceptions=True)
        finally:
            for waiter in drain_tasks:
                if not waiter.done():
                    waiter.cancel()

        cancelled_async: list[asyncio.Task[Any]] = []
        for runner in list(self._runners):
            cancelled_async.extend(runner._cancel_active_async())
        if cancelled_async:
            await asyncio.wait(cancelled_async, timeout=0.2)


__all__ = ["CallRunner", "ExecutionSupervisor", "execution_budget", "pause_execution_budget"]
