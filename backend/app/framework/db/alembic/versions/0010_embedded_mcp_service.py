"""Add embedded MCP confirmation jti replay table and allow service owner_kind in tool audit."""

import sqlalchemy as sa
from alembic import op

revision = "0010_embedded_mcp_service"
down_revision = "0009_tool_confirmation"
branch_labels = None
depends_on = None

metadata = sa.MetaData(
    schema="agent_app",
    naming_convention={
        "pk": "pk_%(table_name)s",
        "uq": "uk_%(table_name)s_%(column_0_name)s",
        "ck": "ck_%(table_name)s_%(constraint_name)s",
    },
)

mcp_confirmation_jtis = sa.Table(
    "t_mcp_confirmation_jti",
    metadata,
    sa.Column("created_by", sa.String(64), nullable=False, comment="创建应用"),
    sa.Column("issuer", sa.String(255), nullable=False, comment="确认凭证签发方"),
    sa.Column("audience", sa.String(255), nullable=False, comment="目标服务受众"),
    sa.Column("jti", sa.String(255), nullable=False, comment="确认凭证唯一标识"),
    sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False, comment="接受窗口截止时间"),
    sa.Column(
        "consumed_at",
        sa.DateTime(timezone=True),
        nullable=False,
        server_default=sa.text("CURRENT_TIMESTAMP"),
        comment="原子消费时间",
    ),
    sa.PrimaryKeyConstraint("created_by", "issuer", "audience", "jti", name="pk_t_mcp_confirmation_jti"),
    comment="内置 MCP 写确认凭证一次性防重放记录",
)
sa.Index(
    "idx_t_mcp_confirmation_jti_expires",
    mcp_confirmation_jtis.c.created_by,
    mcp_confirmation_jtis.c.expires_at,
)


def upgrade():
    metadata.create_all(op.get_bind(), checkfirst=False)
    with op.batch_alter_table("log_tool_audit", schema="agent_app") as batch:
        batch.drop_constraint("ck_log_tool_audit_owner", type_="check")
        batch.create_check_constraint("ck_log_tool_audit_owner", "owner_kind IN ('user','development','service')")


def downgrade():
    if op.get_context().dialect.name == "postgresql":
        op.execute("""
            DO $migration$
            BEGIN
                IF to_regclass('agent_app.t_mcp_confirmation_jti') IS NOT NULL THEN
                    LOCK TABLE agent_app.t_mcp_confirmation_jti IN ACCESS EXCLUSIVE MODE;
                    IF EXISTS (SELECT 1 FROM agent_app.t_mcp_confirmation_jti) THEN
                        RAISE EXCEPTION 'embedded MCP confirmation jti data would be lost';
                    END IF;
                END IF;
                IF to_regclass('agent_app.log_tool_audit') IS NOT NULL THEN
                    LOCK TABLE agent_app.log_tool_audit IN ACCESS EXCLUSIVE MODE;
                    IF EXISTS (SELECT 1 FROM agent_app.log_tool_audit WHERE owner_kind = 'service') THEN
                        RAISE EXCEPTION 'embedded MCP service audit data would be lost';
                    END IF;
                    ALTER TABLE agent_app.log_tool_audit DROP CONSTRAINT IF EXISTS ck_log_tool_audit_owner;
                    ALTER TABLE agent_app.log_tool_audit ADD CONSTRAINT ck_log_tool_audit_owner
                        CHECK (owner_kind IN ('user','development'));
                END IF;
            END
            $migration$
        """)
        op.execute("DROP TABLE IF EXISTS agent_app.t_mcp_confirmation_jti")
        return

    conn = op.get_bind()
    if conn.execute(sa.text("SELECT 1 FROM agent_app.t_mcp_confirmation_jti LIMIT 1")).first() is not None:
        raise RuntimeError("embedded MCP confirmation jti data would be lost")
    if conn.execute(
        sa.text("SELECT 1 FROM agent_app.log_tool_audit WHERE owner_kind = 'service' LIMIT 1")
    ).first() is not None:
        raise RuntimeError("embedded MCP service audit data would be lost")
    with op.batch_alter_table("log_tool_audit", schema="agent_app") as batch:
        batch.drop_constraint("ck_log_tool_audit_owner", type_="check")
        batch.create_check_constraint("ck_log_tool_audit_owner", "owner_kind IN ('user','development')")
    op.drop_table("t_mcp_confirmation_jti", schema="agent_app")
