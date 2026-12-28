import asyncio
import json
import os
import re
from contextlib import asynccontextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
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
)
from .context.prompt import assemble_system_message, with_business_data
from .discovery import DiscoverCapabilities
from .events import active_attempt
from .outline import PublicOutline, public_messages, verified_request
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


# Decode adjacent escapes together so JSON combines UTF-16 surrogate pairs.
JSON_ESCAPES = re.compile(r'(?:\\(?:u[0-9a-fA-F]{4}|["\\/bfnrt]))+')


def redact(value, secrets):
    if isinstance(value, dict):
        return {redact(key, secrets): redact(item, secrets) for key, item in value.items()}
    if isinstance(value, list):
        return [redact(item, secrets) for item in value]
    if isinstance(value, str):
        for secret in secrets:
            value = value.replace(secret, "***")
        # Mixed Unicode escapes or quoted JSON can span multiple encoding layers.
        # Inspect a copy and hide the field if its original spelling is ambiguous.
        decoded = value
        while "\\" in decoded:
            decoded, count = JSON_ESCAPES.subn(lambda match: json.loads('"' + match[0] + '"'), decoded)
            if not count:
                break
            if any(secret in decoded for secret in secrets):
                return "***"
    return value


def show_request(request, attempt):
    body = json.loads(request.content)
    fields = {"model", "messages", "tools", "tool_choice", "temperature", "top_p",
              "max_tokens", "max_completion_tokens", "parallel_tool_calls"}
    fields.update(attempt.generation.get("extra_body", {}))
    selected = {key: value for key, value in body.items() if key in fields}
    rules = attempt.tool_rules
    if (attempt.knowledge or rules and (rules.local or rules.remote or rules.scripts)
            or any("reasoning" in msg or "reasoning_content" in msg for msg in body.get("messages", []))):
        # Messages can contain temporary fragments and private lookup arguments.
        selected.pop("messages", None)
    attempt.request_sequence += 1
    known = attempt.debug_secrets
    known.update(os.environ[name] for name in ("OPENAI_API_KEY", "NACOS_PASSWORD", "MCP_DELEGATION_SECRET")
                 if os.getenv(name))
    known.update(attempt.tools.credential_values())
    secrets = known | {json.dumps(secret, ensure_ascii=False)[1:-1] for secret in known}
    record = {"run_id": attempt.run_id, "sequence": attempt.request_sequence,
              "request": redact(selected, sorted(secrets, key=len, reverse=True))}
    print(json.dumps(record, ensure_ascii=False), flush=True)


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
    if budget.expected is not None:
        if not verified_request(json.loads(request.content), budget.expected):
            budget.rebuild = True
            raise ValueError("Unexpected outline request")
        if attempt.preview_delta and str(request.url) not in {
            "https://api.deepseek.com/chat/completions",
            "https://api.deepseek.com/v1/chat/completions",
        }:
            # Never bind a redirected or substituted upstream to the local page.
            attempt.preview_delta = None
        budget.outline = attempt.outline = PublicOutline(attempt, attempt.publish_outline)
    if attempt.debug_secrets is not None:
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
        sources = dict(common=obs.template_version, agent=obs.app_version,
                       environment=obs.template_version, capabilities=obs.template_version)
        if prompt.has_requirements:
            sources["requirements"] = obs.app_version
        if prompt.has_knowledge:
            sources["knowledge"] = obs.template_version
        meta.update(prompt_sources=sources, prompt_revision=prompt.revision)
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
        self.outline = None
        self.expected = None
        self.rebuild = False
        self.batch = summary_calls.get()
        self.timeouts = attempt.timeouts
        self.run_expires = attempt.expires_at
        self.stage = None
        self.clock = asyncio.get_running_loop().time
        self.deadline = asyncio.timeout(None)

    async def settle(self, status):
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


async def completed_chunks(stream, attempt, budget):
    finish_reason = None
    calls = {}
    arguments = {}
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
            if (budget.outline and not attempt.sent_tools
                    and (choice.delta.tool_calls or choice.finish_reason == "tool_calls")):
                raise IncompleteModelReply("Unexpected tool in plain question")
            primary = getattr(choice.delta, "reasoning_content", None)
            alternate = getattr(choice.delta, "reasoning", None)
            if isinstance(alternate, str) and alternate:
                if isinstance(primary, str) and primary and primary != alternate:
                    raise IncompleteModelReply("Conflicting reasoning fields")
                choice.delta.reasoning_content = alternate
            if has_text_delta(choice.delta):
                budget.progress()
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
                if budget.batch is None and attempt.requires_model_arguments(tool_name):
                    # Capture the wire arguments before the SDK exposes mutable reply blocks.
                    key = attempt.reply_ids[-1], sdk_id, tool_name
                    arguments.setdefault(key, []).append(fragment or "")
                if name or fragment:
                    budget.progress()
            if budget.outline:
                if attempt.preview_delta:
                    budget.outline.wire_delta = primary if isinstance(primary, str) else None
                async for signal in budget.outline.filter_chunk(chunk):
                    yield signal
        yield chunk
    if finish_reason not in {"stop", "tool_calls"}:
        raise IncompleteModelReply("Chat completion did not finish normally")
    if budget.outline:
        await budget.outline.close()
        if not budget.outline.has_answer and not (calls and finish_reason == "tool_calls"):
            # The SDK otherwise retries an empty text response as another agent step.
            raise IncompleteModelReply("Model returned no answer")
    if budget.batch is None and attempt.knowledge:
        attempt.model_arguments = {key: "".join(parts) for key, parts in arguments.items()}


class EnvironmentModel(OpenAIChatModel):
    def __init__(self, *, credential, model, parameters):
        attempt = active_attempt.get()
        timeout = httpx2.Timeout(None, connect=attempt.timeouts.connect)
        client = DefaultAsyncHttpxClient(timeout=timeout, event_hooks={"request": [start_request]})
        super().__init__(
            credential=OpenAICredential(api_key=os.environ["OPENAI_API_KEY"],
                                        base_url=os.environ["OPENAI_BASE_URL"]),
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

    async def _protocol_tokens(self, messages, tools, tool_choice):
        sdk = await super().count_tokens(messages, tools)
        payload = {"messages": await self.formatter.format(messages)}
        functions, choice = self._format_tools(tools, tool_choice)
        if functions:
            payload["tools"] = functions
        if choice is not None:
            payload["tool_choice"] = choice
        size = len(json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode())
        return max(sdk, (size + 3) // 4)

    async def __call__(self, messages, tools=None, tool_choice=None, **kwargs):
        # Structured history compression calls _call_api directly.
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
        budget.knowledge_numbers = frozenset()
        if self.attempt.knowledge_message and budget.batch is None:
            message_id, numbers = self.attempt.knowledge_message
            if any(msg.id == message_id for msg in messages):
                budget.knowledge_numbers = numbers
        original = messages
        if self.attempt.publish_outline and budget.batch is None:
            candidate = await public_messages(self.attempt, messages, tools)
            if candidate and await self._protocol_tokens(candidate, tools, tool_choice) <= self.attempt.window.available:
                messages = candidate
                functions, choice = self._format_tools(tools, tool_choice)
                expected = dict(model=model_name, stream=True, stream_options={"include_usage": True},
                                messages=await self.formatter.format(messages))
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
                try:
                    return await super()._call_api(model_name, messages, tools, tool_choice, **kwargs)
                except Exception:
                    if not budget.rebuild:
                        raise
                # The request hook rejected the candidate before any network send.
                budget.expected = None
                await self.attempt.retention.before_send(original, summary=False)
                await self.attempt.access.recheck()
                if await self._protocol_tokens(original, tools, tool_choice) > self.attempt.window.available:
                    raise ContextCapacityExceeded()
                return await super()._call_api(model_name, original, tools, tool_choice, **kwargs)
        except asyncio.CancelledError:
            await budget.settle("interrupted")
            raise
        except Exception as exc:
            await budget.settle("failed")
            if isinstance(self.attempt.failure, BudgetExceeded):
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
                if budget.outline is not None and self.attempt.outline is budget.outline:
                    self.attempt.outline = None
                self.open_responses.pop(budget, None)

        return super()._parse_stream_response(start_datetime, checked_response())


class EnvironmentCredential(CredentialBase):
    type: Literal["environment_openai"] = "environment_openai"

    @classmethod
    def get_chat_model_class(cls):
        return EnvironmentModel
