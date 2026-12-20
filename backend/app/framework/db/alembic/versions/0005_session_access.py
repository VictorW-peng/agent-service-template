"""Keep legacy sessions unowned and reserve reuse permissions for successful runs."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0005_session_access"
down_revision = "0004_run_results"
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table("t_session", schema="agent_app") as batch:
        batch.add_column(sa.Column("owner_kind", sa.String(16), comment="归属类别"))
        batch.add_column(sa.Column("owner_id", sa.String(255), comment="稳定用户标识"))
        batch.create_check_constraint(
            "ck_t_session_owner",
            "(owner_kind IS NULL AND owner_id IS NULL) OR "
            "(owner_kind IS NOT NULL AND owner_id IS NOT NULL AND owner_kind IN ('user','development') "
            "AND length(owner_id) BETWEEN 1 AND 255)",
        )
        batch.create_index("idx_t_session_owner_updated", [
            "created_by", "owner_kind", "owner_id", "is_deleted", "updated_at", "id",
        ])
    op.add_column("t_run", sa.Column(
        "access_manifest", JSONB(none_as_null=True).with_variant(sa.JSON(none_as_null=True), "sqlite"),
        comment="成功状态复用所需的授权依据",
    ), schema="agent_app")


def downgrade():
    op.execute("ALTER TABLE IF EXISTS agent_app.t_run DROP COLUMN IF EXISTS access_manifest")
    op.execute("DROP INDEX IF EXISTS agent_app.idx_t_session_owner_updated")
    op.execute("ALTER TABLE IF EXISTS agent_app.t_session DROP CONSTRAINT IF EXISTS ck_t_session_owner")
    op.execute("ALTER TABLE IF EXISTS agent_app.t_session DROP COLUMN IF EXISTS owner_id")
    op.execute("ALTER TABLE IF EXISTS agent_app.t_session DROP COLUMN IF EXISTS owner_kind")
