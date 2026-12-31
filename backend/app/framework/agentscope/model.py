import asyncio
import json
import os
from contextlib import asynccontextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from hashlib import sha256
from time import monotonic_ns
from typing import Literal

import httpx2
from agentscope.credential import CredentialBase, OpenAICredential
from agentscope.model import OpenAIChatModel
from openai import (
    APITimeoutError, AuthenticationError, BadRequestError, DefaultAsyncHttpxClient,
    PermissionDeniedError, UnprocessableEntityError,
)

from ..runtime.errors import (
    BudgetExceeded, ContextCapacityExceeded, IncompleteModelReply, ModelAccessDenied, ModelRequestRejected,
    ThinkingPolicyError,
)
from .context.prompt import (
    assemble_system_message,
    prompt_segment_details,
    prompt_source_versions,
    with_business_data,
)
from .discovery import DiscoverCapabilities
from .events import active_attempt
from .generation import RESERVED, official_endpoint
from .outline import public_messages, verified_request
from .reasoning import protocol_messages

active_request = ContextVar("model_request")
summary_calls = ContextVar("summary_calls", default=None)
REQUEST_REJECTION_ERRORS = (BadRequestError, UnprocessableEntityError)


@dataclass
class SummaryBatch:
    parent_step_id: str | None
    custom_prompt: bool
    call_ids: set[str] = field(default_factory=set)


class RequestSize(Exception):
    """Return the input size from the SDK's structured-output builder before transport."""


def show_request(request, attempt):
    # Even an apparently ordinary message may contain injected business data.
    body = json.loads(request.content)
    attempt.request_sequence += 1
    print(json.dumps(dict(run_id=attempt.run_id, sequence=attempt.request_sequence,
                          phase="compression" if summary_calls.get() else "business",
                          message_count=len(body.get("messages") or ()),
                          tool_count=len(body.get("tools") or ()))), flush=True)


async def start_request(request):
    attempt = active_attempt.get()
    budget = active_request.get()
    attempt.check_active()
    if budget.call is not None:
        try:
            budget.call.check_budget()
        except BudgetExceeded as exc:
            # OpenAI wraps request hook exceptions as a connection error.
            attempt.failure = exc
            raise
    body = json.loads(request.content)
    if budget.batch is None and attempt.policy_fields is not None and (
            {k: body[k] for k in RESERVED if k in body} != attempt.policy_fields):
        attempt.failure = ThinkingPolicyError()
        raise attempt.failure
    if budget.protocol_wire is not None and (
            not attempt.protocol.valid(budget.protocol_keys)
            or not official_endpoint(str(request.url).removesuffix("/chat/completions"))
            or body.get("messages") != budget.protocol_wire
            or body.get("model") != attempt.protocol.model
            or not body.get("tools")):
        attempt.failure = IncompleteModelReply("Unmatched tool history")
        raise attempt.failure
    budget.visible = budget.expected is not None and verified_request(body, budget.expected)
    if attempt.publish_thinking and attempt.access is not None:
        budget.proof = attempt.access.begin_thinking(
            attempt.reply_ids[-1] if attempt.reply_ids else "", request.content if budget.visible else None)
    if budget.batch is None and not budget.visible:
        # History can be reused after a deployment turns thinking back on.
        attempt.private_reply = True
    if attempt.debug_requests:
        show_request(request, attempt)
    request.extensions["trace"] = budget.trace
    budget.start("model_connect", budget.timeouts.connect)
    if budget.call is not None:
        budget.call.sent()
        if attempt.knowledge and budget.batch is None:
            attempt.knowledge.delivered(budget.call.model_call_id, budget.knowledge_numbers)


def model_call(attempt, model_name, messages, tools):
    obs = attempt.observation
    if obs is None:
        return None
    # Neither a model alias nor an OpenAI backend fingerprint verifies a deployed version.
    meta = dict(model=model_name, model_version=None, model_source="environment_openai")
    batch = summary_calls.get()
    if batch is not None:
        sources = {"compression": obs.template_version}
        if batch.custom_prompt:
            sources["business_compression"] = obs.app_version
        meta.update(purpose="summary", prompt_sources=sources, prompt_revision=0)
        return obs.model(meta, parent_step_id=batch.parent_step_id)
    prompt = attempt.prompt_versions.get(messages[0].id)
    if prompt is not None:
        if prompt.skill_candidates:
            meta["skill_candidates"] = list(prompt.skill_candidates)
        sources: dict[str, str] = {}
        if prompt.snapshot is not None and prompt.base is not None:
            sources.update(prompt_source_versions(prompt.snapshot, prompt.base))
        sources.update(environment=obs.template_version, capabilities=obs.template_version)
        if prompt.has_requirements:
            sources["requirements"] = obs.app_version
        if prompt.has_knowledge:
            sources["knowledge"] = obs.template_version
        meta.update(prompt_sources=sources, prompt_revision=prompt.revision)
        if prompt.snapshot is not None and prompt.base is not None:
            snapshot = prompt.snapshot
            meta["prompt_bundle"] = {
                "key": snapshot.bundle_key,
                "version": snapshot.bundle_version,
                "app_id": snapshot.app_id,
                "environment": snapshot.environment,
                "release_seq": snapshot.release_seq,
            }
            meta["prompt_segments"] = prompt_segment_details(snapshot, prompt.base)
            meta["prompt_tokens"] = prompt.base.token_count
            meta["prompt_budget"] = {
                "warn_tokens": snapshot.budget_warn_tokens,
                "limit_tokens": snapshot.budget_limit_tokens,
                "warn_exceeded": prompt.base.warn_exceeded,
            }
    supplied = [tool["function"]["name"] for tool in tools or ()
                if tool["function"]["name"] in (attempt.sent_tools or ())]
    purpose = "inference"
    if attempt.structured is not None:
        correcting = any(reply == attempt.reply_ids[-1] for reply, _ in attempt.structured.calls)
        purpose = "structured_correction" if correcting else "structured"
    meta.update(purpose=purpose, tools=supplied)
    # A page may be retained, trimmed or replaced by size feedback on this request.
    pages = attempt.skills.sent_pages
    if pages:
        meta["skill_pages"] = [pages[msg.id, block.id] for msg in messages for block in msg.content
                               if block.type == "tool_result" and (msg.id, block.id) in pages]
    return obs.model(meta)


class ModelBudget:
    def __init__(self, attempt, call):
        self.observation = attempt.observation
        self.call = call
        self.visible = False
        self.access = attempt.access
        self.proof = None
        self.expected = None
        self.protocol_wire = None
        self.protocol_keys = set()
        self.batch = summary_calls.get()
        self.timeouts = attempt.timeouts
        self.run_expires = attempt.expires_at
        self.stage = None
        self.clock = asyncio.get_running_loop().time
        self.deadline = asyncio.timeout(None)

    async def settle(self, status):
        if self.proof:
            self.access.end_thinking(self.proof)
        if self.call is not None:
            await self.call.close(status, reason=None if status == "success" else self.stage)

    def start(self, stage, seconds):
        now = self.clock()
        # A buffered transport may not yield to the timeout callback before
        # switching stages. Never reschedule an already exhausted deadline.
        expires = self.deadline.when()
        if self.run_overdue(now) or (expires is not None and now >= expires):
            raise TimeoutError
        self.stage = stage
        self.limit = seconds
        self.deadline.reschedule(now + seconds)

    def run_overdue(self, now):
        return self.run_expires is not None and now >= self.run_expires

    @asynccontextmanager
    async def wait_for_model(self, deadline):
        # Check both successful reads and errors before handing control back
        # to the SDK. Let external cancellation (stop/shutdown) pass through.
        try:
            async with deadline:
                yield
        except Exception as exc:
            self.check_result(deadline, exc)
            raise
        self.check_result(deadline)

    def check_result(self, deadline, error=None):
        now = self.clock()
        expires = deadline.when()
        if self.run_overdue(now) and (expires is None or self.run_expires <= expires):
            raise TimeoutError from error  # The run owner logs the overall timeout.
        if expires is None:
            return  # Failed before the request hook started the connection timer.
        self.remaining = expires - now
        upstream_timeout = isinstance(error, (TimeoutError, APITimeoutError))
        if deadline.expired() or self.remaining <= 0 or upstream_timeout:
            self.log_timeout(self.limit - self.remaining)
            # Preserve SDK timeouts for raise_model_error. The OpenAI client
            # may also wrap a late transport trace as a connection failure.
            if not upstream_timeout:
                raise TimeoutError from error

    async def trace(self, event, info):
        # httpcore2 signals both fresh and pooled connections here. A proxy
        # CONNECT is still part of opening the connection to the actual model.
        if event in ("http11.send_request_headers.started", "http2.send_request_headers.started"):
            if info["request"].method != b"CONNECT":
                self.start("model_first_response", self.timeouts.first_response)

    def progress(self):
        if self.call is not None:
            self.call.progress()
        self.stage = "model_stream_idle"
        self.limit = self.remaining = self.timeouts.stream_idle

    def log_timeout(self, elapsed):
        if self.observation is not None:
            self.observation.timeout(self.stage, round(elapsed * 1000))

    async def chunks(self, stream):
        iterator = aiter(stream)
        while True:
            # SDK handling, persistence and tools do not consume model time.
            if self.run_overdue(self.clock()):
                raise TimeoutError
            async with self.wait_for_model(asyncio.timeout(self.remaining)):
                chunk = await anext(iterator, None)
            if chunk is None:
                return
            yield chunk


def raise_model_error(error):
    if isinstance(error, APITimeoutError):
        raise TimeoutError() from error
    if isinstance(error, (AuthenticationError, PermissionDeniedError)):
        raise ModelAccessDenied() from error
    if isinstance(error, REQUEST_REJECTION_ERRORS):
        raise ModelRequestRejected() from None
    raise error


def has_text_delta(delta):
    # Match OpenAIChatModel's fallback between the two thinking fields.
    reasoning = getattr(delta, "reasoning_content", None)
    if not isinstance(reasoning, str):
        reasoning = getattr(delta, "reasoning", None)
    return any(isinstance(value, str) and value for value in (
        getattr(delta, "content", None), getattr(delta, "refusal", None), reasoning,
    ))


class NativeSegment:
    """One upstream call. Never derive text or identity from merged SDK blocks."""

    def __init__(self, attempt, budget):
        self.attempt = attempt
        self.budget = budget
        self.key = None

    async def push(self, text):
        attempt = self.attempt
        if self.key is None:
            reply = attempt.reply_ids[-1]
            indices = attempt.thinking_indices[reply]
            self.key = reply, len(indices)
            indices[object()] = self.key[1]
            self.started = monotonic_ns()
            self.authorized = self.budget.visible and attempt.access.allows_thinking(reply, self.budget.proof)
            if not self.authorized:
                await attempt.sink("thinking.started", dict(reply_id=reply, block_index=self.key[1]))
        if self.authorized:
            await attempt.access.recheck()
            attempt.check_active()
            if not attempt.access.allows_thinking(self.key[0], self.budget.proof):
                raise IncompleteModelReply("Thinking authorization changed")
            await attempt.publish_thinking(*self.key, text, self.budget.proof)

    async def finish(self):
        if self.key is None:
            return
        reply, index = self.key
        duration = (monotonic_ns() - self.started) // 1_000_000
        data = dict(reply_id=reply, block_index=index)
        if duration > 0:
            data["duration_ms"] = duration
        await self.attempt.sink("thinking.finished", data)
        self.key = None


async def completed_chunks(stream, attempt, budget):
    segment = NativeSegment(attempt, budget)
    content_tail = ""
    has_content = False
    finish_reason = None
    calls = {}
    arguments = {}
    protocol = attempt.protocol if budget.batch is None else None
    reasoning, content = [], []
    async for chunk in budget.chunks(stream):
        if chunk.usage is not None:
            counts = (getattr(chunk.usage, "prompt_tokens", None), getattr(chunk.usage, "completion_tokens", None))
            if budget.call is not None:
                budget.call.usage(*counts)
            # AgentScope requires both counts for its aggregate. Keep partial evidence
            # in the observation without letting the SDK coerce an invalid count to zero.
            if any(type(value) is not int or value < 0 for value in counts if value is not None):
                chunk.usage = None
        attempt.check_active()
        if chunk.choices:
            choice = chunk.choices[0]
            delta = choice.delta
            main = getattr(delta, "reasoning_content", None)
            other = getattr(delta, "reasoning", None)
            if (any(v is not None and not isinstance(v, str) for v in (main, other))
                    or (main and other and main != other)):
                raise IncompleteModelReply("Invalid or conflicting reasoning fields")
            if protocol:
                if main is not None:
                    reasoning.append(main)
                if delta.content:
                    content.append(delta.content)
            if delta.content:
                has_content = True
                if attempt.publish_thinking:
                    probe = content_tail + delta.content.lower()
                    if "<think>" in probe or "</think>" in probe:
                        raise IncompleteModelReply("Route mixed reasoning into content")
                    content_tail = probe[-7:]
            if main or other or has_text_delta(delta):
                budget.progress()
            # Strip before the SDK parser, message bus, persistence and summaries.
            for name in ("reasoning_content", "reasoning"):
                if hasattr(delta, name):
                    setattr(delta, name, None)
            if budget.batch is None:
                if main or other:
                    await segment.push(main or other)
                if delta.content or delta.tool_calls or delta.refusal:
                    await segment.finish()
            if choice.finish_reason is not None:
                finish_reason = choice.finish_reason
            # AgentScope merges deltas by ID even within a single chunk.
            # OpenAI's index identifies the call until this response ends.
            for call in getattr(choice.delta, "tool_calls", None) or []:
                index = call.index
                name = getattr(call.function, "name", None)
                if type(index) is not int or index < 0:
                    raise IncompleteModelReply("Invalid tool call index")
                if index not in calls:
                    if not call.id or not name:
                        raise IncompleteModelReply("Missing tool call identity")
                    batch = budget.batch
                    if batch is None:
                        reply = attempt.reply_ids[-1]
                        sdk_id = attempt.sdk_call_id(reply, call.id)
                        if budget.call is not None:
                            attempt.model_parents[reply, sdk_id] = budget.call.model_call_id
                    else:
                        if call.id in batch.call_ids:
                            raise IncompleteModelReply("Duplicate summary call ID")
                        batch.call_ids.add(call.id)
                        sdk_id = call.id
                    calls[index] = call.id, name, sdk_id
                original, tool_name, sdk_id = calls[index]
                if (call.id and call.id != original) or (name and name != tool_name):
                    raise IncompleteModelReply("Inconsistent tool call identity")
                call.id = sdk_id
                fragment = getattr(call.function, "arguments", None)
                if budget.batch is None and (protocol or budget.visible or attempt.requires_model_arguments(tool_name)):
                    # Capture the wire arguments before the SDK exposes mutable reply blocks.
                    key = attempt.reply_ids[-1], sdk_id, tool_name
                    arguments.setdefault(key, []).append(fragment or "")
                if name or fragment:
                    budget.progress()
        yield chunk
    if finish_reason not in {"stop", "tool_calls"}:
        raise IncompleteModelReply("Chat completion did not finish normally")
    await segment.finish()
    if budget.batch is None and not has_content and not calls:
        raise IncompleteModelReply("Model returned no answer or tool call")
    if protocol:
        reply = attempt.reply_ids[-1]
        bound = [(cid, name, "".join(arguments[reply, cid, name])) for _, name, cid in calls.values()]
        protocol.record(reply, "".join(content), bound, "".join(reasoning) if reasoning else None)
    if budget.batch is None and attempt.knowledge:
        attempt.model_arguments = {key: "".join(parts) for key, parts in arguments.items()}
    if budget.visible:
        for key, parts in arguments.items():
            attempt.public_arguments[key] = sha256("".join(parts).encode()).digest()


class EnvironmentModel(OpenAIChatModel):
    def __init__(self, *, credential, model, parameters):
        attempt = active_attempt.get()
        timeout = httpx2.Timeout(None, connect=attempt.timeouts.connect)
        url = attempt.model_endpoint
        client = DefaultAsyncHttpxClient(timeout=timeout, event_hooks={"request": [start_request]},
                                         follow_redirects=not official_endpoint(url))
        super().__init__(
            credential=OpenAICredential(api_key=os.environ["OPENAI_API_KEY"],
                                        base_url=url),
            model=model, parameters=parameters, stream=True, max_retries=0, context_size=attempt.window.size,
            client_kwargs={"http_client": client, "timeout": timeout, "max_retries": 0},
        )
        self.attempt = attempt
        self.attempt.clients.append(self.client)
        self.open_responses = {}
        attempt.exit_stack.push_async_callback(self.close_responses)

    async def close_responses(self):
        # Middleware may abandon the SDK iterator, even before its first read.
        for budget, response in tuple(self.open_responses.items()):
            try:
                await response.close()
            finally:
                await budget.settle("interrupted")

    async def count_tokens(self, messages, tools):
        """SDK runtime hints use raw messages. Tool result limits use bare assistant blocks."""
        if messages and messages[0].role == "system":
            # The SDK asks for a context-length hint before business middleware
            # has run. Do not count its entire registry or leak it via that hint.
            names = self.attempt.sent_tools
            if names is None:
                names = {DiscoverCapabilities.name}
            tools = [t for t in tools or () if t["function"]["name"] in names]
            system = assemble_system_message(self.attempt, messages, tools, estimate_only=True).message
            messages = with_business_data(system, messages[1:], self.attempt.data_json)
        return await super().count_tokens(protocol_messages(messages), tools)

    async def request_tokens(self, messages, tools, tool_choice):
        """Measure an assembled request without re-injecting the business prompt."""
        return await self._protocol_tokens(protocol_messages(messages), tools, tool_choice)

    async def _formatted(self, messages, tools, keys=None):
        wire = await self.formatter.format(messages)
        if self.attempt.protocol and tools and summary_calls.get() is None:
            await self.attempt.protocol.attach(self.attempt, self.formatter, messages, wire, keys)
        return wire

    async def _protocol_tokens(self, messages, tools, tool_choice):
        sdk = await super().count_tokens(messages, tools)
        payload = {"messages": await self._formatted(messages, tools)}
        functions, choice = self._format_tools(tools, tool_choice)
        if functions:
            payload["tools"] = functions
        if choice is not None:
            payload["tool_choice"] = choice
        size = len(json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode())
        return max(sdk, (size + 3) // 4)

    async def __call__(self, messages, tools=None, tool_choice=None, **kwargs):
        # Structured history compression calls _call_api directly.
        if RESERVED.intersection(kwargs) or "extra_body" in kwargs:
            raise ThinkingPolicyError()
        return await super().__call__(messages, tools, tool_choice, **(self.attempt.generation | kwargs))

    async def _call_api(self, model_name, messages, tools=None, tool_choice=None, *, measure_only=False, **kwargs):
        messages = protocol_messages(messages)
        tokens = await self._protocol_tokens(messages, tools, tool_choice)
        if measure_only:
            raise RequestSize(tokens)
        if tokens > self.attempt.window.available:
            self.attempt.failure = ContextCapacityExceeded()
            raise self.attempt.failure
        await self.attempt.retention.before_send(messages, summary=summary_calls.get() is not None)
        # SDK compression calls this path directly, bypassing on_model_call.
        # Charge authorization to the run deadline, not the network budget.
        if self.attempt.access is not None:
            await self.attempt.access.recheck()
        self.attempt.check_active()
        budget = ModelBudget(self.attempt, model_call(self.attempt, model_name, messages, tools))
        if budget.batch is not None and official_endpoint(self.attempt.model_endpoint):
            # Summaries are independent structured calls with tools and no
            # protocol history. Never inherit the business run's effort.
            kwargs["extra_body"] = {"thinking": {"type": "disabled"}}
        if self.attempt.protocol and tools and budget.batch is None:
            budget.protocol_wire = await self._formatted(messages, tools, budget.protocol_keys)
            kwargs["extra_body"] = {**kwargs.get("extra_body", {}), "messages": budget.protocol_wire}
        budget.knowledge_numbers = frozenset()
        if self.attempt.knowledge_message and budget.batch is None:
            message_id, numbers = self.attempt.knowledge_message
            if any(msg.id == message_id for msg in messages):
                budget.knowledge_numbers = numbers
        if budget.batch is None and self.attempt.access is not None:
            if await public_messages(self.attempt, messages, tools):
                functions, choice = self._format_tools(tools, tool_choice)
                expected = dict(model=model_name, stream=True, stream_options={"include_usage": True},
                                messages=budget.protocol_wire or await self.formatter.format(messages))
                if functions:
                    expected["tools"] = functions
                    if not self.parameters.parallel_tool_calls:
                        expected["parallel_tool_calls"] = False
                if choice is not None:
                    expected["tool_choice"] = choice
                expected.update(self.attempt.generation)
                expected.update(expected.pop("extra_body", {}))
                budget.expected = expected
        token = active_request.set(budget)
        try:
            async with budget.wait_for_model(budget.deadline):
                return await super()._call_api(model_name, messages, tools, tool_choice, **kwargs)
        except asyncio.CancelledError:
            await budget.settle("interrupted")
            raise
        except Exception as exc:
            await budget.settle("failed")
            if isinstance(self.attempt.failure, (BudgetExceeded, ThinkingPolicyError, IncompleteModelReply)):
                raise self.attempt.failure from None
            self.attempt.failure = exc
            if isinstance(exc, REQUEST_REJECTION_ERRORS):
                # Keep raw response details out of SDK tracebacks.
                raise_model_error(exc)
            raise
        finally:
            active_request.reset(token)

    def _parse_stream_response(self, start_datetime, response):
        # AgentScope constructs the parser in _call_api but iterates it later.
        budget = active_request.get()
        self.open_responses[budget] = response

        @asynccontextmanager
        async def checked_response():
            try:
                async with response as stream:
                    yield completed_chunks(stream, self.attempt, budget)
            except (asyncio.CancelledError, GeneratorExit):
                await budget.settle("interrupted")
                raise
            except Exception as exc:
                await budget.settle("failed")
                self.attempt.failure = exc
                raise
            else:
                await budget.settle("success")
            finally:
                self.open_responses.pop(budget, None)

        return super()._parse_stream_response(start_datetime, checked_response())


class EnvironmentCredential(CredentialBase):
    type: Literal["environment_openai"] = "environment_openai"

    @classmethod
    def get_chat_model_class(cls):
        return EnvironmentModel
