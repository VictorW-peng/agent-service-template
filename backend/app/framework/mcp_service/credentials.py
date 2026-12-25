"""Credential verification and canonical argument digesting for embedded MCP calls."""
from __future__ import annotations

import time
from collections.abc import Callable, Mapping
from hashlib import sha256
from typing import Any

import jwt
from jwt.exceptions import InvalidTokenError

from ..runtime.contracts import canonical_json
from ..runtime.errors import valid_public_text
from .declarations import MCPPrincipal, SubjectKind


class DelegationError(Exception):
    """Raised when an inbound app/delegation credential is missing or invalid."""


def arguments_digest(raw_args: Mapping[str, Any]) -> str:
    """Compute canonical UTF-8 JSON SHA-256 digest matching StandardSigner."""
    if not isinstance(raw_args, Mapping):
        raise ValueError("raw_args must be a mapping")
    try:
        encoded = canonical_json(dict(raw_args)).encode("utf-8")
    except (TypeError, ValueError, RecursionError) as exc:
        raise ValueError("raw_args must be valid finite JSON") from exc
    return "sha256:" + sha256(encoded).hexdigest()


def _valid_compact_jwt(token: object) -> str:
    if type(token) is not str or not token or not token.isascii():
        raise DelegationError("invalid token")
    if any(char.isspace() or ord(char) < 32 or ord(char) == 127 for char in token):
        raise DelegationError("invalid token")
    parts = token.split(".")
    if len(parts) != 3 or any(not part for part in parts):
        raise DelegationError("invalid token")
    return token


def _decode_hs256_claims(
    token: object,
    *,
    secret: str,
    required_claims: tuple[str, ...],
    error_cls: type[Exception] = DelegationError,
) -> dict[str, Any]:
    try:
        compact = _valid_compact_jwt(token)
        header = jwt.get_unverified_header(compact)
        if not isinstance(header, dict) or header.get("alg") != "HS256":
            raise error_cls("unsupported algorithm")
        claims = jwt.decode(
            compact,
            secret,
            algorithms=["HS256"],
            options={
                "verify_signature": True,
                "verify_exp": False,
                "verify_nbf": False,
                "verify_iat": False,
                "verify_aud": False,
                "verify_iss": False,
                "require": list(required_claims),
            },
        )
    except error_cls:
        raise
    except (InvalidTokenError, ValueError, TypeError) as exc:
        raise error_cls("invalid token") from exc
    if not isinstance(claims, dict):
        raise error_cls("invalid claims")
    return claims


def _require_claim_text(
    claims: Mapping[str, Any],
    key: str,
    *,
    max_length: int = 255,
    error_cls: type[Exception] = DelegationError,
) -> str:
    value = claims.get(key)
    if type(value) is not str or not valid_public_text(value) or value != value.strip() or len(value) > max_length:
        raise error_cls(f"invalid {key}")
    return value


def _validate_time_window(
    claims: Mapping[str, Any],
    *,
    now: float,
    max_ttl_seconds: int,
    clock_skew_seconds: int,
    error_cls: type[Exception] = DelegationError,
) -> tuple[int, int]:
    iat = claims.get("iat")
    exp = claims.get("exp")
    if type(iat) is not int or type(exp) is not int:
        raise error_cls("iat and exp must be integers")
    if exp <= iat or (exp - iat) > max_ttl_seconds:
        raise error_cls("invalid token ttl")
    if iat > now + clock_skew_seconds:
        raise error_cls("token issued in the future")
    if now >= exp + clock_skew_seconds:
        raise error_cls("token expired")
    if "nbf" in claims:
        nbf = claims["nbf"]
        if type(nbf) is not int or now + clock_skew_seconds < nbf:
            raise error_cls("token not yet valid")
    return iat, exp


class HS256DelegationVerifier:
    """Strict HS256 verifier for inbound params._meta['app/delegation'] tokens."""

    def __init__(
        self,
        *,
        secret: str,
        audience: str,
        allowed_issuers: tuple[str, ...],
        max_ttl_seconds: int,
        clock_skew_seconds: int,
        clock: Callable[[], float] = time.time,
    ) -> None:
        if type(secret) is not str or len(secret.strip()) < 32:
            raise ValueError("secret must be at least 32 characters")
        if not valid_public_text(audience):
            raise ValueError("audience must be a non-empty string")
        if not allowed_issuers or any(not valid_public_text(iss) for iss in allowed_issuers):
            raise ValueError("allowed_issuers must be non-empty")
        self._secret = secret
        self._audience = audience.strip()
        self._allowed_issuers = frozenset(iss.strip() for iss in allowed_issuers)
        self._max_ttl_seconds = max_ttl_seconds
        self._clock_skew_seconds = clock_skew_seconds
        self._clock = clock

    def verify(self, token: str) -> MCPPrincipal:
        claims = _decode_hs256_claims(
            token,
            secret=self._secret,
            required_claims=("typ", "iss", "aud", "sub", "sub_type", "app", "iat", "exp"),
            error_cls=DelegationError,
        )
        if claims.get("typ") != "delegation":
            raise DelegationError("invalid typ")
        issuer = _require_claim_text(claims, "iss")
        if issuer not in self._allowed_issuers:
            raise DelegationError("issuer not allowed")
        audience = _require_claim_text(claims, "aud")
        if audience != self._audience:
            raise DelegationError("audience mismatch")
        subject_id = _require_claim_text(claims, "sub")
        sub_type = claims.get("sub_type")
        if type(sub_type) is not str or sub_type not in (SubjectKind.USER.value, SubjectKind.SERVICE.value):
            raise DelegationError("invalid sub_type")
        application_id = _require_claim_text(claims, "app")
        _validate_time_window(
            claims,
            now=self._clock(),
            max_ttl_seconds=self._max_ttl_seconds,
            clock_skew_seconds=self._clock_skew_seconds,
            error_cls=DelegationError,
        )
        raw_scopes = claims.get("scopes", [])
        if type(raw_scopes) is not list:
            raise DelegationError("scopes must be a list")
        scopes: set[str] = set()
        for item in raw_scopes:
            if type(item) is not str or not valid_public_text(item) or item != item.strip() or len(item) > 255:
                raise DelegationError("invalid scope entry")
            scopes.add(item)
        return MCPPrincipal(
            subject_kind=SubjectKind(sub_type),
            subject_id=subject_id,
            application_id=application_id,
            scopes=frozenset(scopes),
        )


__all__ = [
    "DelegationError",
    "HS256DelegationVerifier",
    "arguments_digest",
]
