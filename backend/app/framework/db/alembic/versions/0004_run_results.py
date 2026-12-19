"""Store per-run output type and structured result."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0004_run_results"
down_revision = "0003_run_context"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("t_run", sa.Column(
        "output_type", sa.Text(), nullable=True, comment="本次选择的输出类型名"
    ), schema="agent_app")
    op.add_column("t_run", sa.Column(
        "structured_output", JSONB(none_as_null=True).with_variant(sa.JSON(none_as_null=True), "sqlite"),
        nullable=True, comment="成功交付的结构化终稿"
    ), schema="agent_app")


def downgrade():
    op.execute("ALTER TABLE IF EXISTS agent_app.t_run DROP COLUMN IF EXISTS structured_output")
    op.execute("ALTER TABLE IF EXISTS agent_app.t_run DROP COLUMN IF EXISTS output_type")

