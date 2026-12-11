"""Upgrade and verify the SDK and application Alembic histories."""

from importlib.metadata import distribution
from pathlib import Path

from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import inspect, text

from .errors import DatabaseStartupError, database_stage
from .schema import events, metadata

MIGRATIONS = Path(__file__).parent / "alembic"
SCHEMAS = ("agentscope", "agent_app")
# Shared by every service and CLI process managing these two schemas in a database.
MIGRATION_LOCK = int.from_bytes(b"AgentDB1", "big")
MISSING_PRIVILEGES = text("""
    SELECT privilege FROM unnest(CAST(:privileges AS text[])) AS required(privilege)
    WHERE NOT has_table_privilege(CAST(:table AS text), privilege)
    UNION ALL
    SELECT 'nextval on id sequence'
    WHERE NOT COALESCE(has_sequence_privilege(pg_get_serial_sequence(:table, 'id'), 'USAGE, UPDATE'), false)
""")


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
               current_setting('server_encoding') AS encoding
    """)
        )
    ).one()
    if row.version < 140000 or row.encoding != "UTF8":
        raise DatabaseStartupError("PostgreSQL server verification requires PostgreSQL 14+ and UTF8")


async def verify(engine):
    async with engine.connect() as conn:
        await check_server(conn)
        for schema in SCHEMAS:
            expected = ScriptDirectory.from_config(migration_config(schema)).get_current_head()
            versions = await conn.scalars(text(f"SELECT version_num FROM {schema}.alembic_version"))
            if versions.all() != [expected]:
                raise DatabaseStartupError(f"PostgreSQL runtime verification: migration version mismatch in {schema}")

        def check_tables(sync):
            inspector = inspect(sync)
            from agentscope.app.storage._sql._tables import _Base

            for schema, tables in (
                ("agentscope", _Base.metadata.tables.values()),
                ("agent_app", metadata.tables.values()),
            ):
                present = set(inspector.get_table_names(schema=schema))
                missing = {table.name for table in tables} - present
                if missing:
                    raise DatabaseStartupError(
                        f"PostgreSQL runtime verification: missing tables in {schema}: {', '.join(sorted(missing))}"
                    )

        await conn.run_sync(check_tables)
        for table in metadata.sorted_tables:
            privileges = ["SELECT", "INSERT", "DELETE"]
            if table is not events:
                privileges.append("UPDATE")
            missing = (await conn.scalars(
                MISSING_PRIVILEGES, {"table": table.fullname, "privileges": privileges}
            )).all()
            if missing:
                raise DatabaseStartupError(
                    f"PostgreSQL runtime verification: {table.fullname} requires {', '.join(missing)}"
                )


async def upgrade(engine):
    async with engine.begin() as conn:
        with database_stage("migration lock"):
            await conn.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": MIGRATION_LOCK})
        await check_server(conn)
        for schema in SCHEMAS:
            with database_stage(f"{schema} migration"):
                exists = await conn.scalar(text("SELECT to_regnamespace(:name) IS NOT NULL"), {"name": schema})
                if not exists:
                    await conn.execute(text(f"CREATE SCHEMA {schema}"))
                await conn.run_sync(upgrade_schema, schema)


def upgrade_schema(connection, schema):
    config = migration_config(schema)
    config.attributes["connection"] = connection
    command.upgrade(config, "head")
