"""Keep revision one immutable, including its create_all table set."""
import sqlalchemy as sa

from . import v1

metadata = sa.MetaData(schema="light_app")
for table in v1.metadata.sorted_tables:
    table.to_metadata(metadata)

identities = sa.Table(
    "xinjing_identity", metadata,
    sa.Column("id", v1.number, primary_key=True),
    sa.Column("issuer", sa.Text, nullable=False),
    sa.Column("subject", sa.Text, nullable=False),
    sa.Column("first_seen_at", v1.timestamp, nullable=False),
    sa.Column("member_id", v1.number, sa.ForeignKey("light_app.member.id"), unique=True),
    sa.UniqueConstraint("issuer", "subject"),
)

ticket_jtis = sa.Table(
    "xinjing_ticket_jti", metadata,
    sa.Column("app_id", sa.String(128), primary_key=True),
    sa.Column("environment", sa.String(32), primary_key=True),
    sa.Column("issuer", sa.String(32), primary_key=True),
    sa.Column("jti", sa.String(512), primary_key=True),
    sa.Column("expires_at", v1.timestamp, nullable=False),
    sa.Column("consumed_at", v1.timestamp, nullable=False),
    sa.CheckConstraint("issuer = 'xinjing'"),
    sa.CheckConstraint(sa.column("jti").regexp_match(r"\S")),
    sa.Index("ix_xinjing_ticket_jti_expires", "app_id", "environment", "expires_at"),
)
# Attach the index to the copy so light_0001 still creates the original table.
_sessions = metadata.tables[v1.sessions.key].c
session_expiry = sa.Index("ix_login_session_expires", _sessions.app_id, _sessions.environment, _sessions.expires_at)


def install(conn):
    identities.create(conn)


def install_ticket_cleanup(conn):
    ticket_jtis.create(conn)
    session_expiry.create(conn)
