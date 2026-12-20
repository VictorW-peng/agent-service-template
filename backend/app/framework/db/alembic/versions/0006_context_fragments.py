"""Join the existing session-access and context-fragment histories.

Both branches shipped to development databases. Alembic runs whichever
parent is missing before merging their version rows. The existing 0006
identifier also remains valid for databases already containing both changes.
"""

revision = "0006_context_fragments"
down_revision = ("0005_session_access", "0005_context_fragments")
branch_labels = None
depends_on = None


def upgrade():
    pass


def downgrade():
    pass
