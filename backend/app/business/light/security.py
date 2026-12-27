"""PY1 scrypt password format and independent opaque login credentials."""
import base64
import hashlib
import hmac
import re
import secrets

PREFIX = "scrypt$16384$8$1$"


def _encode(value: bytes) -> str:
    return base64.urlsafe_b64encode(value).decode("ascii").rstrip("=")


def _derive(password: str, salt: bytes) -> str:
    value = hashlib.scrypt(password.encode(), salt=salt, n=16384, r=8, p=1, dklen=32)
    return PREFIX + _encode(salt) + "$" + _encode(value)


def hash_password(password: str) -> str:
    if not 8 <= len(password) <= 256 or not password.strip() or len(password.encode()) > 72:
        raise ValueError("invalid password length")
    return _derive(password, secrets.token_bytes(16))


def valid_hash(encoded: str) -> bool:
    if not re.fullmatch(re.escape(PREFIX) + r"[A-Za-z0-9_-]{22}\$[A-Za-z0-9_-]{43}", encoded):
        return False
    salt, digest = encoded.split("$")[-2:]
    return (_encode(base64.urlsafe_b64decode(salt + "==")) == salt
            and _encode(base64.urlsafe_b64decode(digest + "=")) == digest
            and len(set(salt)) > 1 and len(set(digest)) > 1)


def verify_password(password: str, encoded: str) -> bool:
    if not valid_hash(encoded):
        return False
    salt = base64.urlsafe_b64decode(encoded.split("$")[-2] + "==")
    return hmac.compare_digest(_derive(password, salt), encoded)


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()
