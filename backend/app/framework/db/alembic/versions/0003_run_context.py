"""Keep each retry linked to its original question and reserve business context."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

from app.framework.db.errors import DatabaseStartupError

revision = "0003_run_context"
down_revision = "0002_audit_defaults"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("t_run", sa.Column(
        "original_run_id", sa.BigInteger(), comment="原始运行行标识，空表示自身"
    ), schema="agent_app")
    op.add_column("t_run", sa.Column(
        "business_context", JSONB().with_variant(sa.JSON(), "sqlite"), comment="业务上下文"
    ), schema="agent_app")

    # A retry has only one parent. Cycles are unreachable from these roots.
    op.execute("""
        WITH RECURSIVE origins(id, session_id, root_id) AS (
            SELECT r.id, r.session_id, r.id
            FROM agent_app.t_run r JOIN agent_app.t_session s ON s.id = r.session_id
            WHERE s.is_deleted = 0 AND r.retry_of_run_id IS NULL
            UNION ALL
            SELECT r.id, r.session_id, o.root_id
            FROM agent_app.t_run r JOIN origins o
              ON r.retry_of_run_id = o.id AND r.session_id = o.session_id
        )
        UPDATE agent_app.t_run AS target SET original_run_id = o.root_id
        FROM origins o WHERE target.id = o.id AND o.id <> o.root_id
    """)

    invalid = op.get_bind().scalar(sa.text("""
        SELECT 1 FROM agent_app.t_run r JOIN agent_app.t_session s ON s.id = r.session_id
        WHERE s.is_deleted = 0 AND r.retry_of_run_id IS NOT NULL AND r.original_run_id IS NULL
        LIMIT 1
    """))
    if invalid:
        raise DatabaseStartupError(
            "agent_app migration 0003_run_context failed: retry chain has a missing parent, "
            "cross-session reference or cycle"
        )


def downgrade():
    op.execute("ALTER TABLE IF EXISTS agent_app.t_run DROP COLUMN IF EXISTS business_context")
    op.execute("ALTER TABLE IF EXISTS agent_app.t_run DROP COLUMN IF EXISTS original_run_id")
