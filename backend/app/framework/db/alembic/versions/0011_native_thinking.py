"""Store short-lived native text separately from permanent session events."""
import sqlalchemy as sa
from alembic import op

revision = "0011_native_thinking"
down_revision = "0010_embedded_mcp_service"
branch_labels = depends_on = None

metadata = sa.MetaData(
    schema="agent_app",
    naming_convention={
        "pk": "pk_%(table_name)s",
        "uq": "uk_%(table_name)s_%(column_0_name)s",
        "ck": "ck_%(table_name)s_%(constraint_name)s",
    },
)
row_id = sa.BigInteger().with_variant(sa.Integer(), "sqlite")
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


runs = sa.Table("t_run", metadata, sa.Column("id", row_id, primary_key=True))
events = sa.Table("log_session_event", metadata, sa.Column("session_id", row_id), sa.Column("seq", sa.BigInteger))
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


def upgrade():
    connection = op.get_bind()
    thinking_segments.create(connection)
    thinking_parts.create(connection)
    projection_index.create(connection)
    if connection.dialect.name == "sqlite":
        op.execute("""UPDATE agent_app.log_session_event SET payload =
            json_set(payload, '$.restricted_delivery', json('true'), '$.requires_reuse', json('true'))
            WHERE event_type='run.accepted' AND run_id IN (SELECT run_id FROM agent_app.log_session_event
            WHERE event_type='thinking.delta' AND json_extract(payload,'$.restricted_delivery')=1)""")
        return
    op.execute("""UPDATE agent_app.log_session_event SET payload =
        payload || jsonb_build_object('restricted_delivery', true, 'requires_reuse', true)
        WHERE event_type='run.accepted' AND run_id IN
        (SELECT run_id FROM agent_app.log_session_event WHERE event_type='thinking.delta'
        AND payload->>'restricted_delivery'='true')""")


def downgrade():
    # Empty installations can be removed. Live references require the compatible reader.
    conn = op.get_bind()
    if conn.dialect.name == "postgresql":
        op.execute("""DO $migration$
        BEGIN
            IF to_regclass('agent_app.t_thinking_segment') IS NOT NULL THEN
                IF EXISTS (SELECT 1 FROM agent_app.t_thinking_segment) THEN
                    RAISE EXCEPTION 'retain compatible thinking reader and expiration task';
                END IF;
            END IF;
        END
        $migration$""")
    elif conn.execute(sa.text("SELECT 1 FROM agent_app.t_thinking_segment LIMIT 1")).first():
        raise RuntimeError("Retain compatible thinking reader and expiration task")
    op.drop_index(projection_index.name, table_name=events.name, schema="agent_app", if_exists=True)
    op.drop_table(thinking_parts.name, schema="agent_app", if_exists=True)
    op.drop_table(thinking_segments.name, schema="agent_app", if_exists=True)
