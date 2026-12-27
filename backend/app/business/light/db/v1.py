"""Frozen light_app revision 1. Keep this definition stable for future upgrades."""
import sqlalchemy as sa

metadata = sa.MetaData(schema="light_app")
number = sa.BigInteger().with_variant(sa.Integer, "sqlite")
timestamp = sa.DateTime(timezone=True)

member = sa.Table(
    "member", metadata,
    sa.Column("id", number, primary_key=True),
    sa.Column("username", sa.String(30), nullable=False, unique=True),
    sa.Column("display_name", sa.String(30), nullable=False),
    sa.Column("password_hash", sa.Text, nullable=False),
    sa.Column("enabled", sa.Boolean, nullable=False, server_default=sa.true()),
    sa.Column("session_version", number, nullable=False, server_default="1"),
    sa.Column("failed_attempts", sa.Integer, nullable=False, server_default="0"),
    sa.Column("last_failure_at", timestamp),
)
role = sa.Table(
    "role", metadata,
    sa.Column("id", number, primary_key=True),
    sa.Column("key", sa.String(100), nullable=False, unique=True),
    sa.Column("name", sa.String(30), nullable=False),
)
member_role = sa.Table(
    "member_role", metadata,
    sa.Column("member_id", number, sa.ForeignKey(member.c.id), primary_key=True),
    sa.Column("role_id", number, sa.ForeignKey(role.c.id), primary_key=True),
)
role_permission = sa.Table(
    "role_permission", metadata,
    sa.Column("role_id", number, sa.ForeignKey(role.c.id), primary_key=True),
    sa.Column("code", sa.Text, primary_key=True),
)
sessions = sa.Table(
    "login_session", metadata,
    sa.Column("token_hash", sa.String(64), primary_key=True),
    sa.Column("session_ref", sa.String(36), nullable=False, unique=True),
    sa.Column("app_id", sa.Text, nullable=False),
    sa.Column("environment", sa.Text, nullable=False),
    sa.Column("channel", sa.Text, nullable=False),
    sa.Column("member_id", number, sa.ForeignKey(member.c.id), nullable=False),
    sa.Column("session_version", number, nullable=False),
    sa.Column("created_at", timestamp, nullable=False),
    sa.Column("expires_at", timestamp, nullable=False),
    sa.Column("revoked_at", timestamp),
)
audit = sa.Table(
    "application_audit", metadata,
    sa.Column("id", number, primary_key=True),
    sa.Column("occurred_at", timestamp, nullable=False),
    sa.Column("request_id", sa.String(64), nullable=False),
    sa.Column("app_id", sa.Text, nullable=False),
    sa.Column("environment", sa.Text, nullable=False),
    sa.Column("action", sa.Text, nullable=False),
    sa.Column("actor_id", number),
    sa.Column("target_id", number),
    sa.Column("status", sa.Integer, nullable=False),
    sa.Column("changes", sa.JSON),
    sa.Column("run_id", sa.Text),
    sa.Column("invocation_id", sa.Text),
    # The runtime only has INSERT on the audit trail.
    implicit_returning=False,
)


def install(conn):
    metadata.create_all(conn, checkfirst=False)
    for key, name, codes in (
        ("admin", "超级管理员", ["*:*:*"]),
        ("member-manager", "成员管理员", ["system:user:list", "system:user:add", "system:user:edit", "system:user:status"]),
        ("role-manager", "角色管理员", ["system:role:list", "system:role:add", "system:role:edit"]),
    ):
        rid = conn.execute(role.insert().values(key=key, name=name)).inserted_primary_key[0]
        conn.execute(role_permission.insert(), [{"role_id": rid, "code": code} for code in codes])
