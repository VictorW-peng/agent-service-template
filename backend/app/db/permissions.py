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
RESTRICTED_WRITES = {
    "agentscope.alembic_version": ("INSERT", "UPDATE", "DELETE"),
    "agent_app.alembic_version": ("INSERT", "UPDATE", "DELETE"),
    events.fullname: ("UPDATE",),
}
EFFECTIVE_WRITES = text("""
    SELECT privilege FROM unnest(CAST(:privileges AS text[])) AS restricted(privilege)
    WHERE has_table_privilege(CAST(:role AS name), CAST(:table AS text), privilege)
       OR CASE WHEN privilege IN ('INSERT', 'UPDATE')
               THEN has_any_column_privilege(CAST(:role AS name), CAST(:table AS text), privilege)
               ELSE false END
""")


async def restrict_runtime_writes(conn, runtime_role):
    quoted_role = conn.dialect.identifier_preparer.quote_identifier(runtime_role)
    for table, privileges in RESTRICTED_WRITES.items():
        with database_stage(f"migration role grants on {table}"):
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
