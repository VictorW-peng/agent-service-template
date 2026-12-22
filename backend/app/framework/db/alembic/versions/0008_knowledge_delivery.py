"""Preserve the verified answer even after temporary answer events expire."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0008_knowledge_delivery"
down_revision = "0007_run_observation"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("t_run", sa.Column(
        "knowledge_delivery", JSONB(none_as_null=True).with_variant(sa.JSON(none_as_null=True), "sqlite"),
        comment="已核验的正文、知识引用与私有来源",
    ), schema="agent_app")


def downgrade():
    # Block new deliveries between the check and DROP, including zero-citation explanations.
    op.execute("""
        DO $migration$
        BEGIN
            IF to_regclass('agent_app.t_run') IS NOT NULL THEN
                LOCK TABLE agent_app.t_run IN ACCESS EXCLUSIVE MODE;
                IF EXISTS (SELECT 1 FROM agent_app.t_run WHERE knowledge_delivery IS NOT NULL) THEN
                    RAISE EXCEPTION 'Cannot downgrade with knowledge delivery records';
                END IF;
                ALTER TABLE agent_app.t_run DROP COLUMN knowledge_delivery;
            END IF;
        END
        $migration$
    """)
