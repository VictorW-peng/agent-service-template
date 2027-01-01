"""Budget the actual request after business middleware has narrowed its tools."""
import asyncio

from agentscope.exception import StructuredOutputError
from agentscope.message import UserMsg

from ...runtime.errors import ContextCapacityExceeded
from ..reasoning import MissingHistory, MissingProtocol
from .history import groups, largest, rebuild, summarize
from .history_access import fit_rebuilt_history
from .prompt import (
    assemble_system_message, history_references_message, knowledge_fragments_message, with_business_data,
)
from .readback import ReadContext
from .retention import object_bound


def history_groups(state, messages, input_id):
    """Only consume persisted SDK history present in this request and cleared by the source policy."""
    known = {msg.id: msg for msg in state.context}
    for msg in messages:
        if msg.id in (input_id, state.reply_id):
            break
        if known.get(msg.id) == msg:
            yield from groups(msg)


def replace_history(messages, removed, remaining):
    kept = {msg.id: msg for msg in rebuild(remaining)}
    return [kept.get(msg.id, msg) for msg in messages if msg.id not in removed or msg.id in kept]


class RequestBudget:
    """Price each replacement with its actual capability prompt and minimum directory."""

    def __init__(self, agent, attempt, raw, tools, choice):
        self.agent = agent
        self.attempt = attempt
        self.raw = raw
        self.choice = choice
        self.rows = []
        self.new_directory = False
        self.set_tools(tools)

    def set_tools(self, tools):
        self.tools = tools
        self.normal = [t for t in tools if t["function"]["name"] != ReadContext.name]
        self.can_offer = len(tools) != len(self.normal) and self.attempt.offloader.enabled
        system = assemble_system_message(self.attempt, self.raw, self.normal).message
        self.base = with_business_data(system, self.raw[1:], self.attempt.data_json)
        self.prompt = (assemble_system_message(self.attempt, self.raw[:1], tools).message
                       if self.can_offer else None)

    def assemble(self, messages, count):
        if not count:
            return messages, self.normal, self.choice if self.normal else None
        index = next(i for i, msg in enumerate(messages) if msg.id == self.attempt.input_id)
        directory = history_references_message(self.rows[-count:])
        return [self.prompt, *messages[1:index], directory, *messages[index:]], self.tools, self.choice

    async def size(self, messages, count=1):
        return await self.agent.model.request_tokens(*self.assemble(messages, min(count, len(self.rows))))

    async def stage(self, mark):
        """Expose all parts of one move together, or undo it before measuring."""
        end = len(self.attempt.retention.refs)
        if not self.can_offer or mark == end:
            return True
        added = await self.attempt.offloader.directory(mark)
        if len(added) != end - mark:
            self.attempt.offloader.discard_since(mark)
            return False
        self.rows.extend(added)
        return True

    def rollback(self, mark, row_count):
        del self.rows[row_count:]
        self.attempt.offloader.discard_since(mark)


async def prepare(agent, attempt, raw, tools, choice):
    budget = RequestBudget(agent, attempt, raw, tools, choice)
    offloader = attempt.offloader
    if budget.can_offer:
        budget.rows = await offloader.directory()
    offloader.hidden_refs = {entry["ref"] for entry in attempt.retention.refs} - {row["ref"] for row in budget.rows}
    budget.base = offloader.project(budget.base)
    if attempt.rebuilt_messages and not (attempt.protocol and budget.normal):
        await fit_rebuilt_history(agent, attempt.rebuilt_messages, attempt.window.available, budget)
        attempt.rebuilt_messages = 0
    messages = await compress(agent, attempt, budget)
    if budget.can_offer:
        messages = await reduce_observations(attempt, budget, messages)

    async def fits(count):
        return await budget.size(messages, count) <= attempt.window.available

    # A returned page already carries its reference. Prefer its contents over repeating the index.
    minimum = 0 if offloader.readbacks and not budget.new_directory else 1
    await offloader.fit_pages(messages, lambda: fits(minimum))
    count = await largest(len(budget.rows), fits)
    # Never send a newly shortened request without the means to recover the removed data.
    if budget.new_directory and not count:
        raise ContextCapacityExceeded()
    return budget.assemble(messages, count)


async def include_knowledge(agent, attempt, messages, tools, choice):
    """Fit after final tool narrowing. Never move history or consume the output reserve."""
    knowledge = attempt.knowledge
    attempt.knowledge_message = None
    rows = knowledge.candidates()
    if not rows and not knowledge.notice():
        return messages
    index = next(i for i, msg in enumerate(messages) if msg.id == attempt.input_id)

    def assemble(count):
        temporary = knowledge_fragments_message(rows[:count], knowledge.notice())
        return [*messages[:index], temporary, *messages[index:]]

    async def fits(count):
        size = await agent.model.request_tokens(assemble(count), tools, choice)
        return size <= attempt.window.available

    count = len(rows)
    if not await fits(count):
        knowledge.window_limited = True
        count = await largest(max(0, count - 1), fits)
        if not count and not await fits(0):
            return messages
    request = assemble(count)
    attempt.knowledge_message = request[index].id, frozenset(row["number"] for row in rows[:count])
    return request


def candidates(attempt, messages):
    for msg in messages:
        for block in msg.content:
            if block.type == "tool_result" and (msg.id, block.id) not in attempt.internal_calls:
                yield len(str(block.output)), msg, block
            elif block.type == "text" and msg.role == "assistant" and msg.id in attempt.retention.history:
                yield len(block.text), msg, block


async def reduce_observations(attempt, budget, messages):
    """Try the largest whole results first. Keep small results when their references cost more."""
    offloader = attempt.offloader
    retention = attempt.retention
    size = await budget.size(messages)
    if size < attempt.window.trigger:
        return messages
    # Several results can share the one-time cost of opening read_context.
    # Track the best complete request separately from the tentative prefix.
    best = len(retention.refs), len(budget.rows)
    trial_size = None
    for _, msg, block in sorted(candidates(attempt, messages), key=lambda item: item[0], reverse=True):
        mark = len(retention.refs)
        if block.type == "tool_result":
            await offloader.offload_tool_result(attempt.run.session_id, block, reply=msg.id)
        elif size > attempt.window.available:
            offloader.offload_history_block(msg, block)
        row_count = len(budget.rows)
        if len(retention.refs) == mark or not await budget.stage(mark):
            continue
        projected = offloader.project([m for m in messages if m.id not in retention.supplements])
        candidate = await retention.supplement(projected)
        updated = await budget.size(candidate)
        if trial_size is not None and updated >= trial_size:
            budget.rollback(mark, row_count)
            continue
        trial_size = updated
        if updated < size:
            best = len(retention.refs), len(budget.rows)
            budget.new_directory = True
            messages, size = candidate, updated
            if size < attempt.window.trigger:
                break
    budget.rollback(*best)
    return messages


async def compress(agent, attempt, budget):
    messages = budget.base
    current = [m for m in messages if m.id == attempt.input_id]
    if len(current) != 1 or current[0].role != "user" or current[0].get_text_content() != attempt.run.input:
        raise ValueError("Expected the original user input exactly once")
    compression = attempt.compression
    attempt.compression = (None, None)
    window = attempt.window
    if attempt.failure is not None:
        raise attempt.failure
    original = messages
    messages = await attempt.retention.supplement(original)
    try:
        size = await budget.size(messages)
    except MissingHistory:
        size = None
    if size is None or (attempt.protocol and budget.normal and size > window.available):
        # A retained assistant without its exact protocol field cannot be sent.
        # Summarize only authorized prior turns. Never trim the live tool chain.
        parts = list(history_groups(agent.state, messages, attempt.input_id))
        if not parts:
            if size is None:
                raise MissingProtocol()
            return messages
        result = await compress_history(budget, original, messages, float("inf"), parts, 0,
                                        compression, None, whole_turns=True)
        if result is messages:
            raise MissingProtocol()
        return result
    # Keep the best match. Less relevant definitions should not displace
    # useful history or material the user just requested.
    scope = attempt.capabilities
    while size >= window.trigger and scope.drop_optional():
        budget.set_tools(scope.narrow(budget.tools))
        original = attempt.offloader.project(budget.base)
        messages = await attempt.retention.supplement(original)
        size = await budget.size(messages)
    if size >= window.trigger and attempt.offloader.sent:
        original = attempt.offloader.trim_reads(original)
        messages = await attempt.retention.supplement(original)
        size = await budget.size(messages)
    if size < window.trigger:
        return messages

    state = agent.state
    parts = list(history_groups(state, messages, attempt.input_id))
    if not parts:
        return messages

    async def fits_recent(count):
        tokens = await agent.model.request_tokens(rebuild(parts[-count:]), None, None)
        return tokens <= window.recent_tokens

    recent_count = await largest(len(parts), fits_recent)
    # Keeping the entire history after dropping candidates/pages needs no summary selection.
    if recent_count == len(parts) and size <= window.available:
        return messages

    obs = attempt.observation
    step = obs.start_step("compression") if obs is not None else None
    status = "failed"
    try:
        result = await compress_history(budget, original, messages, size, parts, recent_count,
                                        compression, step.step_id if step else None)
        status = "discarded" if result is messages else "success"
        return result
    except asyncio.CancelledError:
        status = "interrupted"
        raise
    finally:
        if step is not None:
            await step.close(status)


async def compress_history(budget, original, messages, size, parts, recent_count, compression, parent_step_id,
                           *, whole_turns=False):
    agent, attempt = budget.agent, budget.attempt
    config, instructions = compression
    state = agent.state
    window = attempt.window
    removed = {part.id for part in parts}
    # SDK prepends its summary before the first context message, after our temporary data.
    insert_at = 2 if attempt.data_json else 1
    first = messages[insert_at]
    if (state.summary and first.role == "user" and first.name == "user"
            and all(first.id != m.id for m in state.context)
            and first.get_text_content() == UserMsg("user", state.summary).get_text_content()):
        removed.add(first.id)
    retention = attempt.retention

    def scoped(part):
        return object_bound(retention.history[part.id]["sources"])

    start = 0
    while size >= window.trigger and start < len(parts):
        boundary = len(parts) - recent_count
        if start >= boundary:
            if size <= window.available:
                break
            # A recent-history preference never prevents reducing an overfull input.
            recent_count = 0
            boundary = len(parts)
        # Never attach an object's permissions to an independent session goal, including prior summaries.
        scope = scoped(parts[start])
        # Stable partition preserves chronology within each scope. replace_history restores SDK message order.
        parts[start:boundary] = sorted(parts[start:boundary], key=lambda part: scoped(part) != scope)
        end = next((i for i in range(start + 1, boundary) if scoped(parts[i]) != scope), boundary)
        previous = [item for item in retention.summaries if object_bound(item["sources"]) == scope]
        retention.pending_summary_sources = [s for item in previous for s in item["sources"]]
        try:
            result = await summarize(agent, attempt, parts[start:end], config or agent.context_config,
                                     instructions, "\n".join(item["text"] for item in previous),
                                     parent_step_id=parent_step_id, whole_turns=whole_turns)
        except StructuredOutputError:
            if attempt.failure is not None:
                raise attempt.failure
            # Discarding a bad summary cannot refund its usage or mask the
            # limit with a later capacity error on the original messages.
            attempt.check_budget()
            # Keep the old groups intact. A reversible move may still make the request fit.
            break
        if result is None:
            if whole_turns:
                raise ContextCapacityExceeded()
            start = end
            continue
        attempt.check_budget()
        summary, remaining, consumed = result
        proposed = [*parts[:start], *remaining, *parts[end:]]
        summaries = [item for item in retention.summaries if object_bound(item["sources"]) != scope]
        summaries.append(dict(text=summary, sources=retention.pending_summary_sources))
        combined = "\n".join(item["text"] for item in summaries)
        candidate = replace_history(original, removed, proposed)
        candidate.insert(insert_at, UserMsg("user", combined))
        candidate = await attempt.retention.supplement(candidate)
        mark = len(retention.refs)
        await attempt.offloader.offload_context(attempt.run.session_id, consumed)
        row_count = len(budget.rows)
        if not await budget.stage(mark):
            start = end
            continue
        try:
            updated = await budget.size(candidate)
        except MissingHistory:
            if not whole_turns or not proposed:
                raise
            updated = float("inf")
        if updated >= size and not whole_turns:
            budget.rollback(mark, row_count)
            start = end
            continue
        budget.new_directory |= len(budget.rows) > row_count
        attempt.check_active()
        parts = proposed
        state.context = replace_history(state.context, removed, parts)
        state.summary = combined
        retention.summaries = summaries
        messages, size = candidate, updated
    return messages
