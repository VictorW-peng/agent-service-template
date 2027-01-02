"""Ports supplied to the runtime by the composition root."""
import json
from collections.abc import Awaitable, Callable, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import datetime
from hashlib import sha256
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
    kind: Literal["app", "agent", "object", "data", "tool", "reuse", "knowledge_manage"]
    source: tuple[str, ...] = ()
    initiator: Literal["business", "model"] | None = None
    arguments: dict | None = field(default=None, repr=False)
    context: dict | None = field(default=None, repr=False)
    scope_ref: str | None = field(default=None, repr=False)
    origin_run_id: str | None = None
    session_id: str | None = None
    run_id: str | None = None


@dataclass(frozen=True, kw_only=True)
class KnowledgeTarget:
    app_id: str
    library_id: str
    name: str | None
    context: dict | None = field(default=None, repr=False)


@dataclass(frozen=True)
class WholeLibrary:
    """Grant read access to the entire target library."""


@dataclass(frozen=True)
class Documents:
    """Grant access to these documents, confirmed to belong to the target library."""
    ids: frozenset[str] = field(repr=False)


@dataclass(frozen=True)
class KnowledgeSource:
    library: str
    document_id: str
    chunk_id: str
    title: str
    version: str | None = None
    location: Mapping[str, int | str] | None = field(default=None, hash=False)

    def public(self):
        item = dict(library=self.library, document_id=self.document_id, chunk_id=self.chunk_id, title=self.title)
        if self.version is not None:
            item["version"] = self.version
        if self.location:
            item["location"] = dict(self.location)
        return item


@dataclass(frozen=True, kw_only=True)
class Citation(KnowledgeSource):
    number: int
    paths: tuple[str, ...] = ()

    def public(self):
        return dict(super().public(), number=self.number, paths=list(self.paths))


SearchStatus = Literal["hit", "empty", "denied", "access_unavailable", "timeout",
                       "unavailable", "disabled", "invalid_binding"]


@dataclass(frozen=True)
class Outcome:
    library: str | None
    status: SearchStatus | Literal["not_queried"]
    truncated: bool = False

    @property
    def successful(self) -> bool:
        return self.status in ("hit", "empty")


@dataclass(frozen=True)
class Hit:
    number: int
    text: str = field(repr=False)
    source: KnowledgeSource


@dataclass(frozen=True)
class KnowledgeResult:
    outcomes: tuple[Outcome, ...]
    items: tuple[Hit, ...]


KnowledgeScope = Callable[[Login, KnowledgeTarget], Awaitable[WholeLibrary | Documents | None]]


@dataclass(frozen=True, kw_only=True)
class Permit:
    scope_ref: str | None = field(default=None, repr=False)
    public: bool = False
    delegation: str | None = field(default=None, repr=False)


def canonical_json(value):
    """A compact, type-preserving JSON spelling shared by storage and callbacks."""
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def operation_digest(*parts):
    return sha256(canonical_json(parts).encode()).hexdigest()


def receipt_rule_ref(source, version, namespace):
    # A factory can give unrelated functions the same module and qualified name.
    if source[0] in ("local", "direct"):
        return operation_digest(source, version, namespace)
    return operation_digest(source, version)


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
    knowledge_delivery: dict | None = None
    on_committed: Callable[[], None] | None = field(default=None, repr=False, compare=False)


@dataclass(frozen=True, kw_only=True)
class DeliveredTurn:
    run_id: str
    question: str
    answer: str
    structured_output: dict | None
    citations: list[dict]


@dataclass(frozen=True, kw_only=True)
class ObservationSnapshot:
    run_id: str
    session_id: str
    app_name: str
    app_version: str | None
    template_version: str | None
    agent_id: str
    started_at: datetime
    revision: int
    finished_at: datetime | None = None
    duration_ms: int | None = None
    token_limit: int | None = None
    model_calls: int = 0
    input_tokens: int | None = None
    output_tokens: int | None = None
    usage_state: str = "none"
    details_complete: bool = True


@dataclass(frozen=True, kw_only=True)
class ObservationStep:
    step_id: str
    kind: str
    seq: int
    revision: int
    started_at: datetime
    status: str
    parent_step_id: str | None = None
    finished_at: datetime | None = None
    duration_ms: int | None = None
    reason: str | None = None
    first_response_ms: int | None = None
    input_tokens: int | None = None
    output_tokens: int | None = None
    resources: dict = field(default_factory=dict)


@dataclass(frozen=True, kw_only=True)
class AuditFields:
    action: str | None = None
    object_type: str | None = None
    object_id: str | None = None
    policy_id: str | None = None
    business_no: str | None = None


@dataclass(frozen=True, kw_only=True)
class ToolRef:
    invocation_id: str
    initiator: str
    source: str
    tool_name: str | None = None
    service_name: str | None = None
    service_version: str | None = None
    tool_version: str | None = None
    skill_name: str | None = None
    skill_release: str | None = None
    script: str | None = None
    operation_id: str | None = None
    original_run_no: str | None = None
    effect: str | None = None
    confirmation_mode: str | None = None
    related_invocation_id: str | None = None


@dataclass(frozen=True, kw_only=True)
class ToolOutcome:
    authorization: str
    basis: str | None
    dispatch: str
    outcome: str
    reason: str | None = None
    duration_ms: int | None = None
    request_id: str | None = None
    upstream_state: str | None = None
    evidence_source: str | None = None


@dataclass(frozen=True, kw_only=True)
class AuditRecord(AuditFields, ToolRef, ToolOutcome):
    run_id: str
    session_id: str
    app_name: str
    app_version: str | None
    agent_id: str


class ModelCall(Protocol):
    model_call_id: str

    def check_budget(self) -> None: ...
    def sent(self) -> None: ...
    def progress(self) -> None: ...
    def usage(self, input_tokens: int | None, output_tokens: int | None) -> None: ...
    async def close(self, outcome: str, *, reason: str | None = None) -> None: ...


@dataclass(frozen=True, kw_only=True)
class ConfirmationResult:
    executed_at: datetime | None = field(repr=False)
    result_summary: str | None = field(repr=False)


class ToolAudit(Protocol):
    async def prepare(self, basis: str, fields: AuditFields | None = None) -> None: ...
    def dispatched(self) -> None: ...
    async def finish(self, outcome: ToolOutcome, fields: AuditFields | None = None, *,
                     confirmation: ConfirmationResult | None = None) -> bool: ...


class Step(Protocol):
    step_id: str

    async def close(self, status: str, *, reason: str | None = None, resources: dict | None = None) -> None: ...


class Observation(Protocol):
    run_id: str
    app_version: str | None
    template_version: str | None

    def configure(self, token_limit: int | None) -> None: ...
    def check_budget(self) -> None: ...
    def timeout(self, stage: str, elapsed_ms: int) -> None: ...
    def model(self, meta: dict, *, parent_step_id: str | None = None) -> ModelCall: ...
    def tool(self, ref: ToolRef, *, parent_step_id: str | None = None, started: float | None = None) -> ToolAudit: ...
    def start_step(self, kind: str, *, parent_step_id: str | None = None) -> Step: ...
    async def step(self, record: ObservationStep) -> None: ...
    async def end(self, committed_status: str, *, stage: str | None = None) -> None: ...


class ApprovedProgress(dict):
    """Only the per-invocation reporter can enqueue a public milestone."""


class ApprovedBatch(dict):
    """Internal marker for batches produced by an approved description source."""


def thinking_identity(data):
    reply, index = data.get("reply_id"), data.get("block_index")
    if (isinstance(reply, str) and 0 < len(reply) <= 128 and reply.isprintable()
            and type(index) is int and 0 <= index < 2**31):
        return reply, index
    return None


@dataclass(frozen=True)
class AcceptedRun:
    base_branch: tuple[str, ...] = field(default=(), kw_only=True)
    publish_progress: Callable[[str, str], Awaitable[None]] | None = field(
        default=None, kw_only=True, repr=False, compare=False)
    read_delivered: Callable[[str], Awaitable[dict]] | None = field(
        default=None, kw_only=True, repr=False, compare=False)
    publish_thinking: Callable | None = field(default=None, kw_only=True, repr=False, compare=False)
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
    operations: object | None = field(default=None, kw_only=True, repr=False, compare=False)
    observation: "Observation | None" = field(default=None, kw_only=True, repr=False, compare=False)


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
    minimum: int = 0


CommittedEvent = dict[str, object]
Emit = Callable[[str, dict], Awaitable[None]]


class Executor(Protocol):
    def can_restore(self, base: dict) -> bool: ...
    def can_reuse(self, source: "Source") -> bool: ...
    def rebuild(self, session_id: str, turns: list[DeliveredTurn]) -> dict: ...

    async def execute(self, session_id: str, run_id: str, input: str, input_message_id: str,
                      base_state: dict | None, emit: Emit, stop_requested: Callable[[], bool],
                      *, accepted: AcceptedRun, expires_at: float) -> ExecutionState: ...

    async def stop(self, run_id: str) -> None: ...


class ReplyReader(Protocol):
    async def title(self, sid: str) -> str | None: ...
    async def read_replies(self, sid: str, reply_ids: list[str]) -> list[dict]: ...
    async def delete_session(self, sid: str, *, legacy: bool = False) -> None: ...


@dataclass(frozen=True)
class OperationKey:
    namespace: str
    reference: str


@dataclass(frozen=True)
class Preview:
    action: str
    target: str
    parameters: dict
    impact: str
    revision: str | None = None


@dataclass(frozen=True)
class Proceed:
    pass


@dataclass(frozen=True)
class Changed:
    new_preview: Preview


@dataclass(frozen=True)
class Denied:
    pass


@dataclass(frozen=True)
class Unnecessary:
    pass


@dataclass(frozen=True)
class WriteEvidence:
    state: Literal["completed", "not_sent", "rejected", "unknown"]
    source: str
    business_reference: str | None = None
    value: object | None = field(default=None, repr=False)
    resubmission_allowed: bool = False
    executed_at: datetime | None = field(default=None, repr=False)
    result_summary: str | None = field(default=None, repr=False)


def valid_write_evidence(value):
    return isinstance(value, WriteEvidence) and value.state in ("completed", "rejected", "not_sent", "unknown")


@dataclass(frozen=True, kw_only=True)
class OperationContext:
    principal: Principal
    app_id: str
    original_run_id: str
    run_id: str
    invocation_id: str
    initiator: str
    source: tuple[str, ...]
    arguments: dict = field(repr=False)
    context: object | None = field(default=None, repr=False)
    operation_id: str | None = None


@dataclass(frozen=True, kw_only=True)
class BoundCall:
    invocation_id: str
    initiator: str
    source: tuple[str, ...]
    arguments: dict = field(repr=False)
    policy: object
    authorize: Callable[[], Awaitable[object]]
    revalidate: Callable[[], Awaitable[object]]
    check_active: Callable[[], None]
    version: str | None = None
    on_error: Callable[[BaseException], Awaitable[None]] | None = None
    lookup: Callable[["BoundCall", dict, str], Awaitable[WriteEvidence | None]] | None = None


class RunStore(Protocol):
    async def open_confirmation(self, rid, cid, *, invocation_id, binding_digest, preview, expires_at,
                                operation_id=None) -> dict: ...
    async def resolve_confirmation(self, rid, cid, decision=None, *, reason=None) -> dict: ...
    async def abandon_confirmation(self, rid, invocation_id, cid, reason): ...
    async def reserve_write(self, rid, invocation_id, *, key_digest, source_ref, rule_ref) -> dict: ...
    async def unverified_writes(self, rid) -> list[dict]: ...
    async def arm_dispatch(self, rid, invocation_id, *, confirmation_id=None, binding_digest=None,
                           operation_id=None, bound_digest=None, retry_rejected=None): ...
    async def save_observation(self, snapshot: ObservationSnapshot, step: ObservationStep | None = None): ...
    async def prepare_audit(self, record: AuditRecord): ...
    async def finish_audit(self, record: AuditRecord, *, confirmation: ConfirmationResult | None = None): ...
    async def accept(self, input: str, session_id=None, context=None, *, output_type=None) -> dict: ...
    async def retry_input(self, rid: str) -> RetryInput: ...
    async def retry(self, rid: str, context=None, *, output_type=None) -> dict: ...
    async def execution(self, rid: str) -> dict: ...
    async def structured_manifests(self, sid: str, run_ids: tuple[str, ...]) -> dict[str, dict | None]: ...
    async def bind(self, rid: str, queue_item_id=None, reply_id=None): ...
    async def stage_output(self, rid: str, reply_id: str, value: dict, *,
                           check_active: Callable[[], None] | None = None) -> None: ...
    async def append(self, rid: str, event_type: str, payload: dict, *, boot_id=None, source_entry_id=None,
                     check_active: Callable[[], None] | None = None) -> CommittedEvent | None: ...
    async def can_read(self, rid: str) -> bool: ...
    async def read_fragments(self, current_run_id: str, owner_run_id: str, ref: str,
                             first_part: int, last_part: int) -> tuple[Fragment, ...]: ...
    async def finish(self, rid: str, status: str, *, state=None, manifest=None, fragments=(), knowledge_delivery=None,
                     error_code=None, error_message=None, internal_reason=None,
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
    def owner(self) -> Owner: ...
    @property
    def login(self) -> Login: ...
    @property
    def authorization_deadline(self) -> float: ...
    @property
    def principal(self) -> "Principal": ...
    @property
    def sources(self) -> tuple[Source, ...]: ...
    async def knowledge_scope(self, library_id: str, name: str) -> WholeLibrary | Documents | None: ...
    async def use_knowledge(self, library_id: str, name: str) -> WholeLibrary | Documents | None: ...
    def allows_tool_origin(self, run_id: str, source: tuple[str, ...]) -> bool: ...
    def begin_thinking(self, reply: str, request: bytes | None) -> str | None: ...
    def end_thinking(self, proof: str) -> None: ...
    def allows_thinking(self, reply: str, proof: str) -> bool: ...
    def check_active(self) -> None: ...
    async def recheck(self, *, sending: tuple[tuple[str, ...], str, str] | None = None) -> Permit | None: ...
    async def require(self, kind: str, source: tuple[str, ...], *, initiator: str,
                      arguments: dict, delegated: bool = False) -> "Permit": ...
    def track_tool(self, source: tuple[str, ...], initiator: str, available: Callable[[Source], bool]) -> None: ...
    async def adopt(self, sources: tuple[Source, ...], *, available: Callable[[Source], bool]) -> bool: ...


@dataclass(frozen=True, kw_only=True)
class ToolCallRef:
    run_id: str
    invocation_id: str
    operation_id: str | None = field(default=None, kw_only=True)


_tool_identity: ContextVar["_ToolBinding | None"] = ContextVar("current_tool_identity", default=None)


@dataclass(repr=False)
class _ToolBinding:
    principal: Principal
    delegation: str | None
    check_active: Callable[[], None]
    call: ToolCallRef
    progress: Callable[[str], Awaitable[None]] | None = None
    active: bool = True
    http_read: object = field(default_factory=object)
    http_write: object = field(default_factory=object)


@contextmanager
def tool_identity(principal: Principal, delegation: str | None, check_active: Callable[[], None], call: ToolCallRef,
                  *, progress=None):
    # Copied contexts in background tasks and threads share this revocable binding.
    binding = _ToolBinding(principal, delegation, check_active, call, progress)
    token = _tool_identity.set(binding)
    try:
        yield
    finally:
        binding.active = False
        binding.delegation = None
        _tool_identity.reset(token)


def _active_tool_binding() -> _ToolBinding:
    binding = _tool_identity.get()
    if binding is None or not binding.active:
        raise RuntimeError("No active tool invocation")
    binding.check_active()
    return binding


def current_tool_principal() -> Principal:
    return _active_tool_binding().principal


def current_tool_call() -> ToolCallRef:
    return _active_tool_binding().call


async def report_tool_progress(stage: Literal["page", "items", "batch"], count: int) -> None:
    """Report a completed public milestone from within the active tool body."""
    formats = {"page": "已读取第 {} 页", "items": "已处理 {} 条", "batch": "已完成第 {} 批"}
    if type(stage) is not str or stage not in formats or type(count) is not int or not 0 <= count < 2**53:
        raise ValueError("Invalid tool milestone")
    binding = _active_tool_binding()
    if binding.progress:
        await binding.progress(formats[stage].format(count))


def current_delegation() -> str | None:
    return _active_tool_binding().delegation


def read_request_extensions() -> dict[str, object]:
    """Mark a read-only HTTPX request within the current operation."""
    return {"agent.operation": _active_tool_binding().http_read}


def write_request_extensions() -> dict[str, object]:
    """Mark the single write request for the current HTTP operation."""
    return {"agent.operation": _active_tool_binding().http_write}


def classify_http_request_kind(extensions: Mapping[str, object]) -> Literal["read", "write", "invalid"] | None:
    binding = _active_tool_binding()
    marker = extensions.get("agent.operation")
    if marker is binding.http_write:
        return "write"
    if marker is binding.http_read:
        return "read"
    if "agent.operation" in extensions:
        return "invalid"
    return None
