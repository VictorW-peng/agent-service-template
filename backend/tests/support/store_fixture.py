from pathlib import Path
from tempfile import TemporaryDirectory

from sqlalchemy.engine import URL
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import AsyncAdaptedQueuePool

from app.framework.db.schema import metadata


async def make_store_engine(url="sqlite+aiosqlite://"):
    # In-memory SQLite needs a single connection. Queue overlapping
    # transactions instead of lending that connection to two tasks at once.
    pool = dict(poolclass=AsyncAdaptedQueuePool, pool_size=1, max_overflow=0) if url == "sqlite+aiosqlite://" else {}
    engine = create_async_engine(url, execution_options={"schema_translate_map": {"agent_app": None}}, **pool)
    async with engine.begin() as conn:
        await conn.run_sync(metadata.create_all)
    return engine


async def make_shutdown_engine(case):
    # Cancelling an in-flight write can invalidate the connection. Recovery
    # must see the same database when the pool opens its replacement.
    directory = case.enterContext(TemporaryDirectory())
    url = URL.create("sqlite+aiosqlite", database=str(Path(directory) / "shutdown.db"))
    engine = await make_store_engine(url)
    case.addAsyncCleanup(engine.dispose)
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
