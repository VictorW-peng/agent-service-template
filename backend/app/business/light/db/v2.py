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


def install(conn):
    identities.create(conn)
