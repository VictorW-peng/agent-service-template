"""Use the contract's audit timestamp defaults on existing application tables."""

import sqlalchemy as sa
from alembic import op

revision = "0002_audit_defaults"
down_revision = "0001_runs"
branch_labels = None
depends_on = None

TABLES = ("t_session", "t_run", "log_session_event")


def upgrade():
    for table in TABLES:
        for column in ("created_at", "updated_at"):
            op.alter_column(table, column, schema="agent_app", server_default=sa.text("CURRENT_TIMESTAMP"))


def downgrade():
    for table in TABLES:
        op.execute(
            f"ALTER TABLE IF EXISTS agent_app.{table} "
            "ALTER COLUMN created_at SET DEFAULT now(), "
            "ALTER COLUMN updated_at SET DEFAULT now()"
        )
