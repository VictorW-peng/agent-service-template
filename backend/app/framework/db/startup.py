"""Initialize the database before admitting application work."""

import logging
import os
from contextlib import asynccontextmanager

from ..config import settings
from ..config.paths import workspace_directory
from .connection import create_engine
from .declarations import BusinessSchema
from .errors import DatabaseStartupError, database_stage
from .migrations import upgrade, verify
from .sqlite import sqlite_database


logger = logging.getLogger("uvicorn.error.storage")


def runtime_database(sdk, business: BusinessSchema | None = None):
    if os.getenv("POSTGRESQL_DATABASE_URL"):
        logger.info("Agent storage: PostgreSQL")
        return postgres_database(sdk, business)
    if settings.APP_ENV == "production":
        raise DatabaseStartupError("Production requires POSTGRESQL_DATABASE_URL")
    if business is not None:
        raise DatabaseStartupError("BusinessApp.database requires PostgreSQL. Set POSTGRESQL_DATABASE_URL")
    path = workspace_directory() / ".storage" / "agent.sqlite3"
    logger.info("Agent storage: SQLite %r", str(path))
    return sqlite_database(sdk.metadata, path)


@asynccontextmanager
async def postgres_database(sdk, business: BusinessSchema | None = None):
    if business is not None and not isinstance(business, BusinessSchema):
        raise ValueError("app.business.application.database must be BusinessSchema")
    url = os.getenv("POSTGRESQL_DATABASE_URL")
    if not url:
        raise DatabaseStartupError("PostgreSQL migration requires POSTGRESQL_DATABASE_URL")
    with database_stage("URL configuration"):
        engine = create_engine(url)
    try:
        with database_stage("migration"):
            await upgrade(engine, sdk, business=business)
        with database_stage("runtime verification"):
            await verify(engine, sdk, business)
        yield engine, url
    finally:
        with database_stage("engine disposal"):
            await engine.dispose()
