"""Plan once, recheck under the database and domain locks, and commit all streams together."""
import json
import os
from uuid import uuid4

from alembic import command
from sqlalchemy import text

from .catalog import PROTOCOL, require
from .connection import create_engine
from .errors import database_stage
from .inspection import history_objects, inspect_database
from .locks import database_lock, pin, same_database
from .migrations import MIGRATION_LOCK, migration_config
from .privileges import required
from .target import endpoint, migration_url, save_binding


def _objects(plan):
    return [dict(kind=k, parent_name=p, object_name=n)
            for k, p, n in sorted(plan.structure.keys() - history_objects())]


def _apply(connection, sdk, plan, business):
    config = migration_config(plan.schema, sdk, business)
    config.attributes["connection"] = connection
    command.upgrade(config, plan.head)


async def _grant(writer, plan, previous, runtime, business):
    quote = writer.dialect.identifier_preparer.quote_identifier
    role, schema = quote(runtime), quote(plan.schema)
    if not previous:
        await writer.exec_driver_sql(f"GRANT USAGE ON SCHEMA {schema} TO {role}")
    prior = required(plan.schema, plan.at(previous), business) if previous else {}
    rights = required(plan.schema, plan.structure, business)
    for name, privileges in rights.items():
        added = privileges - prior.get(name, set())
        if not added:
            continue
        kind = "SEQUENCE" if ("sequence", "", name) in plan.structure else "TABLE"
        await writer.exec_driver_sql(
            f"GRANT {', '.join(sorted(added))} ON {kind} {schema}.{quote(name)} TO {role}"
        )


async def _apply_plan(writer, sdk, business, selected, target, before, runtime):
    if before.state == "validated":
        return
    require(target["dedicated"], "Approved dedicated database required", code="target")
    if not before.database_id:
        raw = await writer.get_raw_connection()
        await raw.driver_connection.execute((PROTOCOL / "project-meta.sql").read_text("utf-8"))
        await writer.execute(text("""
            INSERT INTO project_meta.database_owner(project_id, environment, instance_id, database_name, database_id)
            VALUES (:project_id,:environment,:instance_id,:database_name,:database_id)
        """), dict(target, database_id=uuid4()))
    for schema, plan in selected.items():
        previous = before.current.get(schema)
        if previous == plan.head:
            continue
        with database_stage(f"{schema} from {previous or 'empty'} to {plan.head}"):
            if schema not in before.approved:
                await writer.execute(text("""
                    SELECT project_meta.approve_domain(:s,'agent',:s,'alembic',session_user::text,:runtime)
                """), {"s": schema, "runtime": runtime})
            await writer.execute(text("""
                SELECT project_meta.begin_stream(:s,:s,:s,'alembic_version',:baseline,:old,:head,:requires,
                                                 CAST(:objects AS jsonb))
            """), dict(s=schema, baseline=plan.baseline, old=previous, head=plan.head,
                       requires=json.dumps(plan.requires) if plan.requires else None, objects=json.dumps(_objects(plan))))
            if not previous and not await writer.scalar(text("SELECT to_regnamespace(:s)"), {"s": schema}):
                await writer.exec_driver_sql(f'CREATE SCHEMA "{schema}"')
            await writer.run_sync(_apply, sdk, plan, business)
            if before.server.login != runtime:
                await _grant(writer, plan, previous, runtime, business)
            await writer.execute(text("SELECT project_meta.finish_stream(:s,:s,:head)"),
                                 {"s": schema, "head": plan.head})


async def _snapshot(conn, target, selected, business, **roles):
    async with conn.begin():
        await conn.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY"))
        return await inspect_database(conn, target, selected, business, **roles)


async def migrate(engine, sdk, business, selected, target):
    require(target, "Missing approved target", code="target")
    production = os.getenv("APP_ENV") == "production"
    writer_engine = create_engine(migration_url(target)) if production or "DATABASE_MIGRATION_CREDENTIAL_FILE" in os.environ else engine
    try:
        with database_stage("migration and runtime validation"):
            async with writer_engine.connect() as writer, engine.connect() as reader:
                async with writer.begin(), reader.begin():
                    await writer.execute(text("SET TRANSACTION READ ONLY"))
                    await reader.execute(text("SET TRANSACTION READ ONLY"))
                    left, _ = await endpoint(writer, target)
                    right, _ = await endpoint(reader, target)
                    require(not production or left.login != right.login, "Separate migration identity required", code="permission")
                    await same_database(writer, reader, left, right)
                roles = dict(migration=left.login, runtime=right.login)
                await _snapshot(reader, target, selected, business, **roles)
                await _snapshot(writer, target, selected, business, **roles)
                async with database_lock(writer, left):
                    async with writer.begin():
                        await pin(writer, left, locked=True)
                        await writer.execute(text("SET LOCAL lock_timeout='15s'"))
                        await writer.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": MIGRATION_LOCK})
                        before = await inspect_database(writer, target, selected, business, **roles)
                        async with reader.begin():
                            await pin(reader, right)
                            await same_database(writer, reader, left, right)
                        await _apply_plan(writer, sdk, business, selected, target, before, right.login)
                        after = await inspect_database(writer, target, selected, business, **roles)
                        require(after.state == "validated", "Incomplete upgrade")
                        await pin(writer, left, locked=True)
                    async with reader.begin():
                        await reader.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY"))
                        await pin(reader, right)
                        result = await inspect_database(reader, target, selected, business, **roles)
                        require(result.state == "validated" and result.database_id == after.database_id,
                                "Runtime revalidation failed")
                    async with writer.begin():
                        await pin(writer, left, locked=True)
                    save_binding(target, result.database_id)
                    if before.state != "validated":
                        from dataclasses import replace
                        result = replace(result, state="migrated")
                    return result
    finally:
        if writer_engine is not engine:
            await writer_engine.dispose()
