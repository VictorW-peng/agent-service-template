"""Business connections held only while an operation owns its run's transaction slot."""
from contextlib import asynccontextmanager, nullcontext


@asynccontextmanager
async def run_transaction(attempt, begin, readonly):
    operations = attempt.operations
    if operations is None:
        raise RuntimeError("Run operations unavailable")
    async with operations.transaction(readonly=readonly):
        attempt.check_active()
        async with begin() as conn:
            async with readonly_connection(conn) if readonly else nullcontext():
                yield conn
            if not readonly:
                attempt.check_active()
                await operations.before_commit()


@asynccontextmanager
async def readonly_connection(conn):
    if conn.dialect.name == "postgresql":
        await conn.exec_driver_sql("SET TRANSACTION READ ONLY")
        yield
        return

    # SQLite applies query_only to the pooled connection, not just this transaction.
    previous = (await conn.exec_driver_sql("PRAGMA query_only")).scalar_one()
    try:
        await conn.exec_driver_sql("PRAGMA query_only=ON")
        yield
    finally:
        try:
            await conn.exec_driver_sql("PRAGMA query_only=ON" if previous else "PRAGMA query_only=OFF")
        except BaseException:
            # A cancelled reset must not return a read-only connection to the pool.
            await conn.invalidate()
            raise
