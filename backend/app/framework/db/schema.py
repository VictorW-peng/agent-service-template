"""Application tables used by the durable run store."""

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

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


sessions = sa.Table(
    "t_session",
    metadata,
    *audit(),
    sa.Column("session_no", sa.String(64), unique=True, nullable=False, comment="公开会话标识"),
    sa.Column("context_head_run_id", row_id, comment="当前成功上下文的运行行标识"),
    sa.Column("revision", sa.BigInteger, nullable=False, server_default="0", comment="最后已提交事件序号"),
    sa.Column("owner_kind", sa.String(16), comment="归属类别"),
    sa.Column("owner_id", sa.String(255), comment="稳定用户标识"),
    sa.CheckConstraint(
        "(owner_kind IS NULL AND owner_id IS NULL) OR "
        "(owner_kind IS NOT NULL AND owner_id IS NOT NULL AND owner_kind IN ('user','development') "
        "AND length(owner_id) BETWEEN 1 AND 255)", name="owner",
    ),
    comment="会话控制记录",
)
sa.Index("idx_t_session_owner_updated", sessions.c.created_by, sessions.c.owner_kind, sessions.c.owner_id,
         sessions.c.is_deleted, sessions.c.updated_at, sessions.c.id)
runs = sa.Table(
    "t_run",
    metadata,
    *audit(),
    sa.Column("session_id", row_id, nullable=False, comment="所属会话行标识"),
    sa.Column("run_no", sa.String(64), unique=True, nullable=False, comment="公开运行标识"),
    sa.Column("input", sa.Text, nullable=False, comment="本次输入"),
    sa.Column("input_msg_id", sa.String(64), nullable=False, unique=True, comment="输入消息标识"),
    sa.Column("queue_item_id", sa.String(128), comment="SDK 队列项标识"),
    sa.Column("reply_ids", json_type, nullable=False, comment="按顺序去重的回复标识"),
    sa.Column("base_run_id", row_id, comment="本次起点的运行行标识"),
    sa.Column("retry_of_run_id", row_id, comment="原尝试的运行行标识"),
    sa.Column("original_run_id", row_id, comment="原始运行行标识，空表示自身"),
    sa.Column("business_context", json_type, comment="业务上下文"),
    sa.Column("output_type", sa.Text, comment="本次选择的输出类型名"),
    sa.Column("structured_output", json_type, comment="成功交付的结构化终稿"),
    sa.Column("knowledge_delivery", json_type, comment="已核验的正文、知识引用与私有来源"),
    sa.Column("success_state", json_type, comment="成功确认时的完整 SDK 状态"),
    sa.Column("access_manifest", json_type, comment="成功状态复用所需的授权依据"),
    sa.Column("status", sa.SmallInteger, nullable=False, comment="运行状态编码"),
    sa.Column("internal_reason", sa.String(64), comment="私有终态原因"),
    sa.CheckConstraint("internal_reason IS NULL OR internal_reason = 'budget_exceeded'", name="internal_reason"),
    sa.Column("error_code", sa.String(64), comment="公开错误分类"),
    sa.Column("error_message", sa.Text, comment="可展示的错误原因"),
    sa.Column("finished_at", sa.DateTime(timezone=True), comment="运行结束时间"),
    sa.CheckConstraint("status IN (1,2,3,4,5,6,7)", name="status"),
    comment="每次受理的执行尝试",
)
sa.Index("idx_t_run_session_id_id", runs.c.session_id, runs.c.id)
active = runs.c.status.in_([1, 2, 3])
sa.Index("uk_t_run_active", runs.c.session_id, unique=True, postgresql_where=active, sqlite_where=active)

events = sa.Table(
    "log_session_event",
    metadata,
    *audit(),
    sa.Column("session_id", row_id, nullable=False, comment="所属会话行标识"),
    sa.Column("run_id", row_id, nullable=False, comment="所属运行行标识"),
    sa.Column("seq", sa.BigInteger, nullable=False, comment="会话内事件序号"),
    sa.Column("event_type", sa.String(32), nullable=False, comment="公开事件类型"),
    sa.Column("payload", json_type, nullable=False, comment="事件增量及内容块关联"),
    sa.Column("boot_id", sa.String(64), comment="来源进程启动标识"),
    sa.Column("source_entry_id", sa.String(128), comment="来源事件标识"),
    sa.UniqueConstraint("session_id", "seq", name="uk_log_session_event_seq"),
    sa.UniqueConstraint("session_id", "boot_id", "source_entry_id", name="uk_log_session_event_source"),
    comment="已提交的可恢复会话事件",
)

fragments = sa.Table(
    "t_context_fragment",
    metadata,
    *audit(),
    sa.Column("session_id", row_id, nullable=False, comment="所属会话行标识"),
    sa.Column("run_id", row_id, nullable=False, comment="写入运行行标识"),
    sa.Column("ref", sa.String(64), nullable=False, comment="内部引用"),
    sa.Column("part_no", sa.Integer, nullable=False, comment="片段序号"),
    sa.Column("start_at", sa.Integer, nullable=False, comment="起始位置"),
    sa.Column("length", sa.Integer, nullable=False, comment="字符或记录数"),
    sa.Column("kind", sa.String(4), nullable=False, comment="片段类型"),
    sa.Column("payload", sa.Text, nullable=False, comment="获准的单条记录或文本段"),
    sa.UniqueConstraint("session_id", "run_id", "ref", "part_no", name="uk_t_context_fragment_part"),
    sa.CheckConstraint("part_no >= 0 AND start_at >= 0 AND length >= 0", name="position"),
    sa.CheckConstraint("kind IN ('text', 'json')", name="kind"),
    comment="成功运行卸载的上下文片段",
)
sa.Index("idx_t_context_fragment_session_id_id", fragments.c.session_id, fragments.c.id)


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
    sa.Column("operation_id", sa.String(128), comment="逻辑写入标识"),
    sa.Column("original_run_no", sa.String(64), comment="原始运行标识"),
    sa.Column("effect", sa.String(16), comment="读写属性"),
    sa.Column("confirmation_mode", sa.String(16), comment="确认策略"),
    sa.Column("dispatch_reserved_at", sa.DateTime(timezone=True), comment="派发预留时间"),
    sa.Column("evidence_source", sa.String(64), comment="执行证据来源"),
    sa.Column("related_invocation_id", sa.String(128), comment="核实目标调用标识"),
    sa.CheckConstraint("effect IN ('read','write')", name="effect"),
    sa.CheckConstraint("confirmation_mode IN ('direct','confirm')", name="mode"),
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
    sa.CheckConstraint("owner_kind IN ('user','development','service')", name="owner"),
    sa.CheckConstraint("\"authorization\" IN ('not_checked','allowed','denied','unavailable')", name="authorization"),
    sa.CheckConstraint("dispatch IN ('not_sent','uncertain','dispatched')", name="dispatch"),
    sa.CheckConstraint("outcome IN ('pending','not_executed','success','failed','unknown')", name="outcome"),
    sa.CheckConstraint("duration_ms >= 0", name="duration"),
    comment="独立保留的受限工具调用审计",
)
sa.Index("idx_log_tool_audit_run", audits.c.created_by, audits.c.run_no, audits.c.id)
sa.Index("idx_log_tool_audit_operation", audits.c.created_by, audits.c.operation_id)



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

# Keep the predicate literal so SQLite and PostgreSQL can both plan a partial index.
projection = sa.text("event_type NOT IN ('thinking.part.v1', 'thinking.delta')")
projection_index = sa.Index("idx_session_projection", events.c.session_id, events.c.seq,
                            sqlite_where=projection, postgresql_where=projection)

thinking_segments = sa.Table(
    "t_thinking_segment", metadata, *audit(),
    sa.Column("session_id", row_id, nullable=False, comment="所属会话"),
    sa.Column("run_id", row_id, sa.ForeignKey(runs.c.id), nullable=False, comment="所属运行"),
    sa.Column("reply_id", sa.String(128), nullable=False, comment="回复"),
    sa.Column("block_index", sa.Integer, nullable=False, comment="分段编号"),
    sa.Column("start_seq", sa.BigInteger, nullable=False, comment="开始序号"),
    sa.Column("end_seq", sa.BigInteger, comment="正常结束序号"),
    sa.Column("duration_ms", sa.BigInteger, comment="有效耗时"),
    sa.Column("proof", sa.String(132), comment="本次核验请求指纹和策略版本"),
    sa.Column("through", sa.BigInteger, nullable=False, comment="最后提交的批号"),
    sa.Column("byte_count", sa.BigInteger, nullable=False, comment="正文总字节"),
    sa.Column("expires_at", sa.BigInteger, nullable=False, comment="到期 UTC 毫秒"),
    sa.Column("cleaned_seq", sa.BigInteger, comment="已清理的最大事件序号"),
    sa.UniqueConstraint("run_id", "reply_id", "block_index", name="uk_thinking_segment_block"),
    comment="获准原生推理段及保留期限",
)
sa.Index("idx_thinking_session", thinking_segments.c.session_id, thinking_segments.c.start_seq)
sa.Index("idx_thinking_expiry", thinking_segments.c.expires_at, thinking_segments.c.id,
         sqlite_where=thinking_segments.c.cleaned_seq.is_(None),
         postgresql_where=thinking_segments.c.cleaned_seq.is_(None))

thinking_parts = sa.Table(
    "t_thinking_part", metadata, *audit(),
    sa.Column("session_id", row_id, nullable=False, comment="所属会话"),
    sa.Column("segment_id", row_id, sa.ForeignKey(thinking_segments.c.id, ondelete="CASCADE"),
              nullable=False, comment="思考段"),
    sa.Column("n", sa.BigInteger, nullable=False, comment="连续批号"),
    sa.Column("seq", sa.BigInteger, nullable=False, comment="会话事件序号"),
    sa.Column("text", sa.Text, nullable=False, comment="限时正文"),
    sa.Column("byte_count", sa.Integer, nullable=False, comment="UTF-8 字节数"),
    sa.UniqueConstraint("segment_id", "n", name="uk_thinking_segment_part"),
    sa.UniqueConstraint("session_id", "seq", name="uk_thinking_session_seq"),
    comment="可单独清理的思考正文批次",
)
