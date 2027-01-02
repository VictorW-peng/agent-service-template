"""The light application shares the service engine, never its runtime tables."""
from pathlib import Path

from app.extensions import BusinessSchema, TableGrant
from .v1 import audit, member, member_role, role, role_permission, sessions
from .v2 import identities, metadata, ticket_jtis

schema = BusinessSchema(
    name="light_app",
    metadata=metadata,
    versions=Path(__file__).parent / "versions",
    grants={
        "member": TableGrant(("SELECT", "INSERT", "UPDATE"), ("id",)),
        # SELECT FOR UPDATE serializes edits even for roles with no current links.
        "role": TableGrant(("SELECT", "INSERT", "UPDATE"), ("id",)),
        "member_role": TableGrant(("SELECT", "INSERT", "DELETE")),
        "role_permission": TableGrant(("SELECT", "INSERT", "DELETE")),
        "login_session": TableGrant(("SELECT", "INSERT", "UPDATE", "DELETE")),
        "application_audit": TableGrant(("INSERT",), ("id",)),
        "xinjing_identity": TableGrant(("SELECT", "INSERT", "UPDATE"), ("id",)),
        "xinjing_ticket_jti": TableGrant(("SELECT", "INSERT", "DELETE")),
    },
)
