"""PostgreSQL privileges used by the template and its enabled SDK operations."""

from sqlalchemy import text

from .business import CRUD, TableGrant
from .errors import DatabaseStartupError, database_stage
from .schema import events, runs, sessions

# SDK credential and agent initialization uses upserts. Chat also deletes sessions and their messages.
UPSERT = ("SELECT", "INSERT", "UPDATE")

REQUIRED_TABLE_PRIVILEGES = {
    "agentscope.agents": UPSERT,
    "agentscope.credentials": UPSERT,
    "agentscope.sessions": CRUD,
    "agentscope.messages": CRUD,
    sessions.fullname: CRUD,
    runs.fullname: CRUD,
    events.fullname: ("SELECT", "INSERT", "DELETE"),
}
MANAGED_GRANTS = {
    "agentscope.alembic_version": ("SELECT",),
    "agent_app.alembic_version": ("SELECT",),
    **REQUIRED_TABLE_PRIVILEGES,
}
EFFECTIVE_WRITES = text("""
    SELECT privilege FROM unnest(CAST(:privileges AS text[])) AS restricted(privilege)
    WHERE has_table_privilege(CAST(:role AS name), CAST(:table AS text), privilege)
       OR CASE WHEN privilege IN ('SELECT', 'INSERT', 'UPDATE')
               THEN has_any_column_privilege(CAST(:role AS name), CAST(:table AS text), privilege)
               ELSE false END
""")


def managed_tables(conn, business):
    tables = dict(MANAGED_GRANTS)
    if business:
        formatter = conn.dialect.identifier_preparer
        tables[f"{formatter.quote_schema(business.name)}.alembic_version"] = ("SELECT",)
        for table in business.metadata.tables.values():
            grant = business.grants.get(table.name, TableGrant(()))
            tables[formatter.format_table(table)] = tuple(p for p in CRUD if p in grant.privileges)
    return tables


def sequence_columns(business):
    for table in (sessions, runs, events):
        yield table.fullname, "id"
    if business:
        for table, grant in business.grants.items():
            for column in grant.sequences:
                yield f"{business.name}.{table}", column


async def existing_relation_oids(conn, business=None):
    # Pre-migration names may be absent from the new metadata. OIDs survive renames.
    schemas = ["agentscope", "agent_app"]
    if business:
        schemas.append(business.name)
    return set(await conn.scalars(text("""
        SELECT c.oid FROM pg_class c JOIN pg_namespace n ON c.relnamespace = n.oid
        WHERE n.nspname = ANY(CAST(:schemas AS text[]))
    """), {"schemas": schemas}))


async def grant_if_new(conn, existing, kind, name, privileges, quoted_role):
    oid = await conn.scalar(text("SELECT CAST(to_regclass(:name) AS oid)"), {"name": name})
    if oid is not None and oid not in existing:
        await conn.exec_driver_sql(f"GRANT {privileges} ON {kind} {name} TO {quoted_role}")


async def apply_runtime_grants(conn, runtime_role, existing, business=None):
    from agentscope.app.storage._sql._tables import _Base

    quoted_role = conn.dialect.identifier_preparer.quote_identifier(runtime_role)
    tables = managed_tables(conn, business)
    for sdk_table in _Base.metadata.tables.values():
        tables.setdefault(f"agentscope.{sdk_table.name}", ())
    for table, allowed in tables.items():
        with database_stage(f"migration role grants on {table}"):
            # Only provision objects created in this migration. Respect later DBA revocations.
            if allowed:
                await grant_if_new(conn, existing, "TABLE", table, ", ".join(allowed), quoted_role)
            privileges = [privilege for privilege in CRUD if privilege not in allowed]
            if not privileges:
                continue
            params = {"role": runtime_role, "table": table, "privileges": privileges}
            excess = (await conn.scalars(EFFECTIVE_WRITES, params)).all()
            if excess:
                await conn.exec_driver_sql(f"REVOKE {', '.join(excess)} ON TABLE {table} FROM {quoted_role}")
                remaining = (await conn.scalars(EFFECTIVE_WRITES, params)).all()
                if remaining:
                    raise DatabaseStartupError(
                        f"PostgreSQL migration: {table} still grants {', '.join(remaining)}. "
                        "Ask the database administrator to review role memberships, ownership and PUBLIC grants"
                    )

    for table, column in sequence_columns(business):
        with database_stage(f"migration role grants on {table}.{column} sequence"):
            sequence = await conn.scalar(text("SELECT pg_get_serial_sequence(:table, :column)"),
                                         {"table": table, "column": column})
            if sequence:
                await grant_if_new(conn, existing, "SEQUENCE", sequence, "USAGE", quoted_role)


async def verify_runtime_privileges(conn, business=None):
    for table, privileges in managed_tables(conn, business).items():
        if not privileges or table.endswith(".alembic_version"):
            continue  # Reading each version already checks SELECT.
        with database_stage(f"runtime verification for {table}"):
            missing = (await conn.scalars(text("""
                SELECT privilege FROM unnest(CAST(:privileges AS text[])) AS required(privilege)
                WHERE NOT has_table_privilege(CAST(:table AS text), privilege)
            """), {"table": table, "privileges": privileges})).all()
            if missing:
                raise DatabaseStartupError(
                    f"PostgreSQL runtime verification: {table} requires {', '.join(missing)}"
                )

    for table, column in sequence_columns(business):
        with database_stage(f"runtime verification for {table}.{column} sequence"):
            if not await conn.scalar(text("""
                SELECT has_sequence_privilege(pg_get_serial_sequence(:table, :column), 'USAGE, UPDATE')
            """), {"table": table, "column": column}):
                raise DatabaseStartupError(
                    f"PostgreSQL runtime verification: nextval required on {table}.{column} sequence"
                )
