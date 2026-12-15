"""Upgrade and verify independent Alembic histories."""

from pathlib import Path

from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import inspect, text

from .errors import DatabaseStartupError, database_stage
from .permissions import apply_runtime_grants, existing_relation_oids, verify_runtime_privileges
from .schema import metadata

MIGRATIONS = Path(__file__).parent / "alembic"
SCHEMAS = ("agentscope", "agent_app")
# Shared by every service and CLI process managing schemas in a database.
MIGRATION_LOCK = int.from_bytes(b"AgentDB1", "big")


def migration_config(schema, sdk, business=None):
    config = Config()
    config.set_main_option("path_separator", "os")
    config.set_main_option("script_location", str(MIGRATIONS))
    if schema == "agentscope":
        config.set_main_option("version_locations", str(sdk.versions).replace("%", "%%"))
    elif business and schema == business.name:
        config.set_main_option("version_locations", str(business.versions.resolve()).replace("%", "%%"))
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


def histories(sdk, business=None):
    schemas = (*SCHEMAS, business.name) if business else SCHEMAS
    for schema in schemas:
        with database_stage(f"{schema} migration head validation"):
            config = migration_config(schema, sdk, business)
            heads = ScriptDirectory.from_config(config).get_heads()
            if len(heads) != 1:
                raise DatabaseStartupError(f"PostgreSQL {schema} migration requires exactly one head")
        yield schema, heads[0]


async def verify(engine, sdk, business=None):
    async with engine.connect() as conn:
        await check_server(conn)
        for schema, expected in histories(sdk, business):
            with database_stage(f"runtime verification for {schema}.alembic_version"):
                if not await conn.scalar(text("SELECT has_schema_privilege(:schema, 'USAGE')"), {"schema": schema}):
                    raise DatabaseStartupError(f"PostgreSQL runtime verification: {schema} requires USAGE")
                versions = await conn.scalars(text(f"SELECT version_num FROM {schema}.alembic_version"))
                if versions.all() != [expected]:
                    raise DatabaseStartupError(
                        f"PostgreSQL runtime verification: {schema}.alembic_version must match {expected}"
                    )

        def check_tables(sync):
            inspector = inspect(sync)

            domains = [
                ("agentscope", sdk.metadata.tables.values()),
                ("agent_app", metadata.tables.values()),
            ]
            if business:
                domains.append((business.name, business.metadata.tables.values()))
            for schema, tables in domains:
                with database_stage(f"runtime verification for {schema} tables"):
                    present = set(inspector.get_table_names(schema=schema))
                missing = {table.name for table in tables} - present
                if missing:
                    raise DatabaseStartupError(
                        f"PostgreSQL runtime verification: missing tables in {schema}: {', '.join(sorted(missing))}"
                    )

        await conn.run_sync(check_tables)
        await verify_runtime_privileges(conn, business)


async def upgrade(engine, sdk, *, runtime_role=None, business=None):
    async with engine.begin() as conn:
        with database_stage("migration lock"):
            await conn.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": MIGRATION_LOCK})
        await check_server(conn)
        plans = list(histories(sdk, business))
        if business:
            with database_stage(f"{business.name} migration schema preflight"):
                ready = await conn.scalar(text("""
                    SELECT has_schema_privilege(oid, 'USAGE') AND has_schema_privilege(oid, 'CREATE')
                    FROM pg_namespace WHERE nspname = :schema
                """), {"schema": business.name})
                if not ready:
                    raise DatabaseStartupError(
                        f"PostgreSQL migration requires pre-created schema {business.name} with USAGE and CREATE"
                    )
        existing = None
        if runtime_role is not None:
            with database_stage("migration role identity"):
                if await conn.scalar(text("SELECT current_user")) != runtime_role:
                    existing = await existing_relation_oids(conn, business)
        for schema, head in plans:
            with database_stage(f"{schema} migration to {head}"):
                if schema in SCHEMAS and not await conn.scalar(
                    text("SELECT to_regnamespace(:name) IS NOT NULL"), {"name": schema}
                ):
                    await conn.execute(text(f"CREATE SCHEMA {schema}"))
                await conn.run_sync(upgrade_schema, schema, sdk, business)
        if existing is not None:
            await apply_runtime_grants(conn, runtime_role, existing, sdk.metadata, business)


def upgrade_schema(connection, schema, sdk, business=None):
    config = migration_config(schema, sdk, business)
    config.attributes["connection"] = connection
    command.upgrade(config, "head")
