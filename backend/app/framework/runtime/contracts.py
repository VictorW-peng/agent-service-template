"""Ports supplied to the runtime by the composition root."""
import json
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Literal, Protocol

TERMINAL = frozenset({"completed", "stopped", "failed", "interrupted"})


@dataclass(frozen=True, kw_only=True)
class Owner:
    app_id: str
    kind: Literal["user", "development"]
    user_id: str = field(repr=False)


@dataclass(frozen=True, kw_only=True)
class Principal:
    user_id: str = field(repr=False)


@dataclass(frozen=True, kw_only=True)
class Login:
    principal: Principal
    session_ref: str | None = field(default=None, repr=False)


@dataclass(frozen=True, kw_only=True)
class AccessTarget:
    app_id: str
    kind: Literal["app", "agent", "object", "data", "tool", "reuse"]
    source: tuple[str, ...] = ()
    initiator: Literal["business", "model"] | None = None
    arguments: dict | None = field(default=None, repr=False)
    context: dict | None = field(default=None, repr=False)
    scope_ref: str | None = field(default=None, repr=False)
    origin_run_id: str | None = None
    session_id: str | None = None
    run_id: str | None = None


@dataclass(frozen=True, kw_only=True)
class Permit:
    scope_ref: str | None = field(default=None, repr=False)
    public: bool = False
    delegation: str | None = field(default=None, repr=False)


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
    access: "RunAccess | None" = field(default=None, kw_only=True, repr=False, compare=False)


@dataclass(frozen=True)
class RetryInput:
    context: dict | None
    output_type: str | None
    session_id: str | None = field(default=None, kw_only=True)


@dataclass(frozen=True)
class StreamHead:
    seq: int
    active_run_id: str | None
    through: int


CommittedEvent = dict[str, object]
Emit = Callable[[str, dict], Awaitable[None]]


class Executor(Protocol):
    def can_reuse(self, source: "Source") -> bool: ...
    def rebuild(self, session_id: str, turns: list[tuple[str, str, dict | None]]) -> dict: ...

    async def execute(self, session_id: str, run_id: str, input: str, input_message_id: str,
                      base_state: dict | None, emit: Emit, stop_requested: Callable[[], bool],
                      *, accepted: AcceptedRun, expires_at: float) -> ExecutionState: ...

    async def stop(self, run_id: str) -> None: ...


class ReplyReader(Protocol):
    async def title(self, sid: str) -> str | None: ...
    async def read_replies(self, sid: str, reply_ids: list[str]) -> list[dict]: ...
    async def delete_session(self, sid: str, *, legacy: bool = False) -> None: ...


class RunStore(Protocol):
    async def accept(self, input: str, session_id=None, context=None, *, output_type=None) -> dict: ...
    async def retry_input(self, rid: str) -> RetryInput: ...
    async def retry(self, rid: str, context=None, *, output_type=None) -> dict: ...
    async def execution(self, rid: str) -> dict: ...
    async def bind(self, rid: str, queue_item_id=None, reply_id=None): ...
    async def stage_output(self, rid: str, reply_id: str, value: dict, *,
                           check_active: Callable[[], None] | None = None) -> None: ...
    async def append(self, rid: str, event_type: str, payload: dict, *, boot_id=None, source_entry_id=None,
                     check_active: Callable[[], None] | None = None) -> CommittedEvent | None: ...
    async def can_read(self, rid: str) -> bool: ...
    async def read_fragments(self, current_run_id: str, owner_run_id: str, ref: str,
                             first_part: int, last_part: int) -> tuple[Fragment, ...]: ...
    async def finish(self, rid: str, status: str, *, state=None, manifest=None, fragments=(),
                     error_code=None, error_message=None,
                     recovery: bool = False, check_active: Callable[[], None] | None = None): ...
    async def stop(self, rid: str) -> str: ...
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


class ApplicationStore(Protocol):
    def for_owner(self, owner: Owner) -> RunStore: ...
    async def recover(self): ...
    async def pending_deletions(self) -> list[str]: ...
    async def legacy_deletion(self, sid: str) -> bool: ...
    async def purge(self, sid: str): ...


@dataclass(frozen=True, kw_only=True)
class Source:
    """Non-secret authority needed to reuse a successful state."""
    kind: str
    source: tuple[str, ...]
    initiator: str | None
    origin_run_id: str
    public: bool
    scope_ref: str | None


class RunAccess(Protocol):
    @property
    def principal(self) -> "Principal": ...
    @property
    def sources(self) -> tuple[Source, ...]: ...
    def allows_tool_origin(self, run_id: str, source: tuple[str, ...]) -> bool: ...
    def check_active(self) -> None: ...
    async def recheck(self, *, sending: tuple[tuple[str, ...], str, str] | None = None) -> Permit | None: ...
    async def require(self, kind: str, source: tuple[str, ...], *, initiator: str,
                      arguments: dict, delegated: bool = False) -> "Permit": ...
    def track_tool(self, source: tuple[str, ...], initiator: str, available: Callable[[Source], bool]) -> None: ...
    async def adopt(self, sources: tuple[Source, ...], *, available: Callable[[Source], bool]) -> bool: ...
