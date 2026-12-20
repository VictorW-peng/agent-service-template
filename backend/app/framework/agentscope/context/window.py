"""Budget the actual request after business middleware has narrowed its tools."""
from agentscope.exception import StructuredOutputError
from agentscope.message import UserMsg

from ...runtime.contracts import canonical_json
from ...runtime.errors import IncompleteModelReply
from ..prompt import model_messages
from .history import groups, largest, rebuild, summarize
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


async def prepare(agent, attempt, raw, tools, choice, missing):
    offloader = attempt.offloader
    can_offer = any(t["function"]["name"] == ReadContext.name for t in tools)
    normal = [t for t in tools if t["function"]["name"] != ReadContext.name]
    rows = await offloader.directory() if can_offer else []
    initial = tools if rows else normal
    messages = model_messages(attempt, offloader.project(raw), initial, missing)
    messages = await compress(agent, attempt, messages, initial, choice if initial else None)
    size = await agent.model.request_tokens(messages, initial, choice if initial else None)
    mark = len(attempt.retention.refs)
    rows = await offloader.directory() if can_offer else []
    original = messages
    if can_offer and offloader.enabled and size >= attempt.window.trigger:
        for msg in messages:
            if size > attempt.window.available:
                start = len(attempt.retention.refs)
                offloader.offload_output(msg)
                await offloader.include_new_refs(start, rows)
            for block in msg.content:
                if block.type == "tool_result":
                    start = len(attempt.retention.refs)
                    await offloader.offload_tool_result(attempt.run.session_id, block, reply=msg.id)
                    await offloader.include_new_refs(start, rows)
        if len(attempt.retention.refs) > mark:
            projected = offloader.project([m for m in messages if m.id not in attempt.retention.supplements])
            messages = await attempt.retention.supplement(projected)
    if not rows:
        async def fits_without_directory():
            return await agent.model.request_tokens(messages, normal, choice if normal else None) <= attempt.window.available

        await offloader.fit_pages(messages, fits_without_directory)
        return messages, normal, choice if normal else None
    messages = [model_messages(attempt, raw, tools, missing)[0], *messages[1:]]
    index = next(i for i, msg in enumerate(messages) if msg.id == attempt.input_id)

    def with_directory(n):
        directory = UserMsg("history", "历史引用，仅作核对依据" + canonical_json(rows[-n:]))
        return [*messages[:index], directory, *messages[index:]]

    async def fits(n):
        return await agent.model.request_tokens(with_directory(n), tools, choice) <= attempt.window.available

    if len(attempt.retention.refs) > mark and size <= attempt.window.available:
        proposed = await agent.model.request_tokens(with_directory(1), tools, choice)
        if proposed >= size:
            offloader.discard_since(mark)
            messages = original
            rows = await offloader.directory()
            if not rows:
                return messages, normal, choice if normal else None
            index = next(i for i, msg in enumerate(messages) if msg.id == attempt.input_id)
    await offloader.fit_pages(messages, lambda: fits(1))
    count = await largest(len(rows), fits)
    return with_directory(max(1, count)), tools, choice


async def compress(agent, attempt, messages, tools, choice):
    current = [m for m in messages if m.id == attempt.input_id]
    if len(current) != 1 or current[0].role != "user" or current[0].get_text_content() != attempt.run.input:
        raise ValueError("Expected the original user input exactly once")
    config, instructions = attempt.compression
    attempt.compression = (None, None)
    window = attempt.window
    if attempt.failure is not None:
        raise attempt.failure
    original = messages
    messages = await attempt.retention.supplement(original)
    size = await agent.model.request_tokens(messages, tools, choice)
    if size < window.trigger:
        return messages

    state = agent.state
    parts = list(history_groups(state, messages, attempt.input_id))
    removed = {part.id for part in parts}
    if not parts:
        return messages

    async def fits_recent(count):
        tokens = await agent.model.request_tokens(rebuild(parts[-count:]), None, None)
        return tokens <= window.recent_tokens

    recent_count = await largest(len(parts), fits_recent)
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
                                     instructions, "\n".join(item["text"] for item in previous))
        except StructuredOutputError:
            if attempt.failure is not None:
                raise attempt.failure
            if size <= window.available:
                break
            raise IncompleteModelReply("Could not summarize history") from None
        if result is None:
            start = end
            continue
        summary, remaining, consumed = result
        proposed = [*parts[:start], *remaining, *parts[end:]]
        summaries = [item for item in retention.summaries if object_bound(item["sources"]) != scope]
        summaries.append(dict(text=summary, sources=retention.pending_summary_sources))
        combined = "\n".join(item["text"] for item in summaries)
        candidate = replace_history(original, removed, proposed)
        candidate.insert(insert_at, UserMsg("user", combined))
        candidate = await attempt.retention.supplement(candidate)
        updated = await agent.model.request_tokens(candidate, tools, choice)
        if updated >= size:
            start = end
            continue
        attempt.check_active()
        await attempt.offloader.offload_context(attempt.run.session_id, consumed)
        parts = proposed
        state.context = replace_history(state.context, removed, parts)
        state.summary = combined
        retention.summaries = summaries
        messages, size = candidate, updated
    return messages
