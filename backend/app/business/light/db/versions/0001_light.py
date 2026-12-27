"""Create only the application-owned tables and fixed roles."""
from alembic import op

from app.business.light.db.v1 import install

revision = "light_0001"
down_revision = None


def upgrade():
    install(op.get_bind())
