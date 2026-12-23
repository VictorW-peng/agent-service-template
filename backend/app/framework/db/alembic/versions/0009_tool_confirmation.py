"""Keep user decisions, write identity and independent audit evidence separate."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0009_tool_confirmation"
down_revision = "0008_knowledge_delivery"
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
row_id = sa.BigInteger().with_variant(sa.Integer(), "sqlite")
json_type = sa.JSON(none_as_null=True).with_variant(JSONB(none_as_null=True), "postgresql")


def audit():
    return [
        sa.Column("id", row_id, primary_key=True, comment="内部行标识"),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("CURRENT_TIMESTAMP"),
            comment="创建时间",
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("CURRENT_TIMESTAMP"),
            comment="最后修改时间",
        ),
        sa.Column("created_by", sa.String(64), nullable=False, comment="创建应用"),
        sa.Column("updated_by", sa.String(64), nullable=False, comment="修改应用"),
        sa.Column("is_deleted", sa.SmallInteger, nullable=False, server_default="0", comment="逻辑删除标志"),
        sa.CheckConstraint("is_deleted IN (0,1)", name="deleted"),
    ]


def decision():
    return [
        sa.Column("confirmation_id", sa.String(64), nullable=False, comment="确认请求标识"),
        sa.Column("invocation_id", sa.String(128), nullable=False, comment="调用标识"),
        sa.Column("operation_id", sa.String(128), comment="逻辑写入标识"),
        sa.Column("requested_at", sa.DateTime(timezone=True), nullable=False, comment="请求时间"),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False, comment="决定截止时间"),
        sa.Column("resolution", sa.String(16), nullable=False, comment="请求状态"),
        sa.Column("resolved_at", sa.DateTime(timezone=True), comment="决定或失效时间"),
        sa.Column("invalid_reason", sa.String(64), comment="未执行原因"),
        sa.Column("consumed_at", sa.DateTime(timezone=True), comment="消费同意时间"),
        sa.UniqueConstraint("created_by", "confirmation_id"),
        sa.CheckConstraint("expires_at > requested_at", name="deadline"),
        sa.CheckConstraint("resolution IN ('pending','approved','rejected','expired','invalidated')", name="resolution"),
        sa.CheckConstraint("(resolution = 'pending') = (resolved_at IS NULL)", name="resolved"),
        sa.CheckConstraint("consumed_at IS NULL OR resolution = 'approved'", name="consumed"),
    ]


confirmations = sa.Table(
    "t_tool_confirmation", metadata, *audit(), *decision(),
    sa.Column("session_id", row_id, nullable=False, comment="所属会话行标识"),
    sa.Column("run_id", row_id, nullable=False, comment="所属运行行标识"),
    sa.Column("preview", json_type, nullable=False, comment="公开操作摘要"),
    sa.Column("binding_digest", sa.String(64), nullable=False, comment="调用绑定指纹"),
    sa.Column("execution", sa.String(16), nullable=False, comment="执行事实"),
    sa.Column("executed_at", sa.DateTime(timezone=True), comment="源端执行时间"),
    sa.Column("result_summary", json_type, comment="公开结果摘要"),
    sa.CheckConstraint("execution IN ('pending','not_sent','completed','rejected','failed','unknown')", name="execution"),
    comment="会话内的操作确认请求与执行历史",
)
sa.Index("idx_t_tool_confirmation_run", confirmations.c.session_id, confirmations.c.run_id, confirmations.c.id)
pending = confirmations.c.resolution == "pending"
sa.Index("uk_t_tool_confirmation_pending", confirmations.c.run_id, unique=True,
         postgresql_where=pending, sqlite_where=pending)

confirmation_audits = sa.Table(
    "log_tool_confirmation", metadata, *audit(), *decision(),
    sa.Column("agent_id", sa.String(64), nullable=False, comment="Agent 标识"),
    sa.Column("run_no", sa.String(64), nullable=False, comment="公开运行标识"),
    sa.Column("owner_kind", sa.String(16), nullable=False, comment="归属类型"),
    sa.Column("owner_id", sa.String(255), nullable=False, comment="归属主体"),
    sa.Column("decider_kind", sa.String(16), comment="决定人类型"),
    sa.Column("decider_id", sa.String(255), comment="决定人标识"),
    sa.Column("action", sa.String(255), comment="审核后的动作标识"),
    sa.CheckConstraint("owner_kind IN ('user','development')", name="owner"),
    sa.CheckConstraint("(resolution IN ('approved','rejected') AND decider_kind IS NOT NULL "
                       "AND decider_id IS NOT NULL AND decider_kind=owner_kind AND decider_id=owner_id) OR "
                       "(resolution NOT IN ('approved','rejected') AND decider_kind IS NULL AND decider_id IS NULL)",
                       name="decider"),
    comment="独立保留的操作确认审计",
)
sa.Index("idx_log_tool_confirmation_invocation", confirmation_audits.c.created_by,
         confirmation_audits.c.invocation_id, confirmation_audits.c.id)

writes = sa.Table(
    "t_write_operation", metadata, *audit(),
    sa.Column("session_id", row_id, nullable=False, comment="所属会话行标识"),
    sa.Column("original_run_id", row_id, nullable=False, comment="原始运行行标识"),
    sa.Column("key_digest", sa.String(64), nullable=False, comment="业务键指纹"),
    sa.Column("operation_id", sa.String(128), nullable=False, comment="逻辑写入标识"),
    sa.Column("source_ref", sa.String(255), nullable=False, comment="可信来源引用"),
    sa.Column("rule_ref", sa.String(255), nullable=False, comment="回执规则引用"),
    sa.Column("bound_digest", sa.String(64), comment="登记内容指纹"),
    sa.Column("state", sa.String(16), nullable=False, comment="写入状态"),
    sa.Column("last_invocation_id", sa.String(128), comment="最近预留调用"),
    sa.Column("last_run_id", row_id, comment="最近预留运行"),
    sa.Column("upstream_state", sa.String(64), comment="源端执行状态"),
    sa.Column("evidence_at", sa.DateTime(timezone=True), comment="核实时间"),
    sa.UniqueConstraint("created_by", "session_id", "original_run_id", "key_digest", name="uk_t_write_operation_key"),
    sa.UniqueConstraint("created_by", "operation_id", name="uk_t_write_operation_identity"),
    sa.CheckConstraint("state IN ('unsent','armed','completed','rejected','unknown')", name="state"),
    comment="原始提问下可核实的业务写入",
)
sa.Index("idx_t_write_operation_session", writes.c.session_id, writes.c.original_run_id)
sa.Index("idx_t_write_operation_invocation", writes.c.created_by, writes.c.last_invocation_id)


audit_columns = (
    sa.Column("operation_id", sa.String(128), comment="逻辑写入标识"),
    sa.Column("original_run_no", sa.String(64), comment="原始运行标识"),
    sa.Column("effect", sa.String(16), comment="读写属性"),
    sa.Column("confirmation_mode", sa.String(16), comment="确认策略"),
    sa.Column("dispatch_reserved_at", sa.DateTime(timezone=True), comment="派发预留时间"),
    sa.Column("evidence_source", sa.String(64), comment="执行证据来源"),
    sa.Column("related_invocation_id", sa.String(128), comment="核实目标调用标识"),
)


def upgrade():
    metadata.create_all(op.get_bind(), checkfirst=False)
    with op.batch_alter_table("log_tool_audit", schema="agent_app") as batch:
        for column in audit_columns:
            batch.add_column(column)
        batch.create_check_constraint("ck_log_tool_audit_effect", "effect IN ('read','write')")
        batch.create_check_constraint("ck_log_tool_audit_mode", "confirmation_mode IN ('direct','confirm')")
        batch.create_index("idx_log_tool_audit_operation", ["created_by", "operation_id"])


def downgrade():
    op.execute("""
        LOCK TABLE agent_app.t_tool_confirmation, agent_app.t_write_operation,
            agent_app.log_tool_confirmation, agent_app.log_tool_audit IN ACCESS EXCLUSIVE MODE
    """)
    op.execute("""
        DO $$ BEGIN
            IF EXISTS (SELECT FROM agent_app.t_tool_confirmation)
                OR EXISTS (SELECT FROM agent_app.t_write_operation)
                OR EXISTS (SELECT FROM agent_app.log_tool_confirmation)
                OR EXISTS (SELECT FROM agent_app.log_tool_audit WHERE operation_id IS NOT NULL
                    OR original_run_no IS NOT NULL OR effect IS NOT NULL OR confirmation_mode IS NOT NULL
                    OR dispatch_reserved_at IS NOT NULL OR evidence_source IS NOT NULL
                    OR related_invocation_id IS NOT NULL)
            THEN RAISE EXCEPTION 'tool confirmation data would be lost';
            END IF;
        END $$;
    """)
    for column in reversed(audit_columns):
        op.drop_column("log_tool_audit", column.name, schema="agent_app")
    for table in reversed(metadata.sorted_tables):
        op.drop_table(table.name, schema="agent_app")
