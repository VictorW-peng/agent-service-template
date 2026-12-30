"""Require two pinned sessions to see and release each other's random locks."""
import secrets
from contextlib import asynccontextmanager
from functools import partial

from sqlalchemy import text

from .catalog import require
from .migrations import MIGRATION_LOCK

check_session = partial(require, code="target")
DATABASE_LOCK = 1095782476


async def _visible(conn, row, key):
    return await conn.scalar(text("""
        SELECT EXISTS(SELECT FROM pg_catalog.pg_locks
        WHERE locktype='advisory' AND database::bigint=:database AND pid=:pid
          AND classid::bigint=:high AND objid::bigint=:low AND objsubid=1
          AND mode='ExclusiveLock' AND granted)
    """), dict(database=row.database_oid, pid=row.pid, high=key >> 32, low=key & 0xffffffff))


async def same_database(writer, reader, left, right):
    check_session(left.pid != right.pid and left.database_oid == right.database_oid and
                  left.database_name == right.database_name, "Different database sessions required")
    first, second = (secrets.randbelow(2**63 - 1) + 1 for _ in range(2))
    check_session(len({first, second, MIGRATION_LOCK}) == 3, "Lock challenge collision")
    held = []
    try:
        for connection, key in ((writer, first), (reader, second)):
            check_session(await connection.scalar(text("SELECT pg_try_advisory_lock(CAST(:key AS bigint))"),
                                                  {"key": key}), "Lock challenge unavailable")
            held.append((connection, key))
        check_session(await _visible(reader, left, first) and await _visible(writer, right, second),
                      "Sessions do not share the same database")
    finally:
        for connection, key in held:
            check_session(await connection.scalar(text("SELECT pg_advisory_unlock(CAST(:key AS bigint))"),
                                                  {"key": key}), "Lock challenge lost")
    check_session(not await _visible(reader, left, first) and not await _visible(writer, right, second),
                  "Unreleased lock challenge")


async def pin(conn, server, *, locked=False):
    check_session(await conn.scalar(text("SELECT pg_backend_pid()")) == server.pid, "Physical connection changed")
    if locked:
        check_session(await conn.scalar(text("""
            SELECT EXISTS (SELECT FROM pg_locks WHERE locktype='advisory' AND pid=pg_backend_pid()
            AND database::bigint=:db AND classid::bigint=:key AND objid=1 AND objsubid=2
            AND mode='ExclusiveLock' AND granted)
        """), {"db": server.database_oid, "key": DATABASE_LOCK}), "Database lock lost")


async def admin_lock(conn):
    await conn.execute(text("SET LOCAL lock_timeout='10s'"))
    for slot in (1, 2):
        await conn.execute(text("SELECT pg_advisory_xact_lock(:key,:slot)"), {"key": DATABASE_LOCK, "slot": slot})


@asynccontextmanager
async def database_lock(conn, server):
    async with conn.begin():
        await conn.execute(text("SET LOCAL lock_timeout='15s'"))
        await conn.execute(text("SELECT pg_advisory_lock(:key,1)"), {"key": DATABASE_LOCK})
    try:
        yield
    finally:
        if not conn.invalidated:
            async with conn.begin():
                await pin(conn, server, locked=True)
                check_session(await conn.scalar(text("SELECT pg_advisory_unlock(:key,1)"), {"key": DATABASE_LOCK}),
                              "Database lock was lost")
