"""PostgreSQL privileges used by the template and its enabled SDK operations."""

from sqlalchemy import text

from .errors import DatabaseStartupError, database_stage
from .schema import events, runs, sessions

# SDK credential and agent initialization uses upserts. Chat also deletes sessions and their messages.
UPSERT = ("SELECT", "INSERT", "UPDATE")
CRUD = (*UPSERT, "DELETE")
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


async def existing_managed_tables(conn):
    return set(await conn.scalars(text("""
        SELECT tbl FROM unnest(CAST(:tables AS text[])) AS managed(tbl)
        WHERE to_regclass(tbl) IS NOT NULL
    """), {"tables": list(MANAGED_GRANTS)}))


async def apply_runtime_grants(conn, runtime_role, existing):
    from agentscope.app.storage._sql._tables import _Base

    quoted_role = conn.dialect.identifier_preparer.quote_identifier(runtime_role)
    tables = dict(MANAGED_GRANTS)
    for sdk_table in _Base.metadata.tables.values():
        tables.setdefault(f"agentscope.{sdk_table.name}", ())
    for table, allowed in tables.items():
        with database_stage(f"migration role grants on {table}"):
            # Only provision objects created in this migration. Respect later DBA revocations.
            if allowed and table not in existing:
                await conn.exec_driver_sql(f"GRANT {', '.join(allowed)} ON TABLE {table} TO {quoted_role}")
                if table in (sessions.fullname, runs.fullname, events.fullname):
                    sequence = await conn.scalar(text("SELECT pg_get_serial_sequence(:table, 'id')"), {"table": table})
                    await conn.exec_driver_sql(f"GRANT USAGE ON SEQUENCE {sequence} TO {quoted_role}")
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


async def verify_runtime_privileges(conn):
    for table, privileges in REQUIRED_TABLE_PRIVILEGES.items():
        with database_stage(f"runtime verification for {table}"):
            missing = (await conn.scalars(text("""
                SELECT privilege FROM unnest(CAST(:privileges AS text[])) AS required(privilege)
                WHERE NOT has_table_privilege(CAST(:table AS text), privilege)
            """), {"table": table, "privileges": privileges})).all()
            if missing:
                raise DatabaseStartupError(
                    f"PostgreSQL runtime verification: {table} requires {', '.join(missing)}"
                )

    with database_stage("runtime verification for agent_app sequences"):
        missing = (await conn.scalars(text("""
            SELECT tbl FROM unnest(CAST(:tables AS text[])) AS required(tbl)
            WHERE NOT COALESCE(has_sequence_privilege(pg_get_serial_sequence(tbl, 'id'), 'USAGE, UPDATE'), false)
        """), {"tables": [table.fullname for table in (sessions, runs, events)]})).all()
        if missing:
            raise DatabaseStartupError(
                f"PostgreSQL runtime verification: nextval on id sequence required for {', '.join(missing)}"
            )
