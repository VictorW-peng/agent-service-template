"""Upgrade and verify independent Alembic histories."""

from pathlib import Path

from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import inspect, text

from .declarations import domains as business_domains
from .errors import DatabaseStartupError, database_stage
from .permissions import verify_runtime_privileges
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
    elif domain := next((d for d in business_domains(business) if d.name == schema), None):
        config.set_main_option("version_locations", str(domain.versions.resolve()).replace("%", "%%"))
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
    schemas = (*SCHEMAS, *(d.name for d in business_domains(business)))
    framework = None
    for schema in schemas:
        with database_stage(f"{schema} migration head validation"):
            config = migration_config(schema, sdk, business)
            heads = ScriptDirectory.from_config(config).get_heads()
            if len(heads) != 1:
                raise DatabaseStartupError(f"PostgreSQL {schema} migration requires exactly one head")
        if schema == "agent_app":
            framework = heads[0]
        for domain in business_domains(business):
            if domain.name == schema and domain.requires_framework and framework not in domain.requires_framework:
                raise DatabaseStartupError("Incompatible agent_app revision for business extension")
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
            domains.extend((d.name, d.metadata.tables.values()) for d in business_domains(business))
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


def upgrade_schema(connection, schema, sdk, business=None):
    config = migration_config(schema, sdk, business)
    config.attributes["connection"] = connection
    command.upgrade(config, "head")
