"""Bounded query row limits and strict cursor pagination collector."""
from __future__ import annotations

from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from inspect import isawaitable, signature
from typing import Any, Generic, Literal, TypeVar

from .errors import DependencyError, DependencyErrorCode, UpstreamExecutionState
from .policy import MAX_QUERY_ROWS

DEFAULT_QUERY_MAX_ROWS = 100

T = TypeVar("T")
OverflowMode = Literal["truncate", "reject"]


@dataclass(frozen=True, slots=True)
class QueryPage(Generic[T]):
    """One page returned by an upstream paginated query source."""

    items: Sequence[T]
    has_more: bool
    next_cursor: str | None = None
    total: int | None = None


@dataclass(frozen=True, slots=True)
class QueryWindow(Generic[T]):
    """Bounded query result window with explicit truncation and optional total."""

    items: tuple[T, ...]
    truncated: bool
    total: int | None = None


def _invalid_response(message: str) -> DependencyError:
    return DependencyError(
        DependencyErrorCode.DEPENDENCY_INVALID_RESPONSE,
        UpstreamExecutionState.UNKNOWN,
        message,
    )


def _materialize_items(items: object) -> tuple[Any, ...]:
    if isinstance(items, (str, bytes, bytearray)) or not isinstance(items, Sequence):
        raise _invalid_response("上游查询响应中的 items 不是合法序列。")
    return tuple(items)


def _validate_has_more(has_more: object) -> bool:
    if type(has_more) is not bool:
        raise _invalid_response("上游查询响应缺少合法的布尔型 has_more 标记。")
    return has_more


def _validate_total(total: object) -> int | None:
    if total is None:
        return None
    if type(total) is not int or total < 0:
        raise _invalid_response("上游查询响应中的 total 必须是非负整数或 null。")
    return total


def _accepts_limit_arg(fetch_page: Callable[..., object]) -> bool:
    try:
        sig = signature(fetch_page)
    except (TypeError, ValueError):
        return False
    try:
        sig.bind(None)
        return False
    except TypeError:
        try:
            sig.bind(None, 1)
            return True
        except TypeError:
            return False


@dataclass(frozen=True, slots=True)
class QueryLimits:
    """Domain-agnostic row limit and cursor-integrity guard for controlled read queries."""

    max_rows: int = DEFAULT_QUERY_MAX_ROWS
    overflow_mode: OverflowMode = "truncate"

    def __post_init__(self) -> None:
        if type(self.max_rows) is not int or not 1 <= self.max_rows <= MAX_QUERY_ROWS:
            raise ValueError(f"max_rows must be an integer between 1 and {MAX_QUERY_ROWS}")
        if type(self.overflow_mode) is not str or self.overflow_mode not in ("truncate", "reject"):
            raise ValueError("overflow_mode must be 'truncate' or 'reject'")

    def validate_requested(self, requested: int) -> int:
        if type(requested) is not int or requested < 1:
            raise ValueError("requested must be a positive integer")
        if requested > self.max_rows:
            raise DependencyError(
                DependencyErrorCode.QUERY_LIMIT_EXCEEDED,
                UpstreamExecutionState.NOT_SENT,
                f"请求条数超过单次最大查询上限（{self.max_rows} 条），请求未发出。",
            )
        return requested

    def select(
        self,
        items: Sequence[T],
        *,
        has_more: bool,
        total: int | None = None,
    ) -> QueryWindow[T]:
        materialized = _materialize_items(items)
        checked_more = _validate_has_more(has_more)
        checked_total = _validate_total(total)

        count = len(materialized)
        if checked_total is not None:
            if checked_total < count:
                raise _invalid_response("上游查询返回的 total 小于实际返回条数。")
            if not checked_more and checked_total != count:
                raise _invalid_response("上游查询声明已返回全部数据，但条数与 total 不一致。")
            if checked_more and checked_total == count:
                raise _invalid_response("上游查询声明存在更多数据，但当前条数已等于 total。")

        overflowed = count > self.max_rows or checked_more
        if overflowed:
            if self.overflow_mode == "reject":
                raise DependencyError(
                    DependencyErrorCode.QUERY_LIMIT_EXCEEDED,
                    UpstreamExecutionState.COMPLETED,
                    f"查询结果超过允许的最大条数上限（{self.max_rows} 条）。",
                )
            return QueryWindow(
                items=materialized[: self.max_rows],
                truncated=True,
                total=checked_total,
            )
        return QueryWindow(
            items=materialized,
            truncated=False,
            total=checked_total,
        )

    def apply(
        self,
        items: Sequence[T],
        *,
        has_more: bool,
        total: int | None = None,
    ) -> QueryWindow[T]:
        return self.select(items, has_more=has_more, total=total)

    async def collect(
        self,
        fetch_page: Callable[..., Awaitable[QueryPage[T]] | QueryPage[T]],
    ) -> QueryWindow[T]:
        if not callable(fetch_page):
            raise TypeError("fetch_page must be callable")

        pass_limit = _accepts_limit_arg(fetch_page)
        collected: list[T] = []
        cursor: str | None = None
        seen_cursors: set[str] = set()
        known_total: int | None = None
        truncated = False

        while True:
            remaining = self.max_rows - len(collected)
            raw_page = fetch_page(cursor, remaining) if pass_limit else fetch_page(cursor)
            page = await raw_page if isawaitable(raw_page) else raw_page
            if not isinstance(page, QueryPage):
                raise _invalid_response("上游分页回调未返回合法的 QueryPage 对象。")

            page_items = _materialize_items(page.items)
            has_more = _validate_has_more(page.has_more)
            page_total = _validate_total(page.total)

            if page_total is not None:
                if known_total is None:
                    known_total = page_total
                elif page_total != known_total:
                    raise _invalid_response("上游分页返回的 total 前后不一致。")

            if has_more:
                if len(page_items) == 0:
                    raise _invalid_response("上游分页返回空页却声明存在下一页。")
                next_cursor = page.next_cursor
                if type(next_cursor) is not str or not next_cursor.strip():
                    raise _invalid_response("上游分页声明存在下一页，但缺少有效游标。")
                if next_cursor in seen_cursors or next_cursor == cursor:
                    raise _invalid_response("上游分页返回重复游标，已中止拉取。")

            new_count = len(collected) + len(page_items)
            if known_total is not None:
                if known_total < new_count:
                    raise _invalid_response("上游分页返回的 total 小于累计返回条数。")
                if not has_more and known_total != new_count:
                    raise _invalid_response("上游分页已结束，但累计条数与 total 不一致。")
                if has_more and known_total == new_count:
                    raise _invalid_response("上游分页声明存在下一页，但累计条数已达到 total。")

            if new_count > self.max_rows:
                if self.overflow_mode == "reject":
                    raise DependencyError(
                        DependencyErrorCode.QUERY_LIMIT_EXCEEDED,
                        UpstreamExecutionState.COMPLETED,
                        f"查询结果超过允许的最大条数上限（{self.max_rows} 条）。",
                    )
                collected.extend(page_items[: self.max_rows - len(collected)])
                truncated = True
                break

            collected.extend(page_items)
            if not has_more:
                break

            if len(collected) == self.max_rows:
                if self.overflow_mode == "reject":
                    raise DependencyError(
                        DependencyErrorCode.QUERY_LIMIT_EXCEEDED,
                        UpstreamExecutionState.COMPLETED,
                        f"查询结果超过允许的最大条数上限（{self.max_rows} 条）。",
                    )
                truncated = True
                break

            assert isinstance(page.next_cursor, str)
            seen_cursors.add(page.next_cursor)
            cursor = page.next_cursor

        return QueryWindow(
            items=tuple(collected),
            truncated=truncated,
            total=known_total,
        )


__all__ = ["OverflowMode", "QueryLimits", "QueryPage", "QueryWindow"]
