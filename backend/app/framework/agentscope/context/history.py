"""Group SDK messages without separating tool calls from their results."""
import asyncio
from datetime import datetime

from agentscope.agent import ContextConfig
from agentscope.agent._utils import _resolve_timezone
from agentscope.message import AssistantMsg, Usage, UserMsg
from agentscope.model import FinishedReason
from agentscope.tool import ToolChoice

from ..model import RequestSize, SummaryBatch, summary_calls
from ...prompts.sections import compression_prompt, follow_up_prefix


def groups(message):
    """Yield adjacent calls, their parallel results and any interleaved blocks as one unit."""
    blocks = []
    pending = set()
    for block in message.content:
        blocks.append(block)
        if block.type == "tool_call":
            pending.add(block.id)
        elif block.type == "tool_result":
            pending.discard(block.id)
        if not pending:
            yield message.model_copy(update={"content": blocks})
            blocks = []
    if blocks:
        yield message.model_copy(update={"content": blocks})


def rebuild(parts):
    """Reassemble selected groups under the original reply ID, retaining usage and metadata."""
    messages = {}
    for part in parts:
        if part.id in messages:
            messages[part.id].content.extend(part.content)
        else:
            messages[part.id] = part.model_copy(update={"content": list(part.content)})
    return list(messages.values())


async def largest(count, fits):
    if count and await fits(count):
        return count
    low, high = 0, count
    while low + 1 < high:
        mid = (low + high) // 2
        if await fits(mid):
            low = mid
        else:
            high = mid
    return low


def splittable(part):
    if part.role != "assistant" or len(part.content) != 1 or part.content[0].type != "text":
        return False
    # Never split a restored object or JSON-like assistant output.
    return not part.content[0].text.lstrip().startswith((follow_up_prefix(), "{", "["))


def fragment(part, text):
    return part.model_copy(update={"content": [part.content[0].model_copy(update={"text": text})]})


async def summarize(agent, attempt, parts, config, instructions, previous, *, parent_step_id, whole_turns=False):
    """Return the new summary and unconsumed groups. No mutation until a valid reply."""
    injection = agent.injection_config
    now = datetime.now(_resolve_timezone(injection.timezone))
    current_time = f"{now.strftime(injection.time_format)} ({injection.timezone})"
    prompt = compression_prompt(config.compression_prompt, current_time)
    prefix = [UserMsg("user", previous)] if previous else []
    suffix = []
    if instructions is not None:
        suffix.append(AssistantMsg(agent.name, [instructions]))
    suffix.append(UserMsg("user", prompt))

    async def generate(batch, measure_only):
        # Let 2.0.12 add the real tool schema, forced choice and final reminder in both paths.
        messages = [*prefix, *rebuild(batch), *suffix]
        return await agent.model.generate_structured_output(
            messages, config.summary_schema, tool_choice=ToolChoice(mode="generate_structured_output"),
            measure_only=measure_only)

    async def fits(batch):
        try:
            await generate(batch, True)
        except RequestSize as size:
            return size.args[0] <= attempt.window.available
        raise RuntimeError("SDK bypassed summary sizing")

    # SDK storage round-trips defaults as explicit fields, so compare the effective prompt.
    custom = (attempt.custom_compression
              or config.compression_prompt != ContextConfig.model_fields["compression_prompt"].default)
    token = summary_calls.set(SummaryBatch(parent_step_id, custom_prompt=custom))
    try:
        if whole_turns:
            ends = [i for i, part in enumerate(parts, 1) if part.role == "assistant"
                    and (i == len(parts) or parts[i].role == "user")]
            selected = await largest(len(ends), lambda n: fits(parts[:ends[n - 1]]))
            count = ends[selected - 1] if selected else 0
        else:
            count = await largest(len(parts), lambda n: fits(parts[:n]))
        batch, rest = parts[:count], parts[count:]
        if not whole_turns and rest and splittable(rest[0]):
            part = rest[0]
            text = part.content[0].text
            split = await largest(len(text), lambda n: fits([*batch, fragment(part, text[:n])]))
            if split:
                batch.append(fragment(part, text[:split]))
                rest[0] = fragment(part, text[split:])
        if not batch:
            return None
        attempt.check_active()
        result = await generate(batch, False)
    finally:
        summary_calls.reset(token)
    attempt.check_active()
    if result.finished_reason == FinishedReason.INTERRUPTED:
        raise asyncio.CancelledError()
    if result.usage is not None:
        usage = result.usage
        agent.state.append_context(agent.name, [])
        agent.state.get_reply_message(agent.name).append_usage(
            Usage(input_tokens=usage.input_tokens, output_tokens=usage.output_tokens,
                  cache_input_tokens=usage.cache_input_tokens or 0,
                  cache_creation_input_tokens=usage.cache_creation_input_tokens or 0))
    return config.summary_template.format(**result.content), rest, batch
