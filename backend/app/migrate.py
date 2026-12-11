"""Run both Alembic histories with the migration role: python -m app.migrate."""

import asyncio
import os
from importlib.metadata import distribution
from pathlib import Path

from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import inspect, text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import create_async_engine

MIGRATIONS = Path(__file__).parent / "migrations"


def create_engine(url):
    parsed = make_url(url)
    if parsed.drivername != "postgresql+asyncpg":
        raise ValueError("POSTGRESQL_DATABASE_URL requires postgresql+asyncpg")
    tls = parsed.query.get("ssl", parsed.query.get("sslmode", "require"))
    if tls not in ("require", "verify-ca", "verify-full"):
        raise ValueError("PostgreSQL requires an encrypted connection")
    parsed = parsed.difference_update_query(["ssl", "sslmode"])
    return create_async_engine(
        parsed,
        hide_parameters=True,
        connect_args={
            "ssl": tls,
            "server_settings": {"search_path": "agentscope", "timezone": "Asia/Shanghai"},
        },
    )


def migration_config(schema):
    config = Config()
    config.set_main_option("path_separator", "os")
    config.set_main_option("script_location", str(MIGRATIONS))
    if schema == "agentscope":
        package = distribution("agentscope")
        versions = package.locate_file("agentscope/app/storage/_sql/_alembic/versions")
        config.set_main_option("version_locations", str(versions))
    elif schema != "agent_app":
        raise ValueError("Unknown schema")
    config.attributes["schema"] = schema
    return config


async def check_server(conn):
    row = (
        await conn.execute(
            text("""
        SELECT current_setting('server_version_num')::int AS version,
               current_setting('server_encoding') AS encoding,
               (SELECT ssl FROM pg_stat_ssl WHERE pid=pg_backend_pid()) AS tls
    """)
        )
    ).one()
    if row.version < 140000 or row.encoding != "UTF8" or not row.tls:
        raise RuntimeError("PostgreSQL 14+, UTF8 and TLS are required")


async def verify(engine):
    async with engine.connect() as conn:
        await check_server(conn)
        for schema in ("agentscope", "agent_app"):
            expected = ScriptDirectory.from_config(migration_config(schema)).get_current_head()
            actual = await conn.scalar(text(f"SELECT version_num FROM {schema}.alembic_version"))
            if actual != expected:
                raise RuntimeError(f"Migration version mismatch in {schema}")

        def check_tables(sync):
            inspector = inspect(sync)
            from agentscope.app.storage._sql._tables import _Base
            from .schema_v1 import metadata

            for schema, tables in (
                ("agentscope", _Base.metadata.tables.values()),
                ("agent_app", metadata.tables.values()),
            ):
                present = set(inspector.get_table_names(schema=schema))
                missing = {table.name for table in tables} - present
                if missing:
                    raise RuntimeError(f"Missing tables in {schema}: {', '.join(sorted(missing))}")

        await conn.run_sync(check_tables)


async def upgrade(engine):
    async with engine.begin() as conn:
        await check_server(conn)
        for schema in ("agentscope", "agent_app"):
            exists = await conn.scalar(text("SELECT to_regnamespace(:name) IS NOT NULL"), {"name": schema})
            if not exists:
                await conn.execute(text(f"CREATE SCHEMA {schema}"))
        for schema in ("agentscope", "agent_app"):
            config = migration_config(schema)

            def run(sync):
                config.attributes["connection"] = sync
                command.upgrade(config, "head")

            await conn.run_sync(run)
    await verify(engine)


async def main():
    from dotenv import load_dotenv

    load_dotenv(Path(__file__).resolve().parents[2] / ".env")
    engine = create_engine(os.environ["POSTGRESQL_DATABASE_URL"])
    try:
        await upgrade(engine)
    finally:
        await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
