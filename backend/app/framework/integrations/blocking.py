"""Bounded blocking thread pool executor with ContextVar propagation and active tracking."""
from __future__ import annotations

import asyncio
import contextvars
import threading
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from typing import Any, ParamSpec, TypeVar

from .policy import MAX_BLOCKING_WORKERS

P = ParamSpec("P")
T = TypeVar("T")


class BlockingExecutor:
    """Bounded ThreadPoolExecutor that propagates ContextVars and tracks true active workers."""

    def __init__(self, max_workers: int = 4, *, name: str = "blocking") -> None:
        if type(max_workers) is not int or not 1 <= max_workers <= MAX_BLOCKING_WORKERS:
            raise ValueError(f"max_workers must be an integer between 1 and {MAX_BLOCKING_WORKERS}")
        if type(name) is not str or not name.strip():
            raise ValueError("name must be a non-empty string")
        self._max_workers = max_workers
        self._name = name.strip()
        self._lock = threading.Lock()
        self._active_count = 0
        self._closed = False
        self._idle_waiters: list[tuple[asyncio.AbstractEventLoop, asyncio.Event]] = []
        self._pool = ThreadPoolExecutor(
            max_workers=self._max_workers,
            thread_name_prefix=f"integration-{self._name}",
        )

    @property
    def max_workers(self) -> int:
        return self._max_workers

    @property
    def name(self) -> str:
        return self._name

    @property
    def active_count(self) -> int:
        with self._lock:
            return self._active_count

    @property
    def is_closed(self) -> bool:
        with self._lock:
            return self._closed

    def _notify_idle_locked(self) -> None:
        if self._active_count != 0 or not self._idle_waiters:
            return
        waiters = self._idle_waiters
        self._idle_waiters = []
        for loop, event in waiters:
            if not loop.is_closed():
                try:
                    loop.call_soon_threadsafe(event.set)
                except RuntimeError:
                    pass

    def _on_future_done(self, _future: Future[Any]) -> None:
        with self._lock:
            if self._active_count > 0:
                self._active_count -= 1
            self._notify_idle_locked()

    def submit(self, fn: Callable[P, T], /, *args: P.args, **kwargs: P.kwargs) -> Future[T]:
        if not callable(fn):
            raise TypeError("fn must be callable")
        ctx = contextvars.copy_context()
        with self._lock:
            if self._closed:
                raise RuntimeError("BlockingExecutor is closed")
            self._active_count += 1
            try:
                future = self._pool.submit(ctx.run, fn, *args, **kwargs)
            except BaseException:
                self._active_count -= 1
                self._notify_idle_locked()
                raise
        future.add_done_callback(self._on_future_done)
        return future

    async def wait_idle(self) -> None:
        loop = asyncio.get_running_loop()
        while True:
            event: asyncio.Event | None = None
            with self._lock:
                if self._active_count == 0:
                    return
                event = asyncio.Event()
                pair = (loop, event)
                self._idle_waiters.append(pair)
            try:
                await event.wait()
            except BaseException:
                with self._lock:
                    try:
                        self._idle_waiters.remove(pair)
                    except ValueError:
                        pass
                raise

    def close(self, *, wait: bool = False) -> None:
        with self._lock:
            already_closed = self._closed
            self._closed = True
        if not already_closed:
            self._pool.shutdown(wait=wait, cancel_futures=True)

    async def aclose(self, *, wait: bool = False) -> None:
        if wait:
            await asyncio.to_thread(self.close, wait=True)
        else:
            self.close(wait=False)


__all__ = ["BlockingExecutor"]
