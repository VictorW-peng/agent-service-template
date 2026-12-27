"""Exercise the upgrade path and deployment checks entirely in memory."""
import asyncio
import re
from types import SimpleNamespace

import pytest
import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations
from alembic.script import ScriptDirectory
from sqlalchemy.ext.asyncio import create_async_engine

from app.business.light import schema, service, verify_xinjing_admin
from app.business.light.db import identities, member, v1


def test_identity_upgrade():
    assert schema.grants["xinjing_identity"].privileges == ("SELECT", "INSERT", "UPDATE")
    assert schema.grants["xinjing_identity"].sequences == ("id",)
    directory = ScriptDirectory(str(schema.versions.parent))
    assert directory.get_heads() == ["light_0002"]
    head = directory.get_revision("light_0002")
    assert head.down_revision == "light_0001"
    assert identities.key not in v1.metadata.tables
    engine = sa.create_engine("sqlite://", execution_options={"schema_translate_map": {"light_app": None}})
    try:
        with engine.begin() as conn, Operations.context(MigrationContext.configure(conn)):
            directory.get_revision("light_0001").module.upgrade()
            assert "xinjing_identity" not in sa.inspect(conn).get_table_names()
            conn.execute(member.insert().values(username="previous", display_name="周琳", password_hash="old"))
            head.module.upgrade()
            assert conn.scalar(sa.select(member.c.username)) == "previous"
            statement = identities.insert().values(issuer="xinjing", first_seen_at=service.now())
            conn.execute(statement.values(subject="first", member_id=1))
            conn.execute(statement.values(subject="pending"))
            conn.execute(statement.values(subject="another"))
            for values in [dict(subject="pending"), dict(subject="conflict", member_id=1)]:
                with pytest.raises(sa.exc.IntegrityError), conn.begin_nested():
                    conn.execute(statement.values(**values))
            assert conn.scalar(sa.select(sa.func.count()).select_from(identities)) == 3
    finally:
        engine.dispose()


def test_administrator_script_bounds():
    sql = (schema.versions.parent / "link_admin.sql").read_text("utf-8")
    assert "octet_length(:'admin_subject') BETWEEN 1 AND 1024" in sql
    assert """AND :'admin_subject' COLLATE "C" = btrim(:'admin_subject',""" in sql
    whitespace = {int(code, 16) for code in re.findall(r"\\([A-F0-9]{4})", sql)}
    assert whitespace == {cp for cp in range(0x110000) if chr(cp).isspace()}
    assert "SELECT 'xinjing', :'admin_subject'," in sql


def test_administrator_channels():
    sql = (schema.versions.parent / "link_admin.sql").read_text("utf-8")
    assert "ON_ERROR_STOP on" in sql and "LOCK TABLE" in sql and "\\gset" in sql
    assert "m.id = 1 AND m.enabled" in sql and "ON CONFLICT" not in sql
    assert "application_audit" in sql and "admin_subject" not in sql.split("application_audit")[1]

    async def exercise():
        config = SimpleNamespace(entry_enabled=True, local_member_ids=set())
        settings = SimpleNamespace(environment="production", xinjing=config)
        engine = create_async_engine("sqlite+aiosqlite://", execution_options={"schema_translate_map": {"light_app": None}})
        try:
            async with engine.begin() as conn:
                await conn.run_sync(schema.metadata.create_all)
                await conn.execute(member.insert().values(username="root", display_name="首管", password_hash="old"))
            with pytest.raises(RuntimeError, match="administrator"):
                await verify_xinjing_admin(engine.begin, settings)
            async with engine.begin() as conn:
                await conn.execute(identities.insert().values(
                    issuer="xinjing", subject="confirmed", first_seen_at=service.now(), member_id=1,
                ))
            await verify_xinjing_admin(engine.begin, settings)
            for invalid in (" confirmed", "confirmed\t", "\u3000confirmed", "工" * 341 + "ab", "c\x00d", ""):
                async with engine.begin() as conn:
                    await conn.execute(identities.update().values(subject=invalid))
                with pytest.raises(RuntimeError, match="administrator") as error:
                    await verify_xinjing_admin(engine.begin, settings)
                assert not invalid or invalid not in str(error.value)
            async with engine.begin() as conn:
                await conn.execute(identities.update().values(subject="工" * 341 + "a"))
            await verify_xinjing_admin(engine.begin, settings)
            config.entry_enabled = False
            with pytest.raises(RuntimeError, match="administrator"):
                await verify_xinjing_admin(engine.begin, settings)
            config.local_member_ids = {1}
            await verify_xinjing_admin(engine.begin, settings)
        finally:
            await engine.dispose()

    asyncio.run(exercise())
