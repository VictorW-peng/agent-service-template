"""Database factory for isolated HTTP and process-level integration tests."""
from contextlib import asynccontextmanager
from pathlib import Path

from sqlalchemy import event
from sqlalchemy.ext.asyncio import create_async_engine

from app.framework.agentscope.schema import sdk_schema
from app.framework.db.schema import metadata


def sqlite_database(path, *, single_connection=False):
    url = "sqlite+aiosqlite:///" + Path(path).resolve().as_posix()

    @asynccontextmanager
    async def database():
        pool = dict(pool_size=1, max_overflow=0) if single_connection else {}
        engine = create_async_engine(url, execution_options={"schema_translate_map": {"agent_app": None}}, **pool)

        @event.listens_for(engine.sync_engine, "connect")
        def configure(connection, _):
            connection.execute("PRAGMA journal_mode=WAL")

        try:
            async with engine.begin() as conn:
                # SQLite's legacy transaction mode otherwise commits each DDL statement.
                await conn.exec_driver_sql("BEGIN IMMEDIATE")
                await conn.run_sync(metadata.create_all)
                await conn.run_sync(sdk_schema().metadata.create_all)
            yield engine, url
        finally:
            await engine.dispose()

    return database
