"""Offline migration and deployment checks. No PostgreSQL connection."""
import asyncio
import inspect

import pytest
import sqlalchemy as sa

from alembic.migration import MigrationContext
from alembic.operations import Operations
from alembic.script import ScriptDirectory
from sqlalchemy.dialects import postgresql
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.schema import CreateTable

from app.business.light import load_settings, schema, verify_admin
from app.business.light.db import member, member_role, role, role_permission
from app.business.light.security import hash_password


def test_schema_and_revision():
    assert schema.name == "light_app"
    assert set(schema.grants) == {"member", "role", "member_role", "role_permission", "login_session",
                                  "application_audit", "xinjing_identity"}
    assert {t.name for t in schema.metadata.tables.values()} == set(schema.grants)
    for table in schema.metadata.sorted_tables:
        assert "light_app." in str(CreateTable(table).compile(dialect=postgresql.dialect()))
    assert schema.grants["application_audit"].privileges == ("INSERT",)
    assert schema.grants["member"].sequences == ("id",)
    directory = ScriptDirectory(str(schema.versions.parent))
    assert len(directory.get_heads()) == 1
    head = directory.get_revision(directory.get_current_head())
    assert not inspect.iscoroutinefunction(head.module.upgrade)
    assert {k for k, g in schema.grants.items() if g.sequences} == {
        "member", "role", "application_audit", "xinjing_identity"
    }
    sql = (schema.versions.parent / "initialize_admin.sql").read_text("utf-8")
    assert "ON_ERROR_STOP on" in sql and "LOCK TABLE light_app.member" in sql
    assert "pg_get_serial_sequence('light_app.member', 'id')" in sql and "ON CONFLICT" not in sql


def test_migration_and_administrator_guards():
    def upgrade(conn):
        directory = ScriptDirectory(str(schema.versions.parent))
        with Operations.context(MigrationContext.configure(conn)):
            for revision in reversed(list(directory.walk_revisions())):
                revision.module.upgrade()
        assert conn.scalar(sa.select(sa.func.count()).select_from(member)) == 0
        assert conn.execute(sa.select(role.c.id, role.c.key).order_by(role.c.id)).all() == [
            (1, "admin"), (2, "member-manager"), (3, "role-manager")
        ]
        assert set(conn.scalars(sa.select(role_permission.c.code))) == {
            "*:*:*", "system:user:list", "system:user:add", "system:user:edit", "system:user:status",
            "system:role:list", "system:role:add", "system:role:edit",
        }

    async def exercise():
        engine = create_async_engine("sqlite+aiosqlite://", execution_options={"schema_translate_map": {"light_app": None}})

        async def invalid():
            with pytest.raises(RuntimeError, match="administrator"):
                await verify_admin(engine.begin)

        try:
            async with engine.begin() as conn:
                await conn.run_sync(upgrade)
            await invalid()
            async with engine.begin() as conn:
                await conn.execute(member.insert().values(username="workshop-root", display_name="首管",
                                                          password_hash="placeholder"))
                await conn.execute(member_role.insert().values(member_id=1, role_id=1))
            await invalid()
            encoded = hash_password("sample-only-42")
            async with engine.begin() as conn:
                await conn.execute(member.update().values(password_hash=encoded, enabled=False))
            await invalid()
            async with engine.begin() as conn:
                await conn.execute(member.update().values(enabled=True))
            await verify_admin(engine.begin)
            async with engine.begin() as conn:
                await conn.execute(member.insert().values(username="other", display_name="成员", password_hash=encoded))
                await conn.execute(member_role.insert().values(member_id=2, role_id=1))
            await invalid()
        finally:
            await engine.dispose()

    asyncio.run(exercise())


@pytest.mark.parametrize("key,value", [
    ("AGENT_LIGHT_ENABLED", "typo"), ("AGENT_BRIDGE_ENABLED", "true"), ("AGENT_AUTH_MODE", "development"),
    ("AGENT_API_PREFIX", "/api"), ("AGENT_ID", ""), ("AGENT_ID", "x/y"), ("APP_ENV", "staging"),
    ("AUTH__WEB_ORIGINS", "https://*"), ("AUTH__WEB_ORIGINS", ""),
    ("AUTH__WEB_ORIGINS", "https://site.test/path"), ("AUTH__WEB_ORIGINS", "http://site.test"),
    ("AUTH__WEB_ORIGINS", "https://site.test:65536"), ("AUTH__WEB_ORIGINS", "https://[abcd::ef::1]"),
    ("AUTH__EXPIRE_MINUTES", "0"), ("AUTH__COOKIE_PATH", "/"), ("AUTH__COOKIE_PERSISTENT", "maybe"),
])
def test_bad_light_config(key, value):
    env = dict(AGENT_LIGHT_ENABLED="true", AGENT_ID="workshop", AGENT_AUTH_MODE="required",
               AGENT_API_PREFIX="/api/agent", AUTH__WEB_ORIGINS="https://site.test", APP_ENV="production")
    with pytest.raises(ValueError) as failure:
        load_settings({**env, key: value})
    message = str(failure.value)
    assert message.split()[0] == key
    assert not value or value not in message
