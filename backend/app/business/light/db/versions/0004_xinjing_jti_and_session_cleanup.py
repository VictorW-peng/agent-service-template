"""Track consumed Xinjing tickets and index scoped expiry cleanup."""
from alembic import op

from app.business.light.db.v2 import install_ticket_cleanup

revision = "light_0004"
down_revision = "light_0003"


def upgrade():
    install_ticket_cleanup(op.get_bind())
