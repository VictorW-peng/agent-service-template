"""Database factory for isolated HTTP and process-level integration tests."""
from contextlib import asynccontextmanager
from pathlib import Path

from agentscope.app.storage import AsyncSQLAlchemyStorage
from sqlalchemy import event
from sqlalchemy.ext.asyncio import create_async_engine

from app.framework.db.schema import metadata


def sqlite_database(path):
    url = "sqlite+aiosqlite:///" + Path(path).resolve().as_posix()

    @asynccontextmanager
    async def database():
        engine = create_async_engine(url, execution_options={"schema_translate_map": {"agent_app": None}})
        @event.listens_for(engine.sync_engine, "connect")
        def configure(connection, _):
            connection.execute("PRAGMA journal_mode=WAL")
        try:
            async with engine.begin() as conn:
                await conn.run_sync(metadata.create_all)
            async with AsyncSQLAlchemyStorage(url, engine=engine):
                pass
            yield engine, url
        finally:
            await engine.dispose()

    return database
