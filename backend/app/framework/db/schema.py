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
    sa.Column("success_state", json_type, comment="成功确认时的完整 SDK 状态"),
    sa.Column("access_manifest", json_type, comment="成功状态复用所需的授权依据"),
    sa.Column("status", sa.SmallInteger, nullable=False, comment="运行状态编码"),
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
