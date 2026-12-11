from sqlalchemy.ext.asyncio import create_async_engine

from app.schema_v1 import metadata


async def make_store_engine(url="sqlite+aiosqlite://"):
    engine = create_async_engine(url, execution_options={"schema_translate_map": {"agent_app": None}})
    async with engine.begin() as conn:
        await conn.run_sync(metadata.create_all)
    return engine
