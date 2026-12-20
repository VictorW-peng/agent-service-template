"""Ports supplied to the runtime by the composition root."""
import json
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Literal, Protocol

TERMINAL = frozenset({"completed", "stopped", "failed", "interrupted"})


def canonical_json(value):
    """A compact, type-preserving JSON spelling shared by storage and callbacks."""
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


@dataclass(frozen=True, kw_only=True)
class ReadTarget:
    session_id: str
    run_id: str
    origin_run_id: str
    scope: Literal["session", "object"]
    context: dict | None
    source: tuple[str, ...]
    ref: str | None = None
    start: int | None = None
    count: int | None = None


Recheck = Callable[[ReadTarget], Awaitable[bool]]


@dataclass(frozen=True)
class Fragment:
    ref: str
    part_no: int
    start_at: int
    length: int
    kind: Literal["text", "json"]
    payload: str


@dataclass(frozen=True)
class ExecutionState:
    snapshot: dict
    fragments: tuple[Fragment, ...] = ()


@dataclass(frozen=True)
class AcceptedRun:
    original_run_id: str
    retry_of_run_id: str | None
    context: object | None
    output_type: str | None = None
    recheck: Recheck | None = None
    base_context: dict | None = None
    base_run_id: str | None = None
    read_fragments: Callable[[str, str, int, int], Awaitable[tuple[Fragment, ...]]] | None = field(
        default=None, compare=False, repr=False)
    can_read: Callable[[], Awaitable[bool]] | None = field(default=None, compare=False, repr=False)


@dataclass(frozen=True)
class RetryInput:
    context: dict | None
    output_type: str | None


@dataclass(frozen=True)
class StreamHead:
    seq: int
    active_run_id: str | None
    through: int


CommittedEvent = dict[str, object]
Emit = Callable[[str, dict], Awaitable[None]]


class Executor(Protocol):
    async def execute(self, session_id: str, run_id: str, input: str, input_message_id: str,
                      base_state: dict | None, emit: Emit, stop_requested: Callable[[], bool],
                      *, accepted: AcceptedRun, expires_at: float) -> ExecutionState: ...

    async def stop(self, run_id: str) -> None: ...


class ReplyReader(Protocol):
    async def title(self, sid: str) -> str | None: ...
    async def read_replies(self, sid: str, reply_ids: list[str]) -> list[dict]: ...
    async def delete_session(self, sid: str) -> None: ...


class RunStore(Protocol):
    async def accept(self, input: str, session_id=None, context=None, *, output_type=None) -> dict: ...
    async def retry_input(self, rid: str) -> RetryInput: ...
    async def retry(self, rid: str, context=None, *, output_type=None) -> dict: ...
    async def execution(self, rid: str) -> dict: ...
    async def bind(self, rid: str, queue_item_id=None, reply_id=None): ...
    async def stage_output(self, rid: str, reply_id: str, value: dict) -> None: ...
    async def append(self, rid: str, event_type: str, payload: dict, *, boot_id=None, source_entry_id=None) -> CommittedEvent | None: ...
    async def can_read(self, rid: str) -> bool: ...
    async def read_fragments(self, current_run_id: str, owner_run_id: str, ref: str,
                             first_part: int, last_part: int) -> tuple[Fragment, ...]: ...
    async def finish(self, rid: str, status: str, *, state=None, fragments=(), error_code=None, error_message=None,
                     recovery: bool = False): ...
    async def stop(self, rid: str) -> str: ...
    async def recover(self): ...
    async def revision(self, sid: str) -> int: ...
    async def tool_starts_at_cursor(self, sid: str, seq: int) -> list[dict]: ...
    async def stream_head(self, sid: str) -> StreamHead: ...
    async def event_page(self, sid: str, after: int, through: int, limit: int, *,
                         live: bool = False) -> list[CommittedEvent]: ...
    async def events(self, sid: str, after: int) -> list[dict]: ...
    async def snapshot(self, sid: str) -> tuple[dict, dict]: ...
    async def run_snapshot(self, rid: str) -> tuple[dict, list]: ...
    async def sessions(self) -> list[dict]: ...
    async def visible_sessions(self) -> set[str]: ...
    async def delete(self, sid: str): ...
    async def pending_deletions(self) -> list[str]: ...
    async def purge(self, sid: str): ...
