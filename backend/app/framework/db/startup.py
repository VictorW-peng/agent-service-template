"""Initialize the database before admitting application work."""

import logging
import os
from contextlib import asynccontextmanager

from sqlalchemy import text

from ..config.paths import workspace_directory
from .declarations import BusinessSchema
from .connection import create_engine, database_target
from .errors import DatabaseStartupError, database_stage
from .migrations import upgrade, verify
from .sqlite import sqlite_database


logger = logging.getLogger("uvicorn.error.storage")


def runtime_database(sdk, business: BusinessSchema | None = None):
    if os.getenv("POSTGRESQL_DATABASE_URL"):
        logger.info("Agent storage: PostgreSQL")
        return postgres_database(sdk, business)
    if os.getenv("POSTGRESQL_MIGRATION_URL"):
        raise DatabaseStartupError("POSTGRESQL_MIGRATION_URL requires POSTGRESQL_DATABASE_URL")
    if business is not None:
        raise DatabaseStartupError("BusinessApp.database requires PostgreSQL. Set POSTGRESQL_DATABASE_URL")
    path = workspace_directory() / ".storage" / "agent.sqlite3"
    logger.info("Agent storage: SQLite %r", str(path))
    return sqlite_database(sdk.metadata, path)


@asynccontextmanager
async def postgres_database(sdk, business: BusinessSchema | None = None):
    if business is not None and not isinstance(business, BusinessSchema):
        raise ValueError("app.business.application.database must be BusinessSchema")
    with database_stage("runtime URL configuration"):
        url = os.environ["POSTGRESQL_DATABASE_URL"]
        runtime = create_engine(url)
    try:
        migration_url = os.getenv("POSTGRESQL_MIGRATION_URL")
        with database_stage("migration URL configuration"):
            migration = create_engine(migration_url) if migration_url else runtime
        try:
            with database_stage("migration target validation"):
                if migration is not runtime and database_target(migration) != database_target(runtime):
                    raise DatabaseStartupError("Migration and runtime URLs must target the same PostgreSQL database")
            runtime_role = None
            if migration is not runtime:
                with database_stage("runtime role identity"):
                    async with runtime.connect() as conn:
                        runtime_role = await conn.scalar(text("SELECT current_user"))
            with database_stage("migration"):
                await upgrade(migration, sdk, runtime_role=runtime_role, business=business)
        finally:
            if migration is not runtime:
                with database_stage("migration engine disposal"):
                    await migration.dispose()
        with database_stage("runtime verification"):
            await verify(runtime, sdk, business)
        yield runtime, url
    finally:
        with database_stage("runtime engine disposal"):
            await runtime.dispose()
