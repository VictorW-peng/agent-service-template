def active_task(runs, rid, *, required=True):
    """Look up a task on the run's event loop. HTTP waiters may arrive after cleanup."""
    if not required and rid not in runs.active:
        return None
    _, _, task, _ = runs.active[rid]
    return task


def development_runs(store, executor, reader, **options):
    """Bind a single runtime test's storage port to its explicit development identity."""
    from unittest.mock import Mock

    from app.framework.runtime.access import Access
    from app.framework.runtime.contracts import ApplicationStore
    from app.framework.runtime.runs import Runs

    app = Mock(spec=ApplicationStore)
    app.for_owner.return_value = store
    return Runs(app, executor, reader, **options).for_access(Access.development("test"))
