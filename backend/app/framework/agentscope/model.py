import os
from contextlib import asynccontextmanager
from typing import Literal

from agentscope.credential import CredentialBase, OpenAICredential
from agentscope.model import OpenAIChatModel
from openai import APITimeoutError, AuthenticationError, PermissionDeniedError

from ..runtime.errors import IncompleteModelReply, ModelAccessDenied
from .events import active_attempt


def raise_model_error(error):
    if isinstance(error, APITimeoutError):
        raise TimeoutError() from error
    if isinstance(error, (AuthenticationError, PermissionDeniedError)):
        raise ModelAccessDenied() from error
    raise error


async def completed_chunks(stream, attempt):
    finish_reason = None
    calls = {}
    async for chunk in stream:
        if chunk.choices:
            choice = chunk.choices[0]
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
                    sdk_id = attempt.tools.sdk_call_id(attempt.reply_ids[-1], call.id)
                    calls[index] = call.id, name, sdk_id
                original, tool_name, sdk_id = calls[index]
                if (call.id and call.id != original) or (name and name != tool_name):
                    raise IncompleteModelReply("Inconsistent tool call identity")
                call.id = sdk_id
        yield chunk
    if finish_reason not in {"stop", "tool_calls"}:
        raise IncompleteModelReply("Chat completion did not finish normally")


class EnvironmentModel(OpenAIChatModel):
    def __init__(self, *, credential, model, parameters):
        super().__init__(
            credential=OpenAICredential(api_key=os.environ["OPENAI_API_KEY"],
                                        base_url=os.environ["OPENAI_BASE_URL"]),
            model=model, parameters=parameters, stream=True, max_retries=0,
            client_kwargs={"timeout": 60.0, "max_retries": 0},
        )
        self.attempt = active_attempt.get()
        self.attempt.clients.append(self.client)

    async def _call_api(self, *args, **kwargs):
        try:
            return await super()._call_api(*args, **kwargs)
        except Exception as exc:
            self.attempt.failure = exc
            raise

    async def _parse_stream_response(self, start_datetime, response):
        @asynccontextmanager
        async def checked_response():
            async with response as stream:
                yield completed_chunks(stream, self.attempt)

        try:
            async for delta in super()._parse_stream_response(start_datetime, checked_response()):
                yield delta
        except Exception as exc:
            self.attempt.failure = exc
            raise


class EnvironmentCredential(CredentialBase):
    type: Literal["environment_openai"] = "environment_openai"

    @classmethod
    def get_chat_model_class(cls):
        return EnvironmentModel
