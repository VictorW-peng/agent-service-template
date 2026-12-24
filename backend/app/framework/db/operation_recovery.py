"""Close outstanding dispatch reservations during startup maintenance."""

import sqlalchemy as sa

from . import operations
from .schema import active, audits, runs, sessions


async def recover(conn, app_id):
    c = audits.c
    terminal = sa.select(runs.c.id).join_from(runs, sessions, runs.c.session_id == sessions.c.id).where(
        runs.c.created_by == app_id, runs.c.run_no == c.run_no, ~active, runs.c.finished_at.is_not(None),
        sessions.c.created_by == app_id, sessions.c.owner_kind == c.owner_kind, sessions.c.owner_id == c.owner_id,
    ).exists()
    # Purge removes only finished runs. While the globally unique run still
    # exists, require the full terminal and owner match above.
    purged = ~sa.select(runs.c.id).where(runs.c.run_no == c.run_no).exists()
    # Legacy audits and direct reads never required a durable dispatch reservation.
    pending = audits.update().where(
        c.created_by == app_id, c.agent_id == app_id, c.outcome == "pending", terminal | purged,
        sa.or_(c.effect == "write", c.confirmation_mode == "confirm"),
    ).values(reason="interrupted", updated_at=sa.func.now())
    await conn.execute(pending.where(c.dispatch_reserved_at.is_(None)).values(
        dispatch="not_sent", outcome="not_executed"))
    # A reservation proves neither delivery nor the outcome. Settle only the
    # invocations claimed here, in the same transaction as their audit rows.
    armed = pending.where(c.dispatch_reserved_at.is_not(None)).values(
        dispatch="uncertain", outcome="unknown").returning(audits)
    for row in await conn.execute(armed):
        await operations.settle(conn, app_id, row, row)
