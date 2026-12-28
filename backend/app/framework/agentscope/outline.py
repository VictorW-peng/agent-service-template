"""Decide eligibility for one business call, then consume its public content prefix."""
import json
import re
from datetime import datetime
from hashlib import sha256

from agentscope.agent import InjectionConfig
from agentscope.message import TextBlock

from ..prompts.loader import framework_templates
from ..runtime.errors import valid_public_text
from .discovery import DiscoverCapabilities

STEP = "[思路] "
ANSWER = "[回答]"
MAX_LINES = 4
MAX_BYTES = 1024

# Only the reviewed stock instructions qualify implicitly, even if agent.md is replaced.
STOCK_INSTRUCTIONS_SHA256 = "0a7b2ba9aa1ff8730f53d8352b17f2e8f6cfd13f8e49f4699f7c693db8c38124"


def public_role(declaration, compiled):
    if declaration is None or compiled is None:
        return False
    if declaration.public_instructions is not None:
        return declaration.public_instructions
    return sha256(compiled.instructions.encode()).hexdigest() == STOCK_INSTRUCTIONS_SHA256


def verified_request(body, expected):
    """Compare the final SDK payload, not just a list of tool names or the prompt."""
    return body == expected


_clock = re.compile(re.escape(InjectionConfig().template).replace(
    re.escape("{runtime_state}"),
    r"<current-time>\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d</current-time>\n<timezone>UTC</timezone>",
))


def public_hint(block):
    return isinstance(block.hint, str) and _clock.fullmatch(block.hint)


def outline_fingerprint(message):
    # The SDK removes internal discovery exchanges before the following turn.
    content = [b for b in message.content if getattr(b, "name", None) != DiscoverCapabilities.name]
    visible = message.model_copy(update={"content": content})
    return sha256(visible.model_dump_json().encode()).hexdigest()


def approved_tool(attempt, name):
    function = attempt.tools.local_tools.get(name)
    return (function is not None and any(function is item for item in attempt.approved_tools)
            and not attempt.tool_rules.for_local(function))


def public_exchange(attempt, message):
    """Require pairs with the same complete result the user was allowed to see."""
    calls = {}
    for block in message.content:
        if block.type == "hint" and not public_hint(block):
            return False
        if block.type in ("text", "hint", "thinking"):
            continue
        if block.type == "tool_call":
            if block.id in calls:
                return False
            calls[block.id] = block
            continue
        if block.type != "tool_result" or block.state != "success":
            return False
        call = calls.pop(block.id, None)
        if not call or call.name != block.name or not isinstance(block.output, list):
            return False
        if not all(isinstance(part, TextBlock) for part in block.output):
            return False
        result = "".join(part.text for part in block.output)
        if block.name == DiscoverCapabilities.name:
            # Only a successful lookup of a pre-approved public schema is innocuous.
            try:
                query = json.loads(call.input)
            except (TypeError, ValueError):
                return False
            if (not isinstance(query, dict) or query.keys() != {"mode", "kind", "query"}
                    or query["mode"] != "find" or query["kind"] != "tool"
                    or not isinstance(query["query"], str) or not approved_tool(attempt, query["query"])
                    or result != '{"status":"matched"}'):
                return False
        elif (not approved_tool(attempt, block.name)
              or attempt.public_results.get((message.id, block.id)) != (block.name, sha256(result.encode()).digest())):
            return False
    return not calls


async def delivered(attempt, message):
    entry = attempt.retention.history.get(message.id, {})
    origin = entry.get("message", {})
    if (origin.get("scope") != "session" or origin.get("source") != ["message", message.role]
            or origin.get("id") != message.id or message.role not in ("user", "assistant")):
        return False
    proof = entry.get("public_outline")
    if proof:
        return (not any(getattr(b, "name", None) == DiscoverCapabilities.name for b in message.content)
                and proof == outline_fingerprint(message) and all(
                    approved_tool(attempt, b.name) for b in message.content if b.type == "tool_call"))
    # Old snapshots have no public proof. Only accept exact delivered plain text.
    if not attempt.read_delivered or any(
            b.type != "text" and not (b.type == "hint" and public_hint(b)) for b in message.content):
        return False
    run = await attempt.read_delivered(origin["run_id"])
    text = "".join(b.text for b in message.content if b.type == "text")
    return run["status"] == "completed" and text == run["input" if message.role == "user" else "answer"]


async def public_messages(attempt, messages, tools):
    if (not attempt.public_instructions or not messages or not attempt.reply_ids
            or attempt.business_prompt_id != messages[0].id or messages[0].role != "system"
            or attempt.knowledge or attempt.requirements or attempt.data_json or attempt.hooks.middlewares
            or attempt.retention.summaries or attempt.retention.refs or attempt.skills.packages):
        return None
    names = {t["function"]["name"] for t in tools or ()}
    if DiscoverCapabilities.name in names:
        names.remove(DiscoverCapabilities.name)
        # The first business call can answer directly with only discovery offered.
        if not names:
            names.update(item.name for item in attempt.capabilities.catalog)
    if (tools and not names) or any(not approved_tool(attempt, name) for name in names):
        return None
    question = False
    for msg in messages[1:]:
        if msg.id == attempt.input_id:
            if (question or msg.role != "user" or len(msg.content) != 1 or not isinstance(msg.content[0], TextBlock)
                    or msg.content[0].text != attempt.run.input):
                return None
            question = True
        elif msg.id == attempt.reply_ids[-1]:
            if not question or msg.role != "assistant" or not public_exchange(attempt, msg):
                return None
        elif question or not await delivered(attempt, msg):
            return None
    if not question:
        return None
    prompt = messages[0].model_copy(deep=True)
    prompt.content[0].text += "\n\n" + framework_templates()["runtime/public_outline.md"]
    return [prompt, *messages[1:]]


class PublicOutline:
    def __init__(self, attempt, publish):
        self.attempt = attempt
        self.publish = publish
        self.reply = attempt.reply_ids[-1]
        attempt.outline_call += 1
        self.call = attempt.outline_call
        self.wire_delta = None
        self.synthetic = False
        self.block = None
        self.index = None
        self.has_answer = False
        self.cutoff = None
        self.pending = ""
        self.lines = 0
        self.closed = False

    async def filter_chunk(self, chunk):
        choice = chunk.choices[0]
        delta = choice.delta
        private = getattr(delta, "reasoning_content", None)
        boundary = bool(delta.tool_calls) or choice.finish_reason == "tool_calls"
        if not self.closed:
            if private and self.cutoff is not None:
                # Do not let a later reasoning block borrow the first block's prefix.
                delta.content = self.pending + (delta.content or "") or None
                self.pending = ""
                await self.close()
            elif boundary or delta.content or (choice.finish_reason and self.pending):
                # AgentScope uses naive local timestamps. Capture arrival before batching.
                if self.cutoff is None:
                    self.cutoff = datetime.now().isoformat()
                if private:
                    # Bind the real SDK signal before processing content from the same frame.
                    signal = chunk.model_copy(deep=True)
                    signal.usage = None
                    signal.choices[0].finish_reason = None
                    signal.choices[0].delta.content = None
                    signal.choices[0].delta.tool_calls = None
                    yield signal
                    delta.reasoning_content = None
                    if getattr(delta, "reasoning", None):
                        delta.reasoning = None
                if delta.content or not boundary:
                    delta.content = await self.feed(
                        delta.content or "", final=bool(choice.finish_reason) and not boundary) or None
                if boundary:
                    self.pending = ""
                    await self.close()
        if delta.content and delta.content.strip():
            self.has_answer = True

    async def close(self):
        if self.closed:
            return
        self.closed = True
        if self.attempt.outline is not self:
            return
        if self.synthetic:
            await self.attempt.sink("thinking.finished", dict(reply_id=self.reply, block_index=self.index))
        elif self.block is not None and self.cutoff is not None:
            await self.attempt.finish_thinking(self.reply, self.block, self.cutoff)

    async def feed(self, text, *, final=False):
        """Consume only complete, approved lines. Forward the unconsumed suffix verbatim."""
        if not text and final:
            text, self.pending = self.pending, ""
        while text:
            # Limit the slice before encoding even if a single HTTP chunk is huge.
            end = text.find("\n", 0, MAX_BYTES + 1)
            count = end + 1 if end >= 0 else min(len(text), MAX_BYTES + 1)
            part = self.pending + text[:count]
            line = part.removesuffix("\n").removesuffix("\r")
            step = self.lines < MAX_LINES and (STEP.startswith(line) or line.startswith(STEP))
            answer = self.lines and ANSWER.startswith(line)
            if (not (step or answer) or not valid_public_text(part, allow_blank=True)
                    or len(part.removesuffix("\n").encode()) > MAX_BYTES):
                break
            if end < 0 and not final:
                self.pending = part
                return ""
            if answer and line == ANSWER:
                self.pending = ""
                await self.close()
                return text[count:]
            value = line.removeprefix(STEP)
            if not line.startswith(STEP) or not valid_public_text(value) or "\r" in value:
                break
            self.attempt.check_active()
            await self.attempt.access.recheck()
            if self.attempt.outline is not self or self.attempt.outline_call != self.call:
                raise RuntimeError("Stale outline source")
            if self.block is None:
                self.synthetic = True
                self.block = object()
                indices = self.attempt.thinking_indices[self.reply]
                self.index = indices[self.block] = len(indices)
                await self.attempt.sink("thinking.started", dict(
                    reply_id=self.reply, block_index=self.index, kind="outline"))
            await self.publish(self.reply, self.index, value + "\n")
            self.lines += 1
            self.pending = ""
            text = text[count:]
        if not text and not final:
            return ""
        tail = self.pending + text
        self.pending = ""
        await self.close()
        return tail
