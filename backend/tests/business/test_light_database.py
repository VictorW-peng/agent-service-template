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
                                  "application_audit", "xinjing_identity", "xinjing_ticket_jti"}
    assert {t.name for t in schema.metadata.tables.values()} == set(schema.grants)
    for table in schema.metadata.sorted_tables:
        assert "light_app." in str(CreateTable(table).compile(dialect=postgresql.dialect()))
    assert schema.grants["application_audit"].privileges == ("INSERT",)
    assert schema.grants["login_session"].privileges == ("SELECT", "INSERT", "UPDATE", "DELETE")
    assert schema.grants["xinjing_ticket_jti"].privileges == ("SELECT", "INSERT", "DELETE")
    assert schema.grants["member"].sequences == ("id",)
    directory = ScriptDirectory(str(schema.versions.parent))
    assert len(directory.get_heads()) == 1
    head = directory.get_revision(directory.get_current_head())
    assert not inspect.iscoroutinefunction(head.module.upgrade)
    assert {k for k, g in schema.grants.items() if g.sequences} == {
        "member", "role", "application_audit", "xinjing_identity"
    }
    assert head.revision == "light_0004" and head.down_revision == "light_0003"
    assert not (schema.versions.parent / "initialize_admin.sql").exists()
    assert not (schema.versions.parent / "link_admin.sql").exists()


def test_bootstrap_refuses_residual_or_damaged_identity():
    from app.business.light.bootstrap_admin import state, create, validate
    from app.business.light.db import audit, identities
    from types import SimpleNamespace

    settings = SimpleNamespace(environment="local", app_id="test", xinjing=None)
    engine = sa.create_engine("sqlite://", execution_options={"schema_translate_map": {"light_app": None}})
    try:
        with engine.begin() as conn:
            from app.business.light.db.v1 import install

            install(conn)
            identities.create(conn)
            assert state(conn, settings) == "pending"
            profile = validate(dict(username="first", display_name="首管", password="test-password"), settings)
            for statement in [
                role_permission.delete().where(role_permission.c.role_id == 1),
                role_permission.insert().values(role_id=2, code="*:*:*"),
                member.insert().values(id=3, username="other", display_name="普通", password_hash="invalid"),
            ]:
                tx = conn.begin_nested()
                conn.execute(statement)
                with pytest.raises(ValueError):
                    state(conn, settings)
                tx.rollback()
            assert create(conn, settings, profile) == "ready"
            with pytest.raises(ValueError):
                create(conn, settings, dict(profile, username="conflict"))
            row = conn.execute(sa.select(audit)).one()
            assert row.action == "bootstrapAdmin" and row.target_id == 1 and row.changes is None
            assert create(conn, settings, profile) == "ready"
            assert conn.scalar(sa.select(sa.func.count()).select_from(audit)) == 1
            conn.execute(member.update().values(enabled=False))
            with pytest.raises(RuntimeError):
                create(conn, settings, profile)
    finally:
        engine.dispose()


def test_migration_and_administrator_guards():
    def upgrade(conn):
        directory = ScriptDirectory(str(schema.versions.parent))
        with Operations.context(MigrationContext.configure(conn)):
            for revision in reversed(list(directory.walk_revisions())):
                if revision.revision == "light_0003":
                    with pytest.raises(RuntimeError, match="requires PostgreSQL"):
                        revision.module.upgrade()
                else:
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
    ("AUTH_WEB_ORIGINS", "https://*"), ("AUTH_WEB_ORIGINS", ""),
    ("AUTH_WEB_ORIGINS", "https://site.test/path"), ("AUTH_WEB_ORIGINS", "http://site.test"),
    ("AUTH_WEB_ORIGINS", "https://site.test:65536"), ("AUTH_WEB_ORIGINS", "https://[abcd::ef::1]"),
    ("AUTH_EXPIRE_MINUTES", "0"), ("AUTH_COOKIE_PATH", "/"), ("AUTH_COOKIE_PERSISTENT", "maybe"),
])
def test_bad_light_config(key, value):
    env = dict(AGENT_LIGHT_ENABLED="true", AGENT_ID="workshop", AGENT_AUTH_MODE="required",
               AGENT_API_PREFIX="/api/agent", AUTH_WEB_ORIGINS="https://site.test", APP_ENV="production",
               AUTH_LOGIN_MODE="local", AUTH_COOKIE_PATH="/api")
    with pytest.raises(ValueError) as failure:
        load_settings({**env, key: value})
    message = str(failure.value)
    assert message.split()[0] == key
    assert not value or value not in message
