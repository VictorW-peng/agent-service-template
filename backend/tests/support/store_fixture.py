from sqlalchemy.ext.asyncio import create_async_engine

from app.framework.db.schema import metadata


async def make_store_engine(url="sqlite+aiosqlite://"):
    engine = create_async_engine(url, execution_options={"schema_translate_map": {"agent_app": None}})
    async with engine.begin() as conn:
        await conn.run_sync(metadata.create_all)
    return engine


def development_store(store):
    from app.framework.runtime.access import Access

    return store.for_owner(Access.development(store.app_id).owner)


def instrument_development_runs(manager):
    """Reuse one port for fault injection, checking each request's owner."""
    from app.framework.runtime.access import Access

    access = Access.development(manager.store.app_id)
    runs = manager.for_access(access)

    def for_owner(owner):
        assert owner == access.owner
        return runs.store

    manager.store.for_owner = for_owner
    return runs
