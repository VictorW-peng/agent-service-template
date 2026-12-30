"""PostgreSQL privileges used by the template and its enabled SDK operations."""

from sqlalchemy import text

from .declarations import CRUD, domains
from .errors import DatabaseStartupError, database_stage
from .schema import (
    audits,
    confirmation_audits,
    confirmations,
    events,
    fragments,
    thinking_parts,
    thinking_segments,
    mcp_confirmation_jtis,
    observations,
    runs,
    sessions,
    steps,
    writes,
)

# SDK credential and agent initialization uses upserts. Chat also deletes sessions and their messages.
UPSERT = ("SELECT", "INSERT", "UPDATE")

REQUIRED_TABLE_PRIVILEGES = {
    "agentscope.agents": UPSERT,
    "agentscope.credentials": UPSERT,
    "agentscope.sessions": CRUD,
    "agentscope.messages": CRUD,
    sessions.fullname: CRUD,
    runs.fullname: CRUD,
    observations.fullname: CRUD,
    steps.fullname: CRUD,
    audits.fullname: UPSERT,
    confirmations.fullname: CRUD,
    writes.fullname: CRUD,
    confirmation_audits.fullname: UPSERT,
    thinking_segments.fullname: CRUD,
    thinking_parts.fullname: ("SELECT", "INSERT", "DELETE"),
    fragments.fullname: ("SELECT", "INSERT", "DELETE"),
    events.fullname: ("SELECT", "INSERT", "DELETE"),
    mcp_confirmation_jtis.fullname: ("SELECT", "INSERT", "DELETE"),
}


def required_table_privileges(conn, business):
    yield from REQUIRED_TABLE_PRIVILEGES.items()
    for domain in domains(business):
        formatter = conn.dialect.identifier_preparer
        for table in domain.metadata.tables.values():
            grant = domain.grants.get(table.name)
            if grant and grant.privileges:
                yield formatter.format_table(table), grant.privileges


def sequence_columns(business):
    for table in (sessions, runs, events, thinking_parts, thinking_segments, fragments, observations, steps, audits, confirmations, writes, confirmation_audits):
        yield table.fullname, "id"
    for domain in domains(business):
        for table, grant in domain.grants.items():
            for column in grant.sequences:
                yield f"{domain.name}.{table}", column


async def verify_runtime_privileges(conn, business=None):
    for table, privileges in required_table_privileges(conn, business):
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
