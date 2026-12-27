# Adapted from PY1 system/xinjing_ticket.py
"""Only deployment settings select the key, audience and resource."""
import json
import re
from datetime import datetime

import jwt

MAX_SUBJECT_BYTES = 1024  # Application storage limit, independent of the wire ticket size.


def _unique(pairs: list[tuple]) -> dict:
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("ambiguous JSON")
    return obj


def confirmation(value: str) -> str:
    """Only reject malformed input. Compare the original value under the pending row lock."""
    if not value.strip() or "\x00" in value:
        raise ValueError("invalid subject")
    return value


def subject(value: str) -> str:
    if not value or value != value.strip() or "\x00" in value or len(value.encode("utf-8")) > MAX_SUBJECT_BYTES:
        raise ValueError("invalid subject")
    return value


def verify(config, token: str, now: datetime) -> str:
    if len(token) > 8192 or not re.fullmatch(r"[\w-]+\.[\w-]+\.[\w-]+", token, flags=re.ASCII):
        raise ValueError("invalid ticket")
    header, payload, _ = token.split(".")
    meta = json.loads(jwt.utils.base64url_decode(header).decode("utf-8"), object_pairs_hook=_unique)
    if (
        not isinstance(meta, dict)
        or meta.get("alg") != "RS256"
        or meta.get("typ") != "xj-app+jwt"
        or meta.get("kid") != config.kid
        or {"zip", "crit", "b64"}.intersection(meta)
    ):
        raise ValueError("invalid header")
    claims = jwt.decode(
        token,
        config.public_key,
        algorithms=["RS256"],
        audience=config.audience,
        issuer="xinjing",
        options={
            "require": ["sub", "jti", "iat", "exp", "resource_code"],
            "strict_aud": True,
            # 下方统一用应用 UTC 时钟判断，拒绝隐式类型转换。
            "verify_exp": False,
            "verify_iat": False,
            "verify_nbf": False,
        },
    )
    json.loads(jwt.utils.base64url_decode(payload).decode("utf-8"), object_pairs_hook=_unique)
    if (
        claims["resource_code"] != config.resource_code
        or not isinstance(claims["jti"], str)
        or not claims["jti"].strip()
        or not isinstance(claims["sub"], str)
        or any(type(claims[k]) is not int for k in ("iat", "exp", "nbf") if k in claims)
        or any(not -(2**63) <= claims[k] < 2**63 for k in ("iat", "exp"))
        or not claims["iat"] <= now.timestamp() < claims["exp"]
        or claims.get("nbf", claims["iat"]) > now.timestamp()
    ):
        raise ValueError("invalid claims")
    return subject(claims["sub"])
