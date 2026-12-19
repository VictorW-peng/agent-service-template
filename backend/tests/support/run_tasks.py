def active_task(runs, rid, *, required=True):
    """Look up a task on the run's event loop. HTTP waiters may arrive after cleanup."""
    if not required and rid not in runs.active:
        return None
    _, _, task = runs.active[rid]
    return task
