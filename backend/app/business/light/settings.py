"""Validated inputs for the co-located application only."""
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

from cryptography.exceptions import UnsupportedAlgorithm
from cryptography.hazmat.primitives.asymmetric.rsa import RSAPublicKey
from cryptography.hazmat.primitives.serialization import load_pem_public_key


@dataclass(frozen=True)
class XinjingSettings:
    entry_enabled: bool
    public_key: RSAPublicKey | None
    kid: str
    audience: str
    resource_code: str
    first_visit: str
    base_role_key: str | None
    local_member_ids: frozenset[int]


@dataclass(frozen=True)
class BusinessQuery:
    name: str
    permission: str
    label: str
    response: type
    read: Callable
    tool_result: Callable
    allows: Callable[[dict], bool]

    def __post_init__(self):
        if (not re.fullmatch("[a-z][a-zA-Z0-9]{0,48}", self.name)
                or not re.fullmatch("business:[a-z0-9-]+:[a-z0-9-]+", self.permission)
                or self.permission == "business:agent:use" or not self.label.strip()
                or not all(callable(f) for f in (self.read, self.tool_result, self.allows))):
            raise ValueError("Invalid business query declaration")


@dataclass(frozen=True)
class Settings:
    app_id: str
    environment: str
    origins: tuple[str, ...]
    cookie_path: str
    cookie_persistent: bool
    expire_minutes: int
    xinjing: XinjingSettings | None = None
    query: BusinessQuery | None = None

    @property
    def cookie_name(self):
        return f"app_session_{self.app_id}_{self.environment}"


def _valid_origin(origin: str, environment: str) -> bool:
    if (not re.fullmatch(r"https?://(?:[a-zA-Z0-9.-]+|\[[0-9a-fA-F:]+\])(?::[0-9]+)?", origin)
            or environment == "production" and not origin.startswith("https://")):
        return False
    try:
        parsed = urlsplit(origin)
        return bool(parsed.hostname) and parsed.port != 0
    except ValueError:
        # URL parsing errors can include the configured host.
        return False


def _public_key(filename: str) -> RSAPublicKey:
    try:
        path = Path(__file__).resolve().parents[3] / filename
        if path.is_file():
            key = load_pem_public_key(path.read_bytes())
            if isinstance(key, RSAPublicKey):
                return key
    except (OSError, ValueError, UnsupportedAlgorithm):
        # Do not expose paths or parser diagnostics in startup errors.
        pass
    raise ValueError("XJ_PUBLIC_KEY_FILE requires a readable RSA public key")


def _xinjing(environ: Mapping[str, str]) -> XinjingSettings | None:
    mode = environ.get("AUTH_LOGIN_MODE")
    if mode is None:
        # Older templates have no mode. Do not silently unlock a partially configured deployment.
        keys = ("XJ_ENTRY_ENABLED", "XJ_FIRST_VISIT", "XJ_LOCAL_MEMBER_IDS", "XJ_BASE_ROLE_KEY",
                "XJ_PUBLIC_KEY_FILE", "XJ_KID", "XJ_AUDIENCE", "XJ_RESOURCE_CODE")
        if not any(environ.get(key) for key in keys):
            return None
    if mode == "local":
        if environ.get("XJ_ENTRY_ENABLED") not in (None, "", "false"):
            raise ValueError("XJ_ENTRY_ENABLED conflicts with local login")
        return None
    if mode != "xinjing":
        raise ValueError("AUTH_LOGIN_MODE is missing or invalid")

    def required(key):
        value = environ.get(key, "")
        if not value or value != value.strip():
            raise ValueError(f"{key} is missing or invalid")
        return value

    enabled = required("XJ_ENTRY_ENABLED")
    if enabled not in ("true", "false"):
        raise ValueError("XJ_ENTRY_ENABLED is invalid")
    policy = required("XJ_FIRST_VISIT")
    if policy not in ("pending", "prelinked", "base_role"):
        raise ValueError("XJ_FIRST_VISIT is invalid")
    role = required("XJ_BASE_ROLE_KEY") if policy == "base_role" else None
    raw = environ.get("XJ_LOCAL_MEMBER_IDS", "")
    ids = raw.split(",") if raw else []
    if any(not re.fullmatch("[1-9][0-9]{0,18}", item) or int(item) > 2**63 - 1 for item in ids):
        raise ValueError("XJ_LOCAL_MEMBER_IDS is invalid")
    members = frozenset(map(int, ids))
    if enabled == "false":
        return XinjingSettings(False, None, "", "", "", policy, role, members)
    kid = required("XJ_KID")
    audience = required("XJ_AUDIENCE")
    resource = required("XJ_RESOURCE_CODE")
    public = _public_key(required("XJ_PUBLIC_KEY_FILE"))
    return XinjingSettings(True, public, kid, audience, resource, policy, role, members)


def load_settings(environ: Mapping[str, str], *, query: BusinessQuery | None = None) -> Settings:
    app_id = environ.get("AGENT_ID", "")
    environment = environ.get("APP_ENV", "local")
    if environ.get("AGENT_LIGHT_ENABLED") != "true":
        raise ValueError("AGENT_LIGHT_ENABLED is invalid")
    if environ.get("AGENT_BRIDGE_ENABLED", "false") != "false":
        raise ValueError("AGENT_BRIDGE_ENABLED conflicts with light mode")
    if environ.get("AGENT_AUTH_MODE") != "required":
        raise ValueError("AGENT_AUTH_MODE is invalid for light mode")
    if environ.get("AGENT_API_PREFIX") != "/api/agent":
        raise ValueError("AGENT_API_PREFIX is invalid for light mode")
    if not re.fullmatch(r"[A-Za-z0-9_-]+", app_id):
        raise ValueError("AGENT_ID is missing or invalid")
    if environment not in ("local", "test", "production"):
        raise ValueError("APP_ENV is invalid")
    origins = tuple(item.strip() for item in environ.get("AUTH__WEB_ORIGINS", "").split(","))
    if not all(_valid_origin(origin, environment) for origin in origins):
        raise ValueError("AUTH__WEB_ORIGINS requires exact origins")
    path = environ.get("AUTH__COOKIE_PATH", "/api")
    persistent = environ.get("AUTH__COOKIE_PERSISTENT", "true").lower()
    minutes = environ.get("AUTH__EXPIRE_MINUTES", "4320")
    if not re.fullmatch(r"(/[A-Za-z0-9_-]+)*/api", path):
        raise ValueError("AUTH__COOKIE_PATH is invalid")
    if persistent not in ("true", "false"):
        raise ValueError("AUTH__COOKIE_PERSISTENT is invalid")
    if not re.fullmatch("[0-9]{1,10}", minutes) or not 0 < int(minutes) <= 2147483647:
        raise ValueError("AUTH__EXPIRE_MINUTES is invalid")
    return Settings(app_id, environment, origins, path, persistent == "true", int(minutes), _xinjing(environ), query)
