"""Initialize the database before admitting application work."""

import logging
import os
from contextlib import asynccontextmanager

from sqlalchemy import text

from ..config import settings
from ..config.paths import workspace_directory
from .connection import create_engine, database_url
from .declarations import BusinessSchema, domains
from .inspection import inspect_database, plans
from .target import confirm_target, database_inputs, read_target, save_binding
from ..config.startup import Blocked, database_mode
from .errors import DatabaseStartupError, database_stage
from .sqlite import sqlite_database


logger = logging.getLogger("uvicorn.error.storage")


def runtime_database(sdk, business: BusinessSchema | None = None):
    try:
        postgres = database_inputs(required=business is not None or settings.APP_ENV != "local")
    except Blocked as error:
        raise DatabaseStartupError("Startup blocked: " + error.item["key"]) from None
    if postgres:
        logger.info("Agent storage: PostgreSQL")
        return postgres_database(sdk, business)
    path = workspace_directory() / ".storage" / "agent.sqlite3"
    logger.info("Agent storage: SQLite %r", str(path))
    return sqlite_database(sdk.metadata, path)


@asynccontextmanager
async def postgres_database(sdk, business: BusinessSchema | None = None):
    domains(business)
    try:
        async with managed_database(sdk, business, "start") as (engine, _):
            yield engine, engine.url.render_as_string(hide_password=True)
    except Blocked as error:
        raise DatabaseStartupError("Startup blocked: " + error.item["key"]) from None


@asynccontextmanager
async def managed_database(sdk, business, action):
    database_inputs(required=True)
    selected = {p.schema: p for p in plans(sdk, business)}
    target = read_target(selected)
    mode = database_mode()
    with database_stage("URL configuration"):
        engine = create_engine(database_url())
    try:
        production = os.getenv("APP_ENV") == "production"
        automatic = action in {"start", "prepare", "db-prepare"} and mode == "auto"
        if action == "db-migrate" and mode == "disabled":
            raise Blocked("DATABASE_MIGRATION_MODE", "外管模式不允许迁移")
        supervised = automatic and production
        if supervised:
            if action != "start" or not os.environ.get("AGENT_STARTUP_SOCKET"):
                raise Blocked("DATABASE_MIGRATION_MODE", "生产自动迁移需要隔离交接", code="permission")
            automatic = False  # Web may only inspect, even with a live supervisor.
        if "AGENT_STARTUP_SOCKET" in os.environ and not (
                supervised or action == "db-migrate" and production and mode == "auto"):
            raise Blocked("DATABASE_MIGRATION_MODE", code="permission")
        if action == "prepare" and target is None:
            with database_stage("read-only target inspection"):
                async with engine.connect() as conn, conn.begin():
                    await conn.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY"))
                    pending = await inspect_database(conn, None, selected, business)
            target = confirm_target(pending, selected)
        if action == "db-migrate" or automatic:
            if not target or (action in {"start", "db-prepare"} and not target.get("database_id")):
                raise Blocked("DATABASE_TARGET_FILE", "首次迁移前请确认目标", "运行 prepare", code="target")
            from .upgrade import migrate
            result = await migrate(engine, sdk, business, selected, target)
            if "AGENT_STARTUP_SOCKET" in os.environ:
                from .handoff import exchange
                exchange("db-migrate", selected, result)
            yield engine, result
            return
        with database_stage("read-only database inspection"):
            async with engine.connect() as conn, conn.begin():
                await conn.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY"))
                result = await inspect_database(conn, target, selected, business,
                                                external=mode == "disabled" and action != "db-validate")
        if (action == "prepare" and target and not target.get("database_id")
                and result.database_id and result.state == "validated"):
            save_binding(target, result.database_id)
            target = read_target(selected)
        if action != "db-inspect":
            if not target or target.get("database_id") != result.database_id or not result.database_id:
                raise Blocked("DATABASE_TARGET_FILE", "数据库尚未绑定", "运行 prepare 核对目标", code="target")
            if result.state not in {"validated", "external"}:
                raise Blocked("database", "数据库尚未达到批准版本", "运行独立迁移", code="history")
        if supervised:
            from .handoff import exchange
            exchange("start", selected, result)
        yield engine, result
    finally:
        with database_stage("engine disposal"):
            await engine.dispose()


async def administrator_transaction(engine, sdk, business, operation, *, locked):
    from .locks import admin_lock
    selected = {p.schema: p for p in plans(sdk, business)}
    target = read_target(selected)
    if not target or not target.get("database_id"):
        raise Blocked("DATABASE_TARGET_FILE", code="target")
    async with engine.begin() as conn:
        if locked:
            await admin_lock(conn)
        else:
            await conn.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY"))
        result = await inspect_database(conn, target, selected, business, external=database_mode() == "disabled")
        if result.state not in {"validated", "external"}:
            raise DatabaseStartupError("Administrator requires a validated database")
        return await conn.run_sync(operation)
