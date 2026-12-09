import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from agentscope.agent import Agent
from agentscope.credential import OpenAICredential
from agentscope.event import TextBlockDeltaEvent, ToolResultEndEvent, ToolResultStartEvent, ToolResultTextDeltaEvent
from agentscope.message import Msg
from agentscope.model import OpenAIChatModel

from .tools.catalog import RunTools


class ToolExecutionError(RuntimeError):
    pass


class IncompleteModelReply(RuntimeError):
    pass


async def completed_chunks(stream):
    finish_reason = None
    async for chunk in stream:
        if chunk.choices and chunk.choices[0].finish_reason is not None:
            finish_reason = chunk.choices[0].finish_reason
        yield chunk
    if finish_reason not in {"stop", "tool_calls"}:
        raise IncompleteModelReply("Chat completion did not finish normally")


class CheckedOpenAIChatModel(OpenAIChatModel):
    # AgentScope 2.0.12 discards the upstream finish_reason during event conversion.
    def _parse_stream_response(self, start_datetime, response):
        @asynccontextmanager
        async def checked_response():
            async with response as stream:
                yield completed_chunks(stream)

        return super()._parse_stream_response(start_datetime, checked_response())


def create_model() -> OpenAIChatModel:
    return CheckedOpenAIChatModel(
        credential=OpenAICredential(
            api_key=os.environ["OPENAI_API_KEY"],
            base_url=os.environ["OPENAI_BASE_URL"],
        ),
        model=os.environ["OPENAI_MODEL"],
        stream=True,
        max_retries=0,
        client_kwargs={"timeout": 60.0, "max_retries": 0},
    )


async def run_agent(model: OpenAIChatModel, messages: list[Msg], tools: RunTools) -> AsyncIterator[dict]:
    agent = Agent(
        name="assistant",
        system_prompt=(
            "Answer the user's question in their language. For the current date or time, "
            "call get_current_time and answer using the returned UTC timestamp. "
            "If a question depends on an unavailable or failed tool, state which fact could "
            "not be verified and retain facts confirmed by other tools. For unrelated questions, "
            "answer normally."
            + ("\nUnavailable capabilities this run:\n" + "\n".join(tools.unavailable)
               if tools.unavailable else "")
        ),
        model=model,
        toolkit=tools.toolkit,
    )
    local_clock_calls = set()
    async for event in agent.reply_stream(messages, yield_final_msg=True):
        if isinstance(event, TextBlockDeltaEvent):
            yield {"type": "text", "text": event.delta}
        elif isinstance(event, ToolResultStartEvent):
            if event.tool_call_name == "get_current_time":
                local_clock_calls.add(event.tool_call_id)
            yield {"type": "tool", "name": event.tool_call_name, "id": event.tool_call_id}
        elif isinstance(event, ToolResultTextDeltaEvent):
            yield {"type": "tool_output", "text": event.delta, "id": event.tool_call_id}
        elif isinstance(event, ToolResultEndEvent) and event.tool_call_id in local_clock_calls:
            local_clock_calls.remove(event.tool_call_id)
            if event.state != "success":
                raise ToolExecutionError("Local clock did not complete")
        elif isinstance(event, Msg):
            if event.finished_reason != "completed":
                raise RuntimeError("Agent reply did not complete")
            yield {"type": "done", "answer": event.get_text_content()}
            return
    raise RuntimeError("Agent stream ended without a final message")
