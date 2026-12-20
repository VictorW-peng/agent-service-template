"""Keep model-visible offloaded data in the same transaction as the success snapshot."""
import sqlalchemy as sa
from alembic import op

revision = "0006_context_fragments"
down_revision = "0005_session_access"
branch_labels = None
depends_on = None


def upgrade():
    row_id = sa.BigInteger().with_variant(sa.Integer(), "sqlite")
    op.create_table(
        "t_context_fragment",
        sa.Column("id", row_id, primary_key=True, comment="内部行标识"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.text("CURRENT_TIMESTAMP"), comment="创建时间"),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.text("CURRENT_TIMESTAMP"), comment="最后修改时间"),
        sa.Column("created_by", sa.String(64), nullable=False, comment="创建应用"),
        sa.Column("updated_by", sa.String(64), nullable=False, comment="修改应用"),
        sa.Column("is_deleted", sa.SmallInteger, nullable=False, server_default="0", comment="逻辑删除标志"),
        sa.CheckConstraint("is_deleted IN (0,1)", name="ck_t_context_fragment_deleted"),
        sa.Column("session_id", row_id, nullable=False, comment="所属会话行标识"),
        sa.Column("run_id", row_id, nullable=False, comment="写入运行行标识"),
        sa.Column("ref", sa.String(64), nullable=False, comment="内部引用"),
        sa.Column("part_no", sa.Integer, nullable=False, comment="片段序号"),
        sa.Column("start_at", sa.Integer, nullable=False, comment="起始位置"),
        sa.Column("length", sa.Integer, nullable=False, comment="字符或记录数"),
        sa.Column("kind", sa.String(4), nullable=False, comment="片段类型"),
        sa.Column("payload", sa.Text, nullable=False, comment="获准的单条记录或文本段"),
        sa.UniqueConstraint("session_id", "run_id", "ref", "part_no", name="uk_t_context_fragment_part"),
        sa.CheckConstraint("part_no >= 0 AND start_at >= 0 AND length >= 0", name="ck_t_context_fragment_position"),
        sa.CheckConstraint("kind IN ('text', 'json')", name="ck_t_context_fragment_kind"),
        comment="成功运行卸载的上下文片段",
        schema="agent_app",
    )
    op.create_index("idx_t_context_fragment_session_id_id", "t_context_fragment",
                    ["session_id", "id"], schema="agent_app")


def downgrade():
    op.execute("DROP TABLE IF EXISTS agent_app.t_context_fragment")
