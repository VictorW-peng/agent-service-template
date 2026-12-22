"""Database operations on already authorized run measurements and restricted audits."""

from contextlib import asynccontextmanager
from dataclasses import fields

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql, sqlite

from .schema import active, audits, observations, runs, steps
from ..runtime.contracts import AuditFields, ToolOutcome


@asynccontextmanager
async def optional_transaction(engine):
    async with engine.connect() as conn:
        # SQLite's background thread cannot interrupt a blocking lock wait.
        # Cap it for both BEGIN and COMMIT without changing mandatory writes.
        previous = None
        try:
            async with conn.begin():
                if conn.dialect.name == "sqlite":
                    previous = (await conn.exec_driver_sql("PRAGMA busy_timeout")).scalar_one()
                    await conn.exec_driver_sql("PRAGMA busy_timeout=100")
                yield conn
        finally:
            if previous is not None and not conn.invalidated:
                await conn.exec_driver_sql(f"PRAGMA busy_timeout={previous}")


async def save_revision(conn, table, keys, values):
    dialect = sqlite if conn.dialect.name == "sqlite" else postgresql
    insert = dialect.insert(table).values(**values)
    changes = {name: insert.excluded[name] for name in values if name not in keys}
    await conn.execute(insert.on_conflict_do_update(
        index_elements=keys,
        set_=dict(changes, updated_at=sa.func.now()),
        where=sa.and_(table.c.revision < insert.excluded.revision, table.c.finished_at.is_(None)),
    ))


async def save(conn, audit, run, snapshot, step):
    keys = dict(audit, session_id=run["session_id"], run_id=run["id"])
    await save_revision(conn, observations, ("run_id",), vars(snapshot) | keys)
    # A stale summary may still carry this step's newest revision.
    if step is not None:
        await save_revision(conn, steps, ("run_id", "step_id"), vars(step) | keys)


async def recover(conn, app_id):
    # Only repair measurements of terminal runs. Never estimate elapsed time.
    terminal = sa.and_(runs.c.created_by == app_id, ~active, runs.c.finished_at.is_not(None))
    unfinished = sa.select(steps.c.run_id).where(
        steps.c.created_by == app_id, steps.c.finished_at.is_(None),
    )
    c = observations.c
    await conn.execute(observations.update().where(
        terminal, c.created_by == app_id, c.run_id == runs.c.id,
        sa.or_(c.finished_at.is_(None), c.run_id.in_(unfinished)),
    ).values(details_complete=False, finished_at=sa.func.coalesce(c.finished_at, runs.c.finished_at),
             updated_at=sa.func.now()))
    c = steps.c
    await conn.execute(steps.update().where(
        terminal, c.created_by == app_id, c.run_id == runs.c.id, c.finished_at.is_(None),
    ).values(status="interrupted", finished_at=runs.c.finished_at, updated_at=sa.func.now()))


async def insert_audit(conn, audit, owner, record):
    values = vars(record).copy()
    values["run_no"] = values.pop("run_id")
    del values["session_id"]
    await conn.execute(audits.insert().values(**audit, **owner, **values))


async def settle_audit(conn, app_id, owner, record):
    c = audits.c
    match = sa.and_(
        c.created_by == app_id, c.agent_id == record.agent_id,
        c.owner_kind == owner["owner_kind"], c.owner_id == owner["owner_id"],
        c.run_no == record.run_id, c.invocation_id == record.invocation_id,
    )
    # The conversation may have been purged. Only the original owner
    # can settle a pending record. Preserve identifiers from prepare.
    changes = {f.name: getattr(record, f.name) for f in fields(ToolOutcome)}
    for field in fields(AuditFields):
        changes[field.name] = sa.func.coalesce(c[field.name], getattr(record, field.name))
    result = await conn.execute(audits.update().where(match, c.outcome == "pending")
                                .values(**changes, updated_at=sa.func.now()))
    if result.rowcount:
        return True
    return await conn.scalar(sa.select(c.id).where(match)) is not None
