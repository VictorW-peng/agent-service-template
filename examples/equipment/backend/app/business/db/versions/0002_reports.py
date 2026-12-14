"""Archive each attempt independently of the session lifetime."""
from alembic import op
import sqlalchemy as sa

revision = "0002_reports"
down_revision = "0001_orders"


def upgrade():
    op.create_table(
        "reports",
        sa.Column("run_id", sa.Text, primary_key=True),
        sa.Column("original_run_id", sa.Text, nullable=False),
        sa.Column("session_id", sa.Text, nullable=False),
        sa.Column("workshop_id", sa.Text, nullable=False),
        sa.Column("device_id", sa.Text, nullable=False),
        sa.Column("answer", sa.Text, nullable=False),
        sa.Column("order_id", sa.Text, sa.ForeignKey("equipment.work_orders.order_id")),
        schema="equipment",
    )


def downgrade():
    op.drop_table("reports", schema="equipment")
