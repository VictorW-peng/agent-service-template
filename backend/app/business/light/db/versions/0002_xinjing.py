"""One application identity per issuer and subject, pending until bound."""
from alembic import op

from app.business.light.db.v2 import install

revision = "light_0002"
down_revision = "light_0001"


def upgrade():
    install(op.get_bind())
