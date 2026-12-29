"""Reserve member 1 transactionally without consuming or rewinding any sequence."""
from alembic import op
from sqlalchemy import text

revision = "light_0003"
down_revision = "light_0002"


def upgrade():
    conn = op.get_bind()
    if conn.dialect.name != "postgresql":
        raise RuntimeError("Member reservation requires PostgreSQL")
    conn.execute(text("LOCK TABLE light_app.member IN ACCESS EXCLUSIVE MODE"))
    valid = conn.scalar(text("""
        SELECT seqincrement=1 AND NOT seqcycle AND seqmin=1 AND seqcache=1
        FROM pg_sequence WHERE seqrelid=pg_get_serial_sequence('light_app.member','id')::regclass
        AND seqrelid='light_app.member_id_seq'::regclass
    """))
    if not valid:
        raise RuntimeError("Unexpected member sequence")
    next_id = conn.scalar(text("SELECT last_value + is_called::int FROM light_app.member_id_seq"))
    maximum = conn.scalar(text("SELECT max(id) FROM light_app.member"))
    if maximum is not None:
        if next_id <= maximum or not conn.scalar(text("""
            SELECT EXISTS (SELECT FROM light_app.member m JOIN light_app.member_role mr ON mr.member_id=m.id
                           WHERE m.id=1 AND m.enabled AND mr.role_id=1)
        """)):
            raise RuntimeError("Existing members require independent verification")
    if next_id == 1:
        conn.execute(text("ALTER SEQUENCE light_app.member_id_seq RESTART WITH 2"))
