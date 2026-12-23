"""MCP-05 binds an approval to one delegated write before SDK conversion."""
import os
import time
from dataclasses import dataclass, field
from hashlib import sha256
from uuid import uuid4

import jwt

from ..extensions import ConfirmationGrant
from ..runtime.contracts import Owner, canonical_json
from ..tools.nacos import Binding


def confirmation_grant(binding: Binding, name: str, owner: Owner, operation_id: str,
                       arguments: dict) -> ConfirmationGrant:
    raw = canonical_json(arguments).encode("utf-8")
    return ConfirmationGrant(
        issuer=binding.issuer, ttl_seconds=binding.ttl_seconds, audience=binding.policies[name].audience,
        subject=owner.user_id, app=owner.app_id, tool=name, operation_id=operation_id,
        args_digest="sha256:" + sha256(raw).hexdigest(),
    )


@dataclass(frozen=True)
class StandardSigner:
    secret: str = field(repr=False)

    async def sign(self, grant: ConfirmationGrant) -> str:
        issued = int(time.time())
        claims = {
            "typ": "confirmation", "iss": grant.issuer, "aud": grant.audience,
            "sub": grant.subject, "app": grant.app, "tool": grant.tool,
            "operation_id": grant.operation_id, "args_digest": grant.args_digest,
            "jti": uuid4().hex, "decision": "approved", "iat": issued, "exp": issued + grant.ttl_seconds,
        }
        return jwt.encode(claims, self.secret, algorithm="HS256")


def standard_signer() -> StandardSigner | None:
    secret = os.getenv("MCP_DELEGATION_SECRET", "")
    return StandardSigner(secret) if len(secret.strip()) >= 32 else None
