"""Persist private run outcomes, request measurements and independent tool audits."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0007_run_observation"
down_revision = "0006_context_fragments"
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


def measurement():
    return [
        sa.Column("session_id", row_id, nullable=False, comment="所属会话行标识"),
        sa.Column("run_id", row_id, nullable=False, comment="所属运行行标识"),
        sa.Column("revision", sa.BigInteger, nullable=False, comment="快照修订号"),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False, comment="开始时间"),
        sa.Column("finished_at", sa.DateTime(timezone=True), comment="结束时间"),
        sa.Column("duration_ms", sa.BigInteger, comment="耗时毫秒"),
        sa.Column("input_tokens", sa.BigInteger, comment="已知输入用量"),
        sa.Column("output_tokens", sa.BigInteger, comment="已知输出用量"),
        sa.CheckConstraint("revision >= 0 AND duration_ms >= 0 AND input_tokens >= 0 AND output_tokens >= 0",
                           name="measurement"),
    ]


def application():
    return [
        sa.Column("app_name", sa.String(255), nullable=False, comment="应用名称"),
        sa.Column("app_version", sa.String(255), comment="应用版本"),
        sa.Column("agent_id", sa.String(64), nullable=False, comment="Agent 标识"),
    ]


observations = sa.Table(
    "t_run_observation", metadata, *audit(), *measurement(), *application(),
    sa.Column("template_version", sa.String(255), comment="模板基线"),
    sa.Column("token_limit", sa.BigInteger, comment="本次运行的有效用量上限"),
    sa.Column("model_calls", sa.BigInteger, nullable=False, comment="模型请求数"),
    sa.Column("usage_state", sa.String(16), nullable=False, comment="用量完整性"),
    sa.Column("details_complete", sa.Boolean, nullable=False, comment="步骤明细是否完整"),
    sa.UniqueConstraint("run_id"),
    sa.CheckConstraint("token_limit > 0 AND model_calls >= 0", name="counts"),
    sa.CheckConstraint("usage_state IN ('none','unknown','partial','complete')", name="usage"),
    comment="运行用量和耗时汇总",
)
sa.Index("idx_t_run_observation_session_id_id", observations.c.session_id, observations.c.id)

steps = sa.Table(
    "log_run_step", metadata, *audit(), *measurement(),
    sa.Column("step_id", sa.String(128), nullable=False, comment="步骤或调用标识"),
    sa.Column("parent_step_id", sa.String(128), comment="上级步骤或调用标识"),
    sa.Column("kind", sa.String(64), nullable=False, comment="步骤类型"),
    sa.Column("seq", sa.BigInteger, nullable=False, comment="运行内序号"),
    sa.Column("status", sa.String(32), nullable=False, comment="步骤状态"),
    sa.Column("reason", sa.String(64), comment="安全原因分类"),
    sa.Column("first_response_ms", sa.BigInteger, comment="首次有效响应耗时毫秒"),
    sa.Column("resources", json_type, comment="实际资源标识与版本"),
    sa.UniqueConstraint("run_id", "step_id", name="uk_log_run_step_identity"),
    sa.CheckConstraint("seq >= 0 AND first_response_ms >= 0", name="counts"),
    comment="运行内模型请求和其他步骤",
)
sa.Index("idx_log_run_step_session_id_id", steps.c.session_id, steps.c.id)
sa.Index("idx_log_run_step_run_id_seq", steps.c.run_id, steps.c.seq)

audits = sa.Table(
    "log_tool_audit", metadata, *audit(), *application(),
    sa.Column("run_no", sa.String(64), nullable=False, comment="公开运行标识"),
    sa.Column("invocation_id", sa.String(128), nullable=False, comment="调用标识"),
    sa.Column("owner_kind", sa.String(16), nullable=False, comment="可信身份类型"),
    sa.Column("owner_id", sa.String(255), nullable=False, comment="可信用户标识"),
    sa.Column("initiator", sa.String(32), nullable=False, comment="调用发起方"),
    sa.Column("tool_name", sa.String(255), comment="工具名"),
    sa.Column("source", sa.String(64), nullable=False, comment="接入来源"),
    sa.Column("service_name", sa.String(255), comment="服务名"),
    sa.Column("service_version", sa.String(255), comment="服务版本"),
    sa.Column("tool_version", sa.String(255), comment="工具版本"),
    sa.Column("skill_name", sa.String(255), comment="技能名"),
    sa.Column("skill_release", sa.String(255), comment="技能发布版本"),
    sa.Column("script", sa.String(4096), comment="脚本相对标识"),
    sa.Column("authorization", sa.String(16), nullable=False, comment="授权判定"),
    sa.Column("basis", sa.String(255), comment="授权依据"),
    sa.Column("dispatch", sa.String(16), nullable=False, comment="派发状态"),
    sa.Column("outcome", sa.String(16), nullable=False, comment="执行结果"),
    sa.Column("reason", sa.String(64), comment="安全原因分类"),
    sa.Column("duration_ms", sa.BigInteger, comment="调用耗时毫秒"),
    sa.Column("request_id", sa.String(255), comment="下游请求号"),
    sa.Column("upstream_state", sa.String(64), comment="源端执行状态"),
    sa.Column("action", sa.String(255), comment="操作类型"),
    sa.Column("object_type", sa.String(255), comment="对象类型"),
    sa.Column("object_id", sa.String(255), comment="对象标识"),
    sa.Column("policy_id", sa.String(255), comment="授权规则标识"),
    sa.Column("business_no", sa.String(255), comment="业务单号"),
    sa.UniqueConstraint("created_by", "invocation_id", name="uk_log_tool_audit_identity"),
    sa.CheckConstraint("owner_kind IN ('user','development')", name="owner"),
    sa.CheckConstraint("\"authorization\" IN ('not_checked','allowed','denied','unavailable')", name="authorization"),
    sa.CheckConstraint("dispatch IN ('not_sent','uncertain','dispatched')", name="dispatch"),
    sa.CheckConstraint("outcome IN ('pending','not_executed','success','failed','unknown')", name="outcome"),
    sa.CheckConstraint("duration_ms >= 0", name="duration"),
    comment="独立保留的受限工具调用审计",
)
sa.Index("idx_log_tool_audit_run", audits.c.created_by, audits.c.run_no, audits.c.id)


def upgrade():
    with op.batch_alter_table("t_run", schema="agent_app") as batch:
        batch.add_column(sa.Column("internal_reason", sa.String(64), comment="私有终态原因"))
        batch.create_check_constraint(
            "ck_t_run_internal_reason", "internal_reason IS NULL OR internal_reason = 'budget_exceeded'",
        )
    metadata.create_all(op.get_bind(), checkfirst=False)


def downgrade():
    for table in reversed(metadata.sorted_tables):
        op.drop_table(table.name, schema="agent_app", if_exists=True)
    op.execute("ALTER TABLE IF EXISTS agent_app.t_run DROP COLUMN IF EXISTS internal_reason")
