"""Bind tool result declarations to approved targets and project both outputs."""
from __future__ import annotations

import asyncio
import json
import math
from collections.abc import AsyncGenerator, Generator, Mapping
from contextlib import AsyncExitStack, aclosing, asynccontextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field, replace
from inspect import isawaitable, isfunction
from types import MappingProxyType
from typing import Any, Awaitable, Callable
from uuid import uuid4

from agentscope.exception import DeveloperOrientedException
from agentscope.message import AssistantMsg, TextBlock, ToolResultState
from agentscope.tool import FunctionTool, ToolChunk

from ..extensions import DirectCallError, SkillScripts, ToolResultRule, validate_result_rule
from ..integrations import integration_call_context
from ..runtime.errors import AuditUnavailable, OperationNotExecuted
from ..tools.audit import publish_summary
from .skills.package import valid_segment
from .operations import controlled_function, dispatch_result
from .tool_access import (
    bind_arguments, check_result, finish_error, function_identity, handle_integration_error,
    lightweight_http_guard, tool_budget_context, write_dispatch_guard,
)

TRUNCATED_NOTICE = "\n\n[结果已截断，内容不完整。]"
TOO_LARGE_NOTICE = "工具结果过大，无法完整提供。"
CONVERSION_FAILED_NOTICE = "工具结果转换失败，无法提供。"
UNAVAILABLE_NOTICE = "工具调用失败。"
DEFAULT_SCRIPT_RULE = ToolResultRule(model=lambda run, raw: raw["model"])

current_invocation: ContextVar[object | None] = ContextVar("tool_result_invocation", default=None)
_local_streams = ContextVar("local_streams")


@asynccontextmanager
async def local_scope(invocation):
    # AgentScope wraps generators without propagating aclose to the wrapped stream.
    async with AsyncExitStack() as stack:
        stack.callback(current_invocation.reset, current_invocation.set(invocation))
        stack.callback(_local_streams.reset, _local_streams.set(stack))
        yield


class ToolResultUnavailable(DeveloperOrientedException):
    """No safe model-side feedback fits the configured context budget."""

    def __init__(self):
        super().__init__("Tool result could not be provided safely")


class OutputStatus:
    """Public display states recorded alongside an invocation's execution status."""

    AVAILABLE = "available"
    HIDDEN = "hidden"
    TRUNCATED = "truncated"
    TOO_LARGE = "too_large"
    CONVERSION_FAILED = "conversion_failed"


@dataclass(frozen=True)
class PublicResult:
    output_status: str
    output: Any = None


@dataclass(frozen=True)
class Projection:
    text: str
    ok: bool
    public: PublicResult
    _complete_kind: str | None = None

    @property
    def model_complete(self) -> bool:
        return self._complete_kind is not None

    @property
    def model_value(self):
        # Materialize from the already frozen text, independent of mutable public output.
        if not self.model_complete:
            return None
        return self.text if self._complete_kind == "text" else json.loads(self.text)


@dataclass(frozen=True)
class ToolOutcome:
    status: str
    output_status: str | None = None
    output: Any = None


@dataclass(frozen=True)
class ToolResultIndex:
    """Rules bound to declared tools, or to the approved tools of one run snapshot."""

    local: Mapping[int, ToolResultRule]
    remote: Mapping[tuple[str, str], ToolResultRule]
    scripts: Mapping[str, ToolResultRule] = field(default_factory=dict)

    def __post_init__(self):
        for key in ("local", "remote", "scripts"):
            object.__setattr__(self, key, MappingProxyType(dict(getattr(self, key))))

    def has_local(self, function) -> bool:
        return id(function) in self.local

    def for_local(self, function) -> ToolResultRule | None:
        return self.local.get(id(function)) if function is not None else None

    def for_target(self, target) -> ToolResultRule | None:
        if target is None:
            return None
        return self.remote.get((target.binding.name, target.definition.name))

    def for_invocation(self, tools, invocation) -> ToolResultRule | None:
        if invocation is None or invocation.initiator != "model":
            return None
        if invocation.source == "local":
            if invocation.name == getattr(tools, "script_name", None):
                # Filter from the first event, before the package can be verified.
                return DEFAULT_SCRIPT_RULE
            return self.for_local(tools.local_tools.get(invocation.name))
        if invocation.source == "mcp":
            return self.for_target(tools.model_targets.get(invocation.name))
        return None


def _key_label(key) -> str:
    if isfunction(key):
        return getattr(key, "__name__", "-")
    if isinstance(key, tuple):
        return "/".join(str(part) for part in key)
    return repr(key)[:60]


def compile_tool_results(business) -> ToolResultIndex:
    """Validate declarations without calling tools or selectors."""
    table = business.tool_results
    if not isinstance(table, Mapping):
        raise ValueError("app.business.application.tool_results must be a mapping")
    local_ids = {id(function) for function in business.local_tools}
    local: dict[int, ToolResultRule] = {}
    remote: dict[tuple[str, str], ToolResultRule] = {}
    scripts = {}
    defaults = {}
    for index, function in enumerate(business.local_tools):
        declaration = getattr(function, "__tool_policy__", None)
        if declaration and declaration.function is function and declaration.result is not None:
            validate_result_rule(declaration.result, f"local_tools[{index}].result")
            defaults[id(function)] = declaration.result
    for position, (key, rule) in enumerate(table.items()):
        where = f"app.business.application.tool_results[{position}] ({_key_label(key)})"
        if isinstance(key, tuple):
            if (len(key) != 2 or not all(isinstance(part, str) and part.strip() for part in key)):
                raise ValueError(f"{where}: tool key must be a (service, tool) pair of non-empty strings")
            slot, lookup = remote, key
        elif isinstance(key, SkillScripts):
            if not valid_segment(key.name) or key.script is not None:
                raise ValueError(f"{where}: invalid Skill name")
            slot, lookup = scripts, key.name
        elif isfunction(key) and id(key) in local_ids:
            slot, lookup = local, id(key)
        else:
            raise ValueError(f"{where}: tool key must be a function from local_tools, a (service, tool) pair or SkillScripts")
        validate_result_rule(rule, where)
        if lookup in slot:
            raise ValueError(f"{where}: duplicate tool result rule")
        slot[lookup] = rule
    return ToolResultIndex(defaults | local, remote, scripts)


def bind_tool_results(compiled: ToolResultIndex | None, tools, policies=None) -> ToolResultIndex:
    """Keep only rules for the local functions and approved targets of this run."""
    if compiled is None:
        return ToolResultIndex({}, {})
    local = {}
    for function in tools.local_tools.values():
        rule = compiled.for_local(function)
        if rule is not None:
            local[id(function)] = rule
    remote = {}
    for target in tools.model_targets.values():
        rule = compiled.for_target(target)
        if rule is None and policies is not None:
            rule = policies.result_for_target(target)
        if rule is not None:
            remote[(target.binding.name, target.definition.name)] = rule
    return ToolResultIndex(local, remote, compiled.scripts)


def direct_status(kind: str | None) -> str:
    if kind in ("denied", "invalid_arguments", "timeout", "interrupted"):
        return kind
    return "error"


def record_outcome(attempt, invocation, status: str, output_status: str | None = None, output: Any = None) -> None:
    attempt.tool_outcomes[invocation.invocation_id] = ToolOutcome(status, output_status, output)


def operation_feedback(attempt, invocation, error: OperationNotExecuted) -> ToolChunk:
    """Return the reason to the model without publishing it as a tool result."""
    if attempt is not None and invocation is not None:
        attempt.filtered_invocations.add(invocation.invocation_id)
        record_outcome(attempt, invocation, "error")
    return ToolChunk(content=[TextBlock(text=str(error))], state=ToolResultState.ERROR)


@dataclass(frozen=True)
class ResultBudget:
    """Token budget for the final model-side text of one tool result."""

    name: str
    limit: int
    count_tokens: Callable[[list, None], Awaitable[int]]

    async def count(self, text: str) -> int:
        message = AssistantMsg(self.name, content=[TextBlock(text=text)])
        value = await self.count_tokens([message], None)
        if type(value) is not int:
            raise ValueError("Invalid token count")
        return value


def budget_for(attempt) -> ResultBudget:
    if (attempt is None or attempt.count_tokens is None or attempt.tool_result_limit is None
            or attempt.agent_name is None):
        raise ToolResultUnavailable()
    return ResultBudget(attempt.agent_name, attempt.tool_result_limit, attempt.count_tokens)


@dataclass(frozen=True)
class _FrozenValue:
    kind: str
    text: str
    value: Any


def _valid_text(value: str) -> bool:
    return bool(value.strip()) and "\x00" not in value and all(not 0xD800 <= ord(ch) <= 0xDFFF for ch in value)


def _validate_json_value(value) -> None:
    if value is None or isinstance(value, bool):
        return
    if isinstance(value, str):
        if "\x00" in value or any(0xD800 <= ord(ch) <= 0xDFFF for ch in value):
            raise ValueError("Invalid JSON text")
        return
    if isinstance(value, int):
        return
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError("Invalid JSON number")
        return
    if isinstance(value, dict):
        for key, item in value.items():
            if type(key) is not str or "\x00" in key or any(0xD800 <= ord(ch) <= 0xDFFF for ch in key):
                raise ValueError("Invalid JSON object key")
            _validate_json_value(item)
        return
    if isinstance(value, list):
        for item in value:
            _validate_json_value(item)
        return
    raise ValueError("Unsupported JSON value")


def _freeze_value(value) -> _FrozenValue:
    if isinstance(value, str):
        if not _valid_text(value):
            raise ValueError("Invalid text result")
        return _FrozenValue("text", value, value)
    if isinstance(value, (dict, list)):
        _validate_json_value(value)
        try:
            text = json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
            text.encode("utf-8")
            copied = json.loads(text)
        except (TypeError, ValueError, UnicodeError, RecursionError):
            raise ValueError("Invalid JSON result") from None
        return _FrozenValue("json", text, copied)
    raise ValueError("Unsupported tool result type")


def _public_result(value: _FrozenValue, max_chars: int | None) -> PublicResult:
    if max_chars is not None and len(value.text) > max_chars:
        if value.kind == "text":
            return PublicResult(OutputStatus.TRUNCATED, value.text[:max_chars])
        return PublicResult(OutputStatus.TOO_LARGE, None)
    return PublicResult(OutputStatus.AVAILABLE, value.value)


async def _count_checked(budget: ResultBudget, text: str) -> int:
    try:
        return await budget.count(text)
    except Exception:
        raise ToolResultUnavailable() from None


async def _checked_notice(budget: ResultBudget, text: str) -> str:
    if await _count_checked(budget, text) > budget.limit:
        raise ToolResultUnavailable()
    return text


async def _fit_model_text(text: str, max_chars: int | None, budget: ResultBudget) -> tuple[str, bool]:
    truncated = max_chars is not None and len(text) > max_chars
    prefix = text[:max_chars] if truncated else text
    candidate = prefix + TRUNCATED_NOTICE if truncated else prefix
    if await _count_checked(budget, candidate) <= budget.limit:
        return candidate, not truncated
    if await _count_checked(budget, TRUNCATED_NOTICE) > budget.limit:
        raise ToolResultUnavailable()
    low, high = 0, len(prefix)
    while low < high:
        middle = (low + high + 1) // 2
        if await _count_checked(budget, prefix[:middle] + TRUNCATED_NOTICE) <= budget.limit:
            low = middle
        else:
            high = middle - 1
    return prefix[:low] + TRUNCATED_NOTICE, False


async def _model_json(compact: str, max_chars: int | None, budget: ResultBudget):
    if max_chars is not None and len(compact) > max_chars:
        return await _checked_notice(budget, TOO_LARGE_NOTICE), False
    if await _count_checked(budget, compact) <= budget.limit:
        return compact, True
    return await _checked_notice(budget, TOO_LARGE_NOTICE), False


async def project(rule: ToolResultRule, run, raw, budget: ResultBudget) -> Projection:
    """Turn one raw tool result into a model value and a public value."""
    model_failed = False
    model_value = None
    try:
        model_value = _freeze_value(rule.model(run, raw))
    except Exception:
        model_failed = True

    if rule.public is None:
        public = PublicResult(OutputStatus.HIDDEN, None)
    elif rule.public == "same":
        public = (PublicResult(OutputStatus.CONVERSION_FAILED, None) if model_failed
                  else _public_result(model_value, rule.public_max_chars))
    else:
        try:
            public = _public_result(_freeze_value(rule.public(run, raw)), rule.public_max_chars)
        except Exception:
            public = PublicResult(OutputStatus.CONVERSION_FAILED, None)

    if model_failed:
        return Projection(await _checked_notice(budget, CONVERSION_FAILED_NOTICE), False, public)
    if model_value.kind == "text":
        text, complete = await _fit_model_text(model_value.text, rule.model_max_chars, budget)
        return Projection(text, True, public, model_value.kind if complete else None)
    text, complete = await _model_json(model_value.text, rule.model_max_chars, budget)
    return Projection(text, complete, public, model_value.kind if complete else None)


def _terminal_state(value):
    if isinstance(value, ToolChunk) and value.state in (
            ToolResultState.ERROR, ToolResultState.INTERRUPTED, ToolResultState.DENIED):
        return value.state
    return None


class _TerminalChunk(Exception):
    def __init__(self, state):
        self.state = state
        super().__init__(state)


async def _collect_async(stream):
    parts = []
    try:
        async for item in stream:
            state = _terminal_state(item)
            if state is not None:
                raise _TerminalChunk(state)
            parts.append(item)
    finally:
        await stream.aclose()
    return tuple(parts)


def _collect_sync(stream):
    parts = []
    try:
        for item in stream:
            state = _terminal_state(item)
            if state is not None:
                raise _TerminalChunk(state)
            parts.append(item)
    finally:
        stream.close()
    return tuple(parts)


async def _sdk_value(value):
    """Let FunctionTool normalize an already executed call, including streamed values."""
    return value


_SDK_RESULT = FunctionTool(_sdk_value)


async def _local_raw(result):
    if isinstance(result, AsyncGenerator):
        return await _collect_async(result)
    if isinstance(result, Generator):
        return _collect_sync(result)
    state = _terminal_state(result)
    if state is not None:
        raise _TerminalChunk(state)
    return result


def _state_status(state) -> str:
    return {ToolResultState.ERROR: "error", ToolResultState.DENIED: "denied",
            ToolResultState.INTERRUPTED: "interrupted"}.get(state, "error")


def _state_message(state) -> str:
    if state == ToolResultState.DENIED:
        return "工具不可用。"
    if state == ToolResultState.INTERRUPTED:
        return "工具调用已中断。"
    return UNAVAILABLE_NOTICE


async def call_local(attempt, function, arguments, summarize):
    invocation = attempt.tools.business_invocation(function)
    if invocation.source == "unknown":
        await invocation.finish("denied")
        raise DirectCallError("denied")
    try:
        raw = await execute_local(attempt, function, invocation, arguments, FunctionTool(function))
    except (DirectCallError, AuditUnavailable, OperationNotExecuted):
        raise
    except Exception:
        await invocation.finish("failed")
        attempt.check_active()
        raise DirectCallError("failed") from None
    await publish_summary(invocation, raw, summarize, attempt.sink)
    return raw


async def execute_local(attempt, function, invocation, arguments, definition, *, raw=True):
    try:
        values = bind_arguments(function, definition.input_schema, arguments)
        async with AsyncExitStack() as stack:
            permit = await stack.enter_async_context(controlled_function(attempt, invocation, function, values))

            async def dispatch():
                access = await permit.arm()
                request_id = uuid4().hex
                invocation.request_id = request_id
                guard = lightweight_http_guard(attempt, invocation, permit)
                write_guard = write_dispatch_guard(attempt, permit)
                with (
                    function_identity(attempt, invocation, access),
                    integration_call_context(
                        run_id=attempt.run_id,
                        invocation_id=invocation.invocation_id,
                        request_id=request_id,
                        operation_id=invocation.operation_id,
                        before_http=guard,
                        on_write_dispatch=write_guard,
                    ),
                    tool_budget_context(attempt),
                ):
                    permit.claim(invocation.dispatch)
                    try:
                        result = function(**values)
                        if isawaitable(result):
                            result = await result
                        if raw:
                            result = await _local_raw(result)
                        elif isinstance(result, (Generator, AsyncGenerator)):
                            owner = _local_streams.get()
                            owner.push_async_exit(stack.pop_all())
                            owner.push_async_callback(invocation.finish, reason="cancelled")
                            stream = checked_stream(attempt, result, access, invocation, permit)
                            return await owner.enter_async_context(aclosing(stream))
                    except Exception as exc:
                        if attempt.stopping:
                            raise asyncio.CancelledError from None
                        attempt.access.check_active()
                        handled = handle_integration_error(invocation, permit, exc, request_id=request_id)
                        if handled is not None:
                            raise handled from None
                        raise
                    if permit.write and not _terminal_state(result):
                        invocation.upstream_state = permit.classify(result)
                    invocation.record("failed" if _terminal_state(result) else "success")
                    return result

            result = await dispatch_result(attempt, invocation, permit, dispatch, audit_receipt=raw, streaming=not raw)
            if permit.restored and isinstance(result, (Generator, AsyncGenerator)):
                result = await _local_raw(result)
                await check_result(attempt)
            elif permit.restored and raw:
                result = await _local_raw(result)
            if raw or isinstance(result, AsyncGenerator):
                return result
            return await _SDK_RESULT.call(value=result)
    except BaseException as exc:
        await finish_error(invocation, exc)
        raise


async def checked_stream(attempt, stream, access, invocation, permit):
    evidence = [] if permit.write and permit.call.policy.receipt is not None else None
    done = object()
    failure = None
    request_id = invocation.request_id or uuid4().hex
    invocation.request_id = request_id
    guard = lightweight_http_guard(attempt, invocation, permit)
    write_guard = write_dispatch_guard(attempt, permit)
    try:
        while True:
            attempt.check_active()
            try:
                with (
                    function_identity(attempt, invocation, access),
                    integration_call_context(
                        run_id=attempt.run_id,
                        invocation_id=invocation.invocation_id,
                        request_id=request_id,
                        operation_id=invocation.operation_id,
                        before_http=guard,
                        on_write_dispatch=write_guard,
                    ),
                    tool_budget_context(attempt),
                ):
                    item = await anext(stream, done) if isinstance(stream, AsyncGenerator) else next(stream, done)
                if item is not done:
                    chunk = await _SDK_RESULT.call(value=item)
            except Exception as exc:
                handled = handle_integration_error(invocation, permit, exc, request_id=request_id)
                await finish_error(invocation, handled if handled is not None else exc)
                attempt.check_active()
                if handled is not None:
                    denied = handled.kind == "denied"
                    failure = ToolChunk(
                        content=[TextBlock(text=str(handled))],
                        state=ToolResultState.DENIED if denied else ToolResultState.ERROR,
                    )
                else:
                    failure = ToolChunk(content=[TextBlock(text=UNAVAILABLE_NOTICE)], state=ToolResultState.ERROR)
                break
            if item is done:
                if permit.write and invocation.status is None:
                    invocation.upstream_state = permit.classify(tuple(evidence or ()))
                await invocation.finish("success")
                break
            if evidence is not None:
                evidence.append(item)
            if _terminal_state(chunk):
                invocation.record("failed")
                if permit.write:
                    await invocation.finish()
                    failure = chunk
                    break
            await check_result(attempt)
            yield chunk
    finally:
        with function_identity(attempt, invocation, access):
            if isinstance(stream, AsyncGenerator):
                await stream.aclose()
            else:
                stream.close()
    try:
        await permit.reconcile()
    except OperationNotExecuted as error:
        yield operation_feedback(attempt, invocation, error)
    else:
        if permit.restored:
            value = await _local_raw(permit.result)
            await check_result(attempt)
            yield await _SDK_RESULT.call(value=value)
        elif failure is not None:
            yield failure


def authorized_local_tool(function, attempt, permission):
    """Wrap a declared local function without changing its public definition."""
    definition = FunctionTool(function)

    async def wrapped(**kwargs):
        invocation = current_invocation.get()
        return await run_local(attempt, function, invocation, kwargs, definition)

    return FunctionTool(wrapped, name=definition.name, description=definition.description,
                        input_schema=definition.input_schema, permission=permission)


async def run_local(attempt, function, invocation, arguments, definition):
    if invocation is None:
        return ToolChunk(content=[TextBlock(text=UNAVAILABLE_NOTICE)], state=ToolResultState.ERROR)
    rule = attempt.tool_rules.for_local(function) if attempt.tool_rules is not None else None
    try:
        attempt.check_active()
        raw = await execute_local(attempt, function, invocation, arguments, definition, raw=rule is not None)
    except DirectCallError as exc:
        record_outcome(attempt, invocation, direct_status(exc.kind))
        denied = exc.kind == "denied"
        text = "无权调用该工具。" if (denied and exc.code is None) else str(exc)
        return ToolChunk(content=[TextBlock(text=text)],
                         state=ToolResultState.DENIED if denied else ToolResultState.ERROR)
    except OperationNotExecuted as exc:
        return operation_feedback(attempt, invocation, exc)
    except _TerminalChunk as exc:
        status = _state_status(exc.state)
        record_outcome(attempt, invocation, status)
        return ToolChunk(content=[TextBlock(text=_state_message(exc.state))], state=exc.state)
    except asyncio.CancelledError:
        record_outcome(attempt, invocation, "interrupted")
        raise
    except Exception:
        if attempt.stopping:
            raise asyncio.CancelledError from None
        attempt.check_active()
        record_outcome(attempt, invocation, "error")
        return ToolChunk(content=[TextBlock(text=UNAVAILABLE_NOTICE)], state=ToolResultState.ERROR)
    if rule is None:
        return raw
    return await filtered_chunk(rule, attempt, raw, invocation)


async def filtered_chunk(rule, attempt, raw, invocation, *, receipt=None):
    """Project a successful result and record its public outcome for this invocation."""
    projection = await project(rule, attempt.run, raw, budget_for(attempt))
    record_outcome(attempt, invocation, "success", projection.public.output_status, projection.public.output)
    if receipt is not None:
        attempt.script_receipts[invocation.invocation_id] = replace(
            receipt, model_complete=projection.model_complete, output_status=projection.public.output_status)
    if hasattr(attempt, "retention"):
        attempt.retention.record_tool(rule, invocation, projection)
    return ToolChunk(content=[TextBlock(text=projection.text)],
                     state=ToolResultState.SUCCESS if projection.ok else ToolResultState.ERROR)
