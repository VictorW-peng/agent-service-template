"""Window management for history rebuilt solely from delivered turns."""


class RebuiltState(dict):
    """In-memory marker for an SDK state whose context is all question/answer pairs."""


async def fit_rebuilt_history(agent, history_size, available, budget):
    # Rebuilt turns have no summary. Preserve injected data and hints and
    # measure the same post-middleware definitions used by the actual call.
    def candidate(drop):
        removed = {m.id for m in agent.state.context[:2 * drop]}
        return [m for m in budget.base if m.id not in removed]
    # Keep at least 10% for compression and honor the configured output reserve.
    limit = min(agent.model.context_size * 0.9, available)
    if await budget.size(budget.base) <= limit:
        return

    # Find the smallest number of whole turns to drop. Never trim the input
    # or let the SDK try an overlong summary request before truncating.
    low, high = 1, history_size // 2
    while low < high:
        drop = (low + high) // 2
        if await budget.size(candidate(drop)) <= limit:
            high = drop
        else:
            low = drop + 1
    budget.base = candidate(low)
    del agent.state.context[:2 * low]
