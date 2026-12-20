"""Window management for history rebuilt solely from delivered turns."""


class RebuiltState(dict):
    """In-memory marker for an SDK state whose context is all question/answer pairs."""


async def fit_rebuilt_history(agent, history_size):
    # AgentScope 2.0.12 prepares [system, *context] for a state without a
    # summary. The current input and structured tools are now bound. Count
    # these plus the same business prompt/data as for regular inference.
    model_input = await agent._prepare_model_input()
    messages, tools = model_input["messages"], model_input["tools"]
    # Use the SDK's maximum compression trigger, leaving at least 10% for
    # compression. A lower configured trigger can still summarize this window.
    limit = agent.model.context_size * 0.9
    if await agent.model.count_tokens(messages, tools) <= limit:
        return

    # Find the smallest number of whole turns to drop. Never trim the input
    # or let the SDK try an overlong summary request before truncating.
    low, high = 1, history_size // 2
    while low < high:
        drop = (low + high) // 2
        candidate = [messages[0], *messages[1 + 2 * drop:]]
        if await agent.model.count_tokens(candidate, tools) <= limit:
            high = drop
        else:
            low = drop + 1
    del agent.state.context[:2 * low]
