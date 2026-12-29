"""Check final inputs against application approval and per-invocation evidence."""
import json
import re
from hashlib import sha256

from agentscope.agent import InjectionConfig
from agentscope.message import TextBlock

from .discovery import DiscoverCapabilities, search
from .results import compile_tool_results
from .tool_access import local_source

# Only the reviewed stock instructions qualify implicitly, even if agent.md is replaced.
STOCK_INSTRUCTIONS_SHA256 = "0a7b2ba9aa1ff8730f53d8352b17f2e8f6cfd13f8e49f4699f7c693db8c38124"


def public_role(declaration, compiled):
    if declaration is None or compiled is None:
        return False
    if declaration.public_instructions is not None:
        return declaration.public_instructions
    return sha256(compiled.instructions.encode()).hexdigest() == STOCK_INSTRUCTIONS_SHA256


def policy_stamp(business, prompts, version, field, *, tool_rules=None):
    """Invalidate old segment approvals on a deployment or public source change."""
    if tool_rules is None:
        tool_rules = compile_tool_results(business)
    tools = sorted((fn.__module__, fn.__qualname__, business.local_tool_versions.get(fn),
                    fn.__doc__ or "") for fn in business.public_thinking_tools)
    policy = [version, field, public_role(business.prompts, prompts), prompts.instructions, tools,
              business.bind is None, business.memory is None, business.agent_cls.__qualname__]
    # As in approved_tool, any result projection excludes the tool from native
    # disclosure. Preserve the existing stamp when all reviewed tools are unfiltered.
    filtered = sorted(local_source(fn) for fn in business.public_thinking_tools if tool_rules.has_local(fn))
    if filtered:
        policy.append(filtered)
    return sha256(json.dumps(policy, ensure_ascii=False).encode()).hexdigest()


def verified_request(body, expected):
    """Compare the final SDK payload, not just a list of tool names or the prompt."""
    return body == expected


_clock = re.compile(re.escape(InjectionConfig().template).replace(
    re.escape("{runtime_state}"),
    r"<current-time>\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d</current-time>\n<timezone>UTC</timezone>",
))


def public_hint(block):
    return isinstance(block.hint, str) and _clock.fullmatch(block.hint)


def projection_fingerprint(attempt, message):
    # The SDK removes internal discovery exchanges before the following turn.
    content = [b for b in message.content if getattr(b, "name", None) != DiscoverCapabilities.name]
    visible = message.model_copy(update={"content": content})
    tools = []
    for block in content:
        if block.type == "tool_call":
            fn = attempt.tools.local_tools.get(block.name)
            if fn is None:
                return None
            tools.append((local_source(fn), attempt.approved_versions.get(fn)))
    return sha256(json.dumps([visible.model_dump_json(), tools]).encode()).hexdigest()


def approved_tool(attempt, name):
    function = attempt.tools.local_tools.get(name)
    return (function is not None and any(function is item for item in attempt.approved_tools)
            and not attempt.tool_rules.has_local(function))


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
            _, matches = search(attempt.capabilities.catalog, query)
            if (len(matches) != 1 or matches[0].kind != "tool" or not approved_tool(attempt, matches[0].name)
                    or result != '{"status":"matched"}'):
                return False
        elif (not approved_tool(attempt, block.name)
              or attempt.public_results.get((message.id, block.id)) != (block.name, sha256(result.encode()).digest())):
            return False
    return not calls


def old_exchange(attempt, message, run, entry):
    """Cross-check the saved SDK pair with the independent public receipt and adopted source."""
    pending = {}
    seen = set()
    for block in message.content:
        if block.type == "text" or (block.type == "hint" and public_hint(block)):
            continue
        if block.type == "tool_call" and message.role == "assistant":
            if block.id in seen or not approved_tool(attempt, block.name):
                return False
            seen.add(block.id)
            pending[block.id] = block.name
            continue
        if (block.type != "tool_result" or block.state != "success" or pending.pop(block.id, None) != block.name
                or not isinstance(block.output, list) or not all(isinstance(b, TextBlock) for b in block.output)):
            return False
        source = local_source(attempt.tools.local_tools[block.name])
        if not any(s.kind == "tool" and s.public and s.initiator == "model" and s.source == source
                   and s.origin_run_id == run["run_id"] for s in attempt.access.sources):
            return False
        observations = [o for o in entry.get("observations", []) if o.get("call") == block.id]
        tools = [t for t in run["tools"] if t.get("reply_id") == message.id and t.get("tool_call_id") == block.id]
        if len(tools) != 1 or len(observations) != 1:
            return False
        receipt, tool = observations[0], tools[0]
        if (receipt.get("run_id") != run["run_id"] or receipt.get("reply") != message.id
                or receipt.get("binding") != list(source) or not receipt.get("id")
                or receipt["id"] != tool.get("invocation_id") or receipt.get("scope") != "session"
                or receipt.get("notice_chars") != 0 or receipt.get("readable") is not True
                or tool.get("initiator") != "model" or tool.get("source") != "local"
                or tool.get("name") != block.name or tool.get("status") != "success"
                or tool.get("output_status") or tool.get("output") != "".join(b.text for b in block.output)):
            return False
    return not pending


async def delivered(attempt, message):
    entry = attempt.retention.history.get(message.id, {})
    origin = entry.get("message", {})
    if (origin.get("scope") != "session" or origin.get("source") != ["message", message.role]
            or origin.get("id") != message.id or message.role not in ("user", "assistant")):
        return False
    proof = entry.get("native_projection_v1")
    if proof:
        return (not any(getattr(b, "name", None) == DiscoverCapabilities.name for b in message.content)
                and proof == projection_fingerprint(attempt, message) and all(
                    approved_tool(attempt, b.name) for b in message.content if b.type == "tool_call"))
    if not attempt.read_delivered or not origin.get("run_id"):
        return False
    run = await attempt.read_delivered(origin["run_id"])
    text = "".join(b.text for b in message.content if b.type == "text")
    return (run["status"] == "completed" and not run.get("requires_reuse")
            and text == run["input" if message.role == "user" else "answer"]
            and old_exchange(attempt, message, run, entry))


async def public_messages(attempt, messages, tools):
    if (attempt.access is None or attempt.access.restricted or not attempt.public_instructions or not messages or not attempt.reply_ids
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
    return messages
