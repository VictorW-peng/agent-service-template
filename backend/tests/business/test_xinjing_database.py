"""Exercise the upgrade path and deployment checks entirely in memory."""
import asyncio
from types import SimpleNamespace

import pytest
import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations
from alembic.script import ScriptDirectory
from sqlalchemy.ext.asyncio import create_async_engine

from app.business.light import schema, service, verify_xinjing_admin
from app.business.light.db import identities, member, ticket_jtis, v1


def test_identity_upgrade():
    assert schema.grants["xinjing_identity"].privileges == ("SELECT", "INSERT", "UPDATE")
    assert schema.grants["xinjing_identity"].sequences == ("id",)
    directory = ScriptDirectory(str(schema.versions.parent))
    assert directory.get_heads() == ["light_0004"]
    assert directory.get_revision("light_0003").down_revision == "light_0002"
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
            assert "xinjing_ticket_jti" not in sa.inspect(conn).get_table_names()
            assert not sa.inspect(conn).get_indexes("login_session")
            directory.get_revision("light_0004").module.upgrade()
            inspector = sa.inspect(conn)
            for table in ("login_session", "xinjing_ticket_jti"):
                index, = inspector.get_indexes(table)
                assert index["name"] == f"ix_{table}_expires"
                assert index["column_names"] == ["app_id", "environment", "expires_at"]
            assert inspector.get_pk_constraint("xinjing_ticket_jti")["constrained_columns"] == [
                "app_id", "environment", "issuer", "jti",
            ]
            stamp = service.now()
            insert = ticket_jtis.insert().values(app_id="demo", environment="test", issuer="xinjing",
                                                  jti="once", expires_at=stamp, consumed_at=stamp)
            conn.execute(insert)
            for values in [{}, {"issuer": "other"}, {"jti": "   "}, {"jti": "\t\n"}]:
                with pytest.raises(sa.exc.IntegrityError), conn.begin_nested():
                    conn.execute(insert.values(**values))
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


def test_administrator_subject_bounds():
    from app.business.light.bootstrap_admin import validate

    settings = SimpleNamespace(environment="production", xinjing=SimpleNamespace(
        entry_enabled=True, local_member_ids=set()))
    data = dict(username="admin", display_name="管理员", password="fixture-only")
    approved = "中" * 341 + "a"
    assert validate({**data, "xinjing_subject": approved}, settings)["xinjing_subject"] == approved
    for value in ["", "a\0b", approved + "b", " a", "a\u3000", "\u00a0a", "a\n"]:
        with pytest.raises(ValueError):
            validate({**data, "xinjing_subject": value}, settings)
    with pytest.raises(ValueError):
        validate(data, settings)


def test_administrator_channels():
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
