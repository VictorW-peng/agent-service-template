"""Public declarations for the business application."""
import json
import math
import ntpath
import re
from collections.abc import AsyncIterator, Awaitable, Callable, Iterable, Mapping
from contextlib import AbstractAsyncContextManager, asynccontextmanager, contextmanager
from contextvars import ContextVar
from dataclasses import KW_ONLY, dataclass, field
from inspect import isasyncgenfunction, iscoroutinefunction, isfunction, signature
from pathlib import Path
from types import MappingProxyType
from typing import Generic, Literal, Protocol, TypeVar

from agentscope.agent import Agent
from agentscope.middleware import MiddlewareBase
from agentscope.app.storage import AgentData
from fastapi import APIRouter, Request
from mcp.types import CallToolResult
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncConnection

from .runtime.errors import BusinessFailure, OperationNotExecuted, valid_public_text
from .runtime.contracts import (
    Changed, Denied, OperationContext, OperationKey, Preview, Proceed, Unnecessary, WriteEvidence,
    AccessTarget, AuditFields, Citation, Login, Owner, Permit, Principal, ReadTarget, Recheck, canonical_json,
    Documents, Hit, KnowledgeResult, KnowledgeScope, KnowledgeSource, KnowledgeTarget, Outcome, WholeLibrary,
)
from .db.declarations import BusinessSchema, TableGrant


@dataclass(frozen=True, kw_only=True)
class AccessPolicy:
    resolve: Callable[[Request], Awaitable[Login | None]]
    decide: Callable[[Login, AccessTarget], Awaitable[Permit | None]]
    knowledge_scope: KnowledgeScope | None = None


@dataclass(frozen=True, kw_only=True)
class Branding:
    name: str | None = None
    welcome: str = ""
    suggestions: tuple[str, ...] = ()


_PROMPT_PLACEHOLDER = re.compile(r"\{\{([A-Za-z_][A-Za-z0-9_]*)\}\}")


def _parse_prompt_template(template: str) -> tuple[tuple[tuple[str, str | None], ...], frozenset[str]]:
    if not isinstance(template, str):
        raise TypeError("Prompt template must be text")
    if "\x00" in template:
        raise ValueError("Prompt template must not contain NUL bytes")
    parts: list[tuple[str, str | None]] = []
    keys: set[str] = set()
    position = 0
    while True:
        start = template.find("{{", position)
        if start == -1:
            if position < len(template):
                parts.append((template[position:], None))
            break
        if start > position:
            parts.append((template[position:start], None))
        match = _PROMPT_PLACEHOLDER.match(template, start)
        if match is None:
            raise ValueError("Invalid prompt template placeholder syntax")
        key = match.group(1)
        keys.add(key)
        parts.append(("", key))
        position = match.end()
    return tuple(parts), frozenset(keys)


def template_placeholders(template: str) -> frozenset[str]:
    """Validate {{key}} placeholder syntax and return declared parameter names."""
    _, declared = _parse_prompt_template(template)
    return declared


def render_template(template: str, params: Mapping[str, str] | None = None) -> str:
    """Strictly substitute literal {{key}} placeholders in a single pass."""
    parts, declared = _parse_prompt_template(template)
    if params is None:
        values: dict[str, str] = {}
    elif isinstance(params, Mapping):
        values = dict(params)
    else:
        raise TypeError("Prompt template parameters must be a mapping")
    missing = declared - values.keys()
    if missing:
        raise ValueError("Missing prompt template parameters: " + ", ".join(sorted(missing)))
    extra = values.keys() - declared
    if extra:
        raise ValueError("Unexpected prompt template parameters: " + ", ".join(sorted(extra)))
    for key, value in values.items():
        if type(value) is not str:
            raise TypeError(f"Prompt template parameter {key!r} must be a string")
        if "\x00" in value:
            raise ValueError(f"Prompt template parameter {key!r} must not contain NUL bytes")
    return "".join(literal if key is None else values[key] for literal, key in parts)


def validate_prompt_path(relative: str) -> str:
    """Validate a canonical POSIX-style relative path beneath a prompt root."""
    if not isinstance(relative, str) or not relative or "\x00" in relative or "\\" in relative:
        raise ValueError(f"Invalid prompt path: {relative!r}")
    if relative.startswith("/") or relative.endswith("/"):
        raise ValueError(f"Invalid prompt path: {relative!r}")
    parts = relative.split("/")
    for part in parts:
        if (not part or part in (".", "..") or part.endswith((".", " "))
                or ":" in part or ntpath.isreserved(part)):
            raise ValueError(f"Invalid prompt path: {relative!r}")
    return relative


def read_prompt_file(root: Path, relative: str) -> str:
    """Read a UTF-8 prompt file strictly contained within root, blocking symlink escapes."""
    normalized = validate_prompt_path(relative)
    try:
        base = root.resolve(strict=True)
    except OSError as exc:
        raise ValueError(f"Prompt directory is unavailable: {root}") from exc
    if not base.is_dir():
        raise ValueError(f"Prompt directory is unavailable: {root}")
    candidate = root.joinpath(*normalized.split("/"))
    try:
        resolved = candidate.resolve(strict=True)
    except OSError as exc:
        raise ValueError(f"Prompt file not found: {normalized}") from exc
    if not resolved.is_relative_to(base):
        raise ValueError(f"Prompt path escapes prompt root: {normalized}")
    if not resolved.is_file():
        raise ValueError(f"Prompt path is not a regular file: {normalized}")
    try:
        text = resolved.read_bytes().decode("utf-8-sig")
    except (OSError, UnicodeDecodeError) as exc:
        raise ValueError(f"Prompt file is not valid UTF-8 text: {normalized}") from exc
    if "\x00" in text:
        raise ValueError(f"Prompt file contains NUL bytes: {normalized}")
    return text.replace("\r\n", "\n").replace("\r", "\n")


@dataclass(frozen=True, kw_only=True)
class BusinessPrompts:
    instructions: tuple[str, ...]
    requirements: Mapping[str, str] = field(default_factory=dict)
    compression: str | None = None

    def __post_init__(self):
        if (not isinstance(self.instructions, tuple) or not self.instructions
                or not all(isinstance(path, str) for path in self.instructions)):
            raise ValueError("BusinessPrompts.instructions must be a non-empty tuple of relative paths")
        seen = set()
        for path in self.instructions:
            normalized = validate_prompt_path(path)
            if normalized in seen:
                raise ValueError(f"Duplicate instruction prompt path: {path}")
            seen.add(normalized)
        if not isinstance(self.requirements, Mapping):
            raise ValueError("BusinessPrompts.requirements must be a mapping")
        requirements = dict(self.requirements)
        for name, path in requirements.items():
            if not valid_public_text(name) or name != name.strip():
                raise ValueError(f"Invalid requirement prompt name: {name!r}")
            validate_prompt_path(path)
        object.__setattr__(self, "requirements", MappingProxyType(requirements))
        if self.compression is not None:
            validate_prompt_path(self.compression)


def tokens(path):
    if not valid_public_text(path, allow_blank=True) or (path and not path.startswith("/")) or re.search("~[^01]|~$", path):
        raise ValueError("Invalid retention JSON Pointer")
    parts = [key.replace("~1", "/").replace("~0", "~") for key in path.split("/")[1:]]
    if any(key in {"*", "-"} or re.fullmatch("-[0-9]+", key) for key in parts):
        raise ValueError("Unsupported retention index")
    return parts


@dataclass(frozen=True, kw_only=True)
class Keep:
    scope: Literal["session", "object"]
    fields: tuple[str, ...]
    evidence: tuple[str, ...] = ()
    each: str | None = None

    def __post_init__(self):
        if self.scope not in ("session", "object") or not self.fields:
            raise ValueError("Keep requires a valid scope and fields")
        if not isinstance(self.fields, tuple) or not isinstance(self.evidence, tuple):
            raise ValueError("Keep paths must be tuples")
        if self.each is not None:
            tokens(self.each)
        paths = self.fields + self.evidence
        for path in paths:
            tokens(path)
        if len(paths) != len(set(paths)):
            raise ValueError("Duplicate Keep path")


def validate_retention(retain, schema=None):
    if not isinstance(retain, tuple) or not all(isinstance(k, Keep) for k in retain):
        raise ValueError("retain must be a tuple of Keep declarations")
    seen = set()
    for keep in retain:
        for path in keep.fields + keep.evidence:
            key = keep.scope, keep.each, path
            if key in seen:
                raise ValueError("Duplicate retention selection")
            seen.add(key)
            if schema is not None:
                prefix = [] if keep.each is None else [*tokens(keep.each), None]
                if not possible(schema, schema, prefix + tokens(path)):
                    raise ValueError(f"Unknown retention path {key}")


def possible(root, node, parts):
    if node is False:
        return False
    if not parts or node is True or node == {}:
        return True
    if "$ref" in node:
        node = select(root, node["$ref"][1:])
    for union in ("anyOf", "oneOf"):
        if union in node:
            return any(possible(root, branch, parts) for branch in node[union])
    key, *rest = parts
    if node.get("type") == "array":
        return (key is None or is_index(key)) and possible(root, node.get("items", {}), rest)
    if node.get("type") == "object" and key is not None:
        child = node.get("properties", {}).get(key, node.get("additionalProperties", True))
        return possible(root, child, rest)
    return "type" not in node


def is_index(key):
    return re.fullmatch("0|[1-9][0-9]*", key) is not None


def select(value, path):
    for key in tokens(path):
        if isinstance(value, list) and is_index(key):
            value = value[int(key)]
        elif isinstance(value, dict):
            value = value[key]
        else:
            raise KeyError
    return value


@dataclass(frozen=True, kw_only=True)
class OutputType:
    name: str
    description: str
    schema: type[BaseModel]
    retain: tuple[Keep, ...] = ()

    def __post_init__(self):
        validate_retention(self.retain)


ToolValue = str | dict[str, object] | list[object]
T = TypeVar("T")


@dataclass(frozen=True, kw_only=True)
class ToolResultRule(Generic[T]):
    """Choose the model-visible and public values from one raw tool result."""

    model: Callable[..., ToolValue] | None = None
    public: Callable[..., ToolValue] | Literal["same"] | None = None
    model_max_chars: int | None = None
    public_max_chars: int | None = None
    retain: tuple[Keep, ...] = ()

    def __post_init__(self):
        validate_retention(self.retain)


@dataclass(frozen=True, kw_only=True)
class SkillScripts:
    name: str
    script: str | None = None


type ToolKey = Callable | tuple[str, str] | SkillScripts


@dataclass(frozen=True, kw_only=True)
class ScriptReceipt:
    invocation_id: str
    skill: str
    script: str
    status: str
    model_complete: bool
    output_status: str | None


@dataclass(frozen=True, init=False)
class RunResult:
    """Read-only values confirmed for one run before its post-save callback."""

    output_type: str | None
    answer: str
    script_receipts: tuple[ScriptReceipt, ...]
    citations: tuple[Citation, ...]
    _snapshot: str | None = field(repr=False)

    def __init__(self, *, output_type: str | None = None, answer: str = "",
                 structured_output: dict | None = None, script_receipts: tuple[ScriptReceipt, ...] = (),
                 citations: tuple[Citation, ...] = ()):
        object.__setattr__(self, "citations", tuple(citations))
        object.__setattr__(self, "script_receipts", tuple(script_receipts))
        object.__setattr__(self, "output_type", output_type)
        object.__setattr__(self, "answer", answer)
        encoded = None if structured_output is None else canonical_json(structured_output)
        object.__setattr__(self, "_snapshot", encoded)

    @property
    def structured_output(self) -> dict | None:
        return None if self._snapshot is None else json.loads(self._snapshot)


@dataclass(frozen=True, kw_only=True)
class ConfirmationGrant:
    """The approved MCP-05 write. Arguments are represented only by their digest."""

    issuer: str
    ttl_seconds: int
    audience: str
    subject: str = field(repr=False)
    app: str
    tool: str
    operation_id: str
    args_digest: str = field(repr=False)


class ConfirmationSigner(Protocol):
    async def sign(self, grant: ConfirmationGrant) -> str: ...


@dataclass(frozen=True, kw_only=True)
class ReadOnly:
    confirmation: Literal["direct", "confirm"] = "direct"
    describe: Callable | None = None
    recheck: Callable | None = None
    kind: Literal["read"] = field(init=False, default="read")

    def __post_init__(self):
        _check_operation(self)


@dataclass(frozen=True, kw_only=True)
class WriteOperation:
    identify: Callable
    describe: Callable | None = None
    confirmation: Literal["direct", "confirm"] = "confirm"
    low_risk: bool = False
    recheck: Callable | None = None
    receipt: object | None = None
    kind: Literal["write"] = field(init=False, default="write")

    def __post_init__(self):
        if type(self.low_risk) is not bool or self.confirmation == "direct" and not self.low_risk:
            raise ValueError("WriteOperation direct requires low_risk=True")
        _check_callback(self.identify, 1, "identify", synchronous=True)
        _check_operation(self)
        if self.receipt is not None:
            _check_callback(getattr(self.receipt, "classify", None), 2, "receipt.classify", synchronous=True)
            if (lookup := getattr(self.receipt, "lookup", None)) is not None:
                if not iscoroutinefunction(lookup) and not iscoroutinefunction(getattr(lookup, "__call__", None)):
                    raise ValueError("receipt.lookup must be async")
                _check_callback(lookup, 2, "receipt.lookup")
            if (restore := getattr(self.receipt, "restore", None)) is not None:
                _check_callback(restore, 2, "receipt.restore")


def _check_operation(operation):
    if operation.confirmation not in ("confirm", "direct"):
        raise ValueError("Invalid confirmation mode")
    if operation.confirmation == "confirm" or operation.describe is not None:
        _check_callback(operation.describe, 1, "describe")
    if operation.recheck is not None:
        _check_callback(operation.recheck, 2, "recheck")


def _check_callback(fn, count, where, *, synchronous=False):
    if not callable(fn):
        raise ValueError(f"{where} must be callable")
    for callback in (fn, fn.__call__):
        if isasyncgenfunction(callback) or synchronous and iscoroutinefunction(callback):
            raise ValueError(f"{where} must be synchronous" if synchronous else f"Invalid {where}")
    try:
        signature(fn).bind(*([None] * count))
    except (ValueError, TypeError):
        raise ValueError(f"{where} must accept {count} arguments") from None


@dataclass(frozen=True)
class ToolAdapterSet:
    operations: Mapping[str, ReadOnly | WriteOperation] = field(default_factory=dict)
    results: Mapping[str, ToolResultRule] = field(default_factory=dict)

    def __post_init__(self):
        for name in ("operations", "results"):
            values = getattr(self, name)
            if not isinstance(values, Mapping):
                raise ValueError(f"ToolAdapterSet.{name} must be a mapping")
            object.__setattr__(self, name, MappingProxyType(dict(values)))


@dataclass(frozen=True)
class RequireConfirmation:
    target: ToolKey
    describe: Callable | None = None

    def __post_init__(self):
        if self.describe is not None:
            _check_callback(self.describe, 1, "require_confirmation.describe")


@dataclass(frozen=True)
class ToolPolicy:
    function: Callable
    operation: ReadOnly | WriteOperation | None
    result: ToolResultRule | None


def validate_result_rule(rule, where):
    if not isinstance(rule, ToolResultRule):
        raise ValueError(f"{where} must be a ToolResultRule")
    if rule.model is None:
        raise ValueError(f"{where}.model: model selector is required")
    _check_callback(rule.model, 2, f"{where}.model", synchronous=True)
    if rule.public is not None and rule.public != "same":
        if not callable(rule.public):
            raise ValueError(f"{where}.public must be a selector, 'same' or None")
        _check_callback(rule.public, 2, f"{where}.public", synchronous=True)
    for field in ("model_max_chars", "public_max_chars"):
        value = getattr(rule, field)
        if value is not None and (type(value) is not int or value <= 0):
            raise ValueError(f"{where}.{field} must be a positive integer or None")


def tool_policy(operation, *, result=None):
    def decorate(fn):
        if not isfunction(fn) or hasattr(fn, "__tool_policy__"):
            raise ValueError("Invalid or duplicate tool policy")
        if operation is not None and type(operation) not in (ReadOnly, WriteOperation):
            raise ValueError("Invalid tool operation")
        if result is not None:
            validate_result_rule(result, f"{fn.__name__}.result")
        fn.__tool_policy__ = ToolPolicy(fn, operation, result)
        return fn
    return decorate


def read_only_tools(*functions):
    for fn in functions:
        tool_policy(ReadOnly())(fn)


@dataclass(frozen=True)
class DirectTool:
    http: Callable | None
    timeout: float
    public_result: Callable | None


def direct_tool(*, http=None, timeout=20, public_result=None, operation=None, result=None):
    if type(timeout) not in (int, float) or timeout <= 0 or not math.isfinite(timeout):
        raise ValueError("direct_tool timeout must be a finite positive number")

    def decorate(fn):
        tool_policy(operation, result=result)(fn)
        fn.__direct_tool__ = DirectTool(http, timeout, public_result)
        return fn
    return decorate


@dataclass(frozen=True, kw_only=True)
class ToolCallRef:
    run_id: str
    invocation_id: str
    operation_id: str | None = field(default=None, kw_only=True)


@dataclass(frozen=True, kw_only=True)
class ToolAuditView(ToolCallRef):
    phase: Literal["prepare", "finish"]
    initiator: str
    source: str
    tool_name: str | None
    service_name: str | None
    authorization: str
    basis: str | None
    dispatch: str
    outcome: str
    reason: str | None
    receipt: object | None = field(repr=False)


_tool_identity = ContextVar("current_tool_identity", default=None)


@contextmanager
def tool_identity(principal, delegation, check_active, call):
    # Copied contexts in background tasks and threads share this revocable binding.
    binding = _ToolBinding(principal, delegation, check_active, call)
    token = _tool_identity.set(binding)
    try:
        yield
    finally:
        binding.active = False
        binding.delegation = None
        _tool_identity.reset(token)


@dataclass(repr=False)
class _ToolBinding:
    principal: Principal
    delegation: str | None
    check_active: Callable[[], None]
    call: ToolCallRef
    active: bool = True
    http_read: object = field(default_factory=object)
    http_write: object = field(default_factory=object)


def _identity() -> _ToolBinding:
    binding = _tool_identity.get()
    if binding is None or not binding.active:
        raise RuntimeError("No active tool invocation")
    binding.check_active()
    return binding


def current_tool_principal() -> Principal:
    return _identity().principal


def current_tool_call() -> ToolCallRef:
    return _identity().call


def current_delegation() -> str | None:
    return _identity().delegation


def read_request_extensions() -> dict[str, object]:
    """Mark a read-only HTTPX request within the current operation."""
    return {"agent.operation": _identity().http_read}


def write_request_extensions() -> dict[str, object]:
    """Mark the single write request for the current HTTP operation."""
    return {"agent.operation": _identity().http_write}


def http_request_kind(extensions):
    binding = _identity()
    marker = extensions.get("agent.operation")
    if marker is binding.http_write:
        return "write"
    if marker is binding.http_read:
        return "read"
    if "agent.operation" in extensions:
        raise DirectCallError("denied")
    return None


class DirectCallError(Exception):
    def __init__(self, kind: str):
        self.kind = kind
        super().__init__({
            "denied": "工具不可用。",
            "invalid_arguments": "工具参数无效。",
            "timeout": "工具调用超时，结果未知。",
            "failed": "工具调用失败。",
        }[kind])


Summarizer = Callable[[CallToolResult], str | dict | None]


@dataclass(frozen=True)
class Run[C]:
    input: str
    session_id: str
    run_id: str
    retry_of_run_id: str | None
    original_run_id: str
    context: C | None
    _check_active: Callable[[], None] = field(repr=False, compare=False)
    _transaction: Callable[[bool], AbstractAsyncContextManager[AsyncConnection]] = field(repr=False, compare=False)
    _call_mcp: Callable[[str, str, dict, Summarizer | None], Awaitable[CallToolResult]] = field(repr=False, compare=False)
    _call_direct: Callable = field(repr=False, compare=False)
    _update_prompt: Callable[[str | None, str | None], None] = field(repr=False, compare=False)
    _: KW_ONLY
    principal: "Principal | None" = field(default=None, repr=False)
    output_type: str | None = None
    _read_asset: Callable[[str, str], Awaitable[bytes]] | None = field(default=None, repr=False, compare=False)
    _authorize_data: Callable | None = field(default=None, repr=False, compare=False)
    _call_local: Callable | None = field(default=None, repr=False, compare=False)
    _search_knowledge: Callable | None = field(default=None, repr=False, compare=False)
    _render_prompt: Callable[[str, Mapping[str, str]], str] | None = field(default=None, repr=False, compare=False)

    def render_prompt(self, name: str, /, **params: str) -> str:
        """Render a registered business requirement template with strict literal placeholders."""
        self._check_active()
        if not isinstance(name, str) or not name.strip():
            raise ValueError("Prompt template name must be a non-empty string")
        if self._render_prompt is None:
            raise KeyError(f"Unknown requirement prompt template: {name}")
        return self._render_prompt(name, params)

    async def search_knowledge(self, query: str, *, libraries: tuple[str, ...] | list[str] | None = None,
                               for_model: Callable[[KnowledgeResult], Iterable[int]] | None = None) -> KnowledgeResult:
        """Search within this run. A synchronous selector may share numbers from this batch."""
        self._check_active()
        if self._search_knowledge is None:
            return KnowledgeResult((Outcome(None, "disabled"),), ())
        return await self._search_knowledge(query, libraries=libraries, for_model=for_model)

    async def read_skill_asset(self, *, skill: str, path: str) -> bytes:
        """Read an assets/ file from a Skill selected before the current model step."""
        self._check_active()
        if self._read_asset is None:
            raise ValueError("Skill asset unavailable")
        data = await self._read_asset(skill, path)
        self._check_active()
        return data

    async def call_local(self, fn, /, *, summarize=None, **arguments):
        self._check_active()
        if self._call_local is None:
            raise DirectCallError("denied")
        return await self._call_local(fn, arguments, summarize)

    async def authorize_data(self, name: str, /, **arguments) -> Permit:
        """Authorize this concrete business operation immediately before fetching data."""
        self._check_active()
        if not isinstance(name, str) or not name.strip() or self._authorize_data is None:
            raise ValueError("A bound data operation is required")
        permit = await self._authorize_data("data", (name,), initiator="business",
                                            arguments=json.loads(canonical_json(arguments)))
        self._check_active()
        return permit

    def update_prompt(self, *, requirements: str | None = None, data: dict | None = None) -> None:
        """Replace supplied fields for subsequent inference. Empty values clear them."""
        self._check_active()
        if requirements is not None and not isinstance(requirements, str):
            raise TypeError("requirements must be text")
        encoded = None
        if data is not None:
            if not isinstance(data, dict):
                raise TypeError("data must be a dictionary")
            try:
                encoded = json.dumps(data, ensure_ascii=False, allow_nan=False) if data else ""
            except (TypeError, ValueError, RecursionError):
                raise ValueError("Invalid JSON business data") from None
        self._update_prompt(requirements, encoded)

    async def call_direct(self, fn, /, *, summarize=None, **arguments):
        self._check_active()
        return await self._call_direct(fn, arguments, summarize)

    async def call_mcp(self, service: str, name: str, arguments: dict, *,
                       summarize: Summarizer | None = None) -> CallToolResult:
        """Call a business-selected tool. Never forward a model-selected name."""
        self._check_active()
        return await self._call_mcp(service, name, arguments, summarize)

    @asynccontextmanager
    async def transaction(self, *, readonly: bool = False) -> AsyncIterator[AsyncConnection]:
        """Open a short business transaction. Read-only queries remain available after a refusal."""
        self._check_active()
        async with self._transaction(readonly) as conn:
            self._check_active()
            yield conn


@asynccontextmanager
async def business_transaction(request: Request) -> AsyncIterator[AsyncConnection]:
    async with request.app.state.business_transaction() as conn:
        yield conn


def principal_for(request: Request) -> Principal:
    """Read the identity verified for this protected request."""
    access = getattr(request.state, "access", None)
    if access is None:
        raise RuntimeError("Request has no authenticated principal")
    return access.principal


def run_for(agent: Agent) -> Run:
    run = getattr(agent, "_business_run", None)
    if run is None:
        raise RuntimeError("Agent is not bound to a run")
    run._check_active()
    return run


@dataclass(frozen=True, kw_only=True)
class KnowledgePlan:
    mode: Literal["off", "auto", "agentic", "combined"] | None = None
    libraries: tuple[str, ...] | None = None
    required: tuple[str, ...] | None = None
    evidence: Literal["assist", "required"] | None = None
    query: str | None = field(default=None, repr=False)
    fields: tuple[str, ...] | None = None


def knowledge_plan(config, *layers):
    if config is None:
        return None
    mode, libraries = config.mode, tuple(config.libraries)
    required, evidence, query, fields = (), "assist", None, ()
    for layer in layers:
        if layer is None:
            continue
        if not isinstance(layer, KnowledgePlan):
            raise ValueError("Invalid knowledge plan")
        for names in (layer.libraries, layer.required, layer.fields):
            if names is not None and (not isinstance(names, tuple) or not all(map(valid_public_text, names))
                                      or len(set(names)) != len(names)):
                raise ValueError("Invalid knowledge selection")
        if layer.mode is not None:
            if layer.mode not in ("off", "auto", "agentic", "combined"):
                raise ValueError("Invalid knowledge mode")
            if mode != "off":
                mode = layer.mode
        if layer.libraries is not None:
            if not set(layer.libraries) <= set(libraries):
                raise ValueError("Unknown or excluded knowledge library")
            libraries = tuple(name for name in libraries if name in layer.libraries)
        if layer.required is not None:
            required = tuple(dict.fromkeys((*required, *layer.required)))
        if not set(required) <= set(libraries):
            raise ValueError("Required library excluded")
        if layer.evidence is not None:
            if layer.evidence not in ("assist", "required"):
                raise ValueError("Invalid knowledge evidence")
            evidence = layer.evidence
        if layer.fields is not None:
            fields = layer.fields
        if fields and (evidence != "required" or not all(tokens(path) for path in fields)):
            raise ValueError("Invalid knowledge fields")
        if layer.query is not None:
            if not valid_public_text(layer.query) or len(layer.query.strip()) > 16000:
                raise ValueError("Invalid knowledge query")
            query = layer.query.strip()
    if mode != "off":
        libraries = tuple(name for name in libraries if config.libraries[name].enabled or name in required)
        return KnowledgePlan(mode=mode, libraries=libraries, required=required,
                             evidence=evidence, query=query, fields=fields)


@dataclass(frozen=True, kw_only=True)
class RunHooks:
    knowledge: KnowledgePlan | None = None
    token_limit: int | None = None
    audit_fields: Callable[[ToolAuditView], AuditFields | None] | None = None
    middlewares: tuple[MiddlewareBase, ...] = ()
    after_saved: Callable[[str], Awaitable[None]] | None = None
    after_result: Callable[[RunResult], Awaitable[None]] | None = None


@dataclass(frozen=True)
class ContextPolicy[C: BaseModel]:
    """Raise PermissionError to deny access. Other authorization failures return 503."""

    schema: type[C]
    authorize: Callable[[Request, C | None], Awaitable[Recheck | None]]

    @staticmethod
    def dump(context: C) -> dict:
        return context.model_dump(mode="json", by_alias=False, round_trip=True, warnings="error")

    def restore(self, saved: dict) -> C:
        restored = self.schema.model_validate_json(json.dumps(saved, allow_nan=False), by_name=True, by_alias=False)
        if canonical_json(self.dump(restored)) != canonical_json(saved):
            raise ValueError("Stored reference changed during validation")
        return restored

    def snapshot(self, context: C) -> dict:
        saved = self.dump(context)
        if not isinstance(saved, dict) or self.restore(saved) != context:
            raise ValueError("Business reference cannot round-trip")
        return saved


@dataclass(frozen=True)
class BusinessApp[C]:
    agent: AgentData
    _: KW_ONLY
    branding: Branding
    prompts: BusinessPrompts | None = None
    local_tools: tuple[Callable, ...] = ()
    agent_cls: type[Agent] = Agent
    context: ContextPolicy[C] | None = None
    bind: Callable[[Run[C]], RunHooks] | None = None
    router: APIRouter | None = None
    database: BusinessSchema | None = None
    generation_defaults: dict[str, object] = field(default_factory=dict)
    generation_extensions: dict[str, object] = field(default_factory=dict)
    output_types: tuple[OutputType, ...] = ()
    tool_results: Mapping[ToolKey, ToolResultRule] = field(default_factory=dict)
    tool_adapters: tuple[ToolAdapterSet, ...] = ()
    confirmation_signer: ConfirmationSigner | None = field(default=None, repr=False)
    require_confirmation: tuple[RequireConfirmation, ...] = ()
    access: AccessPolicy | None = None
    local_tool_versions: Mapping[Callable, str] = field(default_factory=dict)
    mcp_result_meta_aliases: Mapping[tuple[str, str], str] = field(default_factory=dict)
    memory: Callable[[Owner], MiddlewareBase] | None = None
    knowledge: KnowledgePlan | None = None
    # Resolve to a trusted entry that independently authenticates and authorizes the viewer.
    open_original: Callable[[Login, KnowledgeSource], Awaitable[str | None]] | None = None

    def __post_init__(self):
        if self.confirmation_signer is not None:
            sign = getattr(self.confirmation_signer, "sign", None)
            if not iscoroutinefunction(sign):
                raise ValueError("confirmation_signer.sign must be async")
            _check_callback(sign, 1, "confirmation_signer.sign")
        if not isinstance(self.mcp_result_meta_aliases, Mapping):
            raise ValueError("mcp_result_meta_aliases must be a mapping")
        aliases = dict(self.mcp_result_meta_aliases)
        for key, alias in aliases.items():
            if (not isinstance(key, tuple) or len(key) != 2
                    or not all(type(part) is str and part.strip() for part in key)
                    or type(alias) is not str or not alias.strip() or not alias.isprintable()):
                raise ValueError("Invalid mcp_result_meta_aliases declaration")
        object.__setattr__(self, "mcp_result_meta_aliases", MappingProxyType(aliases))
        if not isinstance(self.local_tool_versions, Mapping):
            raise ValueError("local_tool_versions must be a mapping")
        versions = dict(self.local_tool_versions)
        for fn, version in versions.items():
            registered = any(fn is tool for tool in self.local_tools)
            if (not callable(fn) or not (registered or isinstance(getattr(fn, "__direct_tool__", None), DirectTool))
                    or type(version) is not str or not version.strip() or not version.isprintable() or len(version) > 255):
                raise ValueError("Invalid local_tool_versions declaration")
        object.__setattr__(self, "local_tool_versions", MappingProxyType(versions))
