import asyncio
import logging
import os
from contextlib import asynccontextmanager
from contextvars import ContextVar
from typing import Literal

import httpx2
from agentscope.credential import CredentialBase, OpenAICredential
from agentscope.model import OpenAIChatModel
from openai import APITimeoutError, AuthenticationError, DefaultAsyncHttpxClient, PermissionDeniedError

from ..runtime.errors import IncompleteModelReply, ModelAccessDenied
from .events import active_attempt

logger = logging.getLogger(__name__)
active_request = ContextVar("model_request")


async def start_request(request):
    budget = active_request.get()
    request.extensions["trace"] = budget.trace
    budget.start("model_connect", budget.timeouts.connect)


class ModelBudget:
    def __init__(self, attempt):
        self.run_id = attempt.run_id
        self.timeouts = attempt.timeouts
        self.deadline = asyncio.timeout(None)

    def start(self, stage, seconds):
        now = asyncio.get_running_loop().time()
        # A buffered transport may not yield to the timeout callback before
        # switching stages. Never reschedule an already exhausted deadline.
        if self.overdue(now):
            raise TimeoutError
        self.stage = stage
        self.limit = seconds
        self.started = now
        self.deadline.reschedule(now + seconds)

    def overdue(self, now):
        expires = self.deadline.when()
        return expires is not None and now >= expires

    async def trace(self, event, info):
        # httpcore2 signals both fresh and pooled connections here. A proxy
        # CONNECT is still part of opening the connection to the actual model.
        if event in ("http11.send_request_headers.started", "http2.send_request_headers.started"):
            if info["request"].method != b"CONNECT":
                self.start("model_first_response", self.timeouts.first_response)

    def progress(self):
        self.stage = "model_stream_idle"
        self.limit = self.remaining = self.timeouts.stream_idle

    def log_timeout(self, elapsed):
        logger.warning("run_id=%s stage=%s elapsed_ms=%.0f", self.run_id, self.stage, elapsed * 1000)

    async def chunks(self, stream):
        loop = asyncio.get_running_loop()
        iterator = aiter(stream)
        while True:
            started = loop.time()
            try:
                # Leave the deadline before yielding. SDK handling, persistence
                # and tools are downstream, not time waiting on the model.
                async with asyncio.timeout(self.remaining):
                    chunk = await anext(iterator, None)
                    elapsed = loop.time() - started
                    if elapsed >= self.remaining:
                        raise TimeoutError
            except TimeoutError:
                self.log_timeout(self.limit - self.remaining + loop.time() - started)
                raise
            if chunk is None:
                return
            self.remaining -= elapsed
            yield chunk


def raise_model_error(error):
    if isinstance(error, APITimeoutError):
        raise TimeoutError() from error
    if isinstance(error, (AuthenticationError, PermissionDeniedError)):
        raise ModelAccessDenied() from error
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
    async for chunk in budget.chunks(stream):
        if chunk.choices:
            choice = chunk.choices[0]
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
                    sdk_id = attempt.sdk_call_id(attempt.reply_ids[-1], call.id)
                    calls[index] = call.id, name, sdk_id
                original, tool_name, sdk_id = calls[index]
                if (call.id and call.id != original) or (name and name != tool_name):
                    raise IncompleteModelReply("Inconsistent tool call identity")
                call.id = sdk_id
                if name or getattr(call.function, "arguments", None):
                    budget.progress()
        yield chunk
    if finish_reason not in {"stop", "tool_calls"}:
        raise IncompleteModelReply("Chat completion did not finish normally")


class EnvironmentModel(OpenAIChatModel):
    def __init__(self, *, credential, model, parameters):
        attempt = active_attempt.get()
        timeout = httpx2.Timeout(None, connect=attempt.timeouts.connect)
        client = DefaultAsyncHttpxClient(timeout=timeout, event_hooks={"request": [start_request]})
        super().__init__(
            credential=OpenAICredential(api_key=os.environ["OPENAI_API_KEY"],
                                        base_url=os.environ["OPENAI_BASE_URL"]),
            model=model, parameters=parameters, stream=True, max_retries=0,
            client_kwargs={"http_client": client, "timeout": timeout, "max_retries": 0},
        )
        self.attempt = attempt
        self.attempt.clients.append(self.client)

    async def _call_api(self, *args, **kwargs):
        budget = ModelBudget(self.attempt)
        token = active_request.set(budget)
        try:
            async with budget.deadline:
                response = await super()._call_api(*args, **kwargs)
                budget.remaining = budget.deadline.when() - asyncio.get_running_loop().time()
                if budget.remaining <= 0:
                    raise TimeoutError
                return response
        except Exception as exc:
            now = asyncio.get_running_loop().time()
            # The OpenAI client wraps transport trace failures as connection errors.
            if budget.deadline.expired() or budget.overdue(now) or isinstance(exc, APITimeoutError):
                budget.log_timeout(now - budget.started)
                self.attempt.failure = TimeoutError()
                raise self.attempt.failure from exc
            self.attempt.failure = exc
            raise
        finally:
            active_request.reset(token)

    def _parse_stream_response(self, start_datetime, response):
        # AgentScope constructs the parser in _call_api but iterates it later.
        budget = active_request.get()

        @asynccontextmanager
        async def checked_response():
            try:
                async with response as stream:
                    yield completed_chunks(stream, self.attempt, budget)
            except Exception as exc:
                self.attempt.failure = exc
                raise

        return super()._parse_stream_response(start_datetime, checked_response())


class EnvironmentCredential(CredentialBase):
    type: Literal["environment_openai"] = "environment_openai"

    @classmethod
    def get_chat_model_class(cls):
        return EnvironmentModel
