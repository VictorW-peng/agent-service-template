"""Maintenance work orders and per-run receipts."""
from alembic import op
import sqlalchemy as sa


revision = "0001_orders"
down_revision = None


def upgrade():
    op.create_table(
        "work_orders",
        sa.Column("order_id", sa.Text, primary_key=True),
        sa.Column("original_run_id", sa.Text, nullable=False),
        sa.Column("workshop_id", sa.Text, nullable=False),
        sa.Column("device_id", sa.Text, nullable=False),
        sa.Column("operation", sa.Text, nullable=False),
        sa.UniqueConstraint("original_run_id", "workshop_id", "device_id", "operation"),
        schema="equipment",
    )
    op.create_table(
        "order_attempts",
        sa.Column("run_id", sa.Text, primary_key=True),
        sa.Column("order_id", sa.Text, sa.ForeignKey("equipment.work_orders.order_id"), nullable=False),
        schema="equipment",
    )


def downgrade():
    op.drop_table("order_attempts", schema="equipment")
    op.drop_table("work_orders", schema="equipment")
