"""Configuration parsing and preflight validation for the embedded MCP service."""
from __future__ import annotations

import ipaddress
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from urllib.parse import urlsplit

from ..config.environment import resolve_server_listener

DEFAULT_ALLOWED_ISSUERS = ("agent-service-template",)
DEFAULT_DELEGATION_MAX_TTL_SECONDS = 300
DEFAULT_CONFIRMATION_MAX_TTL_SECONDS = 300
DEFAULT_ACCESS_CLOCK_SKEW_SECONDS = 30
DEFAULT_MAX_OUTPUT_BYTES = 65536
MAX_TTL_SECONDS = 3600
MAX_CLOCK_SKEW_SECONDS = 300
MAX_OUTPUT_BYTES_LIMIT = 1048576
MIN_BEARER_TOKEN_LENGTH = 16
MIN_DELEGATION_SECRET_LENGTH = 32

_EXACT_VERSION_RE = re.compile(r"[\w.+-]+")
_WILDCARD_VERSION_RE = re.compile(r"v?(?:\d+\.)*[x+](?:\.x)*", re.I)
_NON_NEGATIVE_INT_RE = re.compile(r"[0-9]+")
_HOSTNAME_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)*$")


def is_loopback_host(host: str) -> bool:
    """Return True when host is localhost or a loopback IP literal."""
    cleaned = host.strip()
    if cleaned.startswith("[") and cleaned.endswith("]"):
        cleaned = cleaned[1:-1]
    if cleaned.lower() == "localhost":
        return True
    try:
        return ipaddress.ip_address(cleaned).is_loopback
    except ValueError:
        return False


def _parse_bool(environ: Mapping[str, str], key: str, default: bool) -> bool:
    raw = environ.get(key, "").strip().lower()
    if not raw:
        return default
    if raw == "true":
        return True
    if raw == "false":
        return False
    raise ValueError(f"{key} must be true or false")


def _parse_bounded_int(
    environ: Mapping[str, str],
    key: str,
    default: int,
    *,
    minimum: int,
    maximum: int,
) -> int:
    raw = environ.get(key, "").strip()
    if not raw:
        return default
    if raw.isascii() and _NON_NEGATIVE_INT_RE.fullmatch(raw) and len(raw) <= 19:
        value = int(raw)
        if minimum <= value <= maximum:
            return value
    raise ValueError(f"{key} must be an integer between {minimum} and {maximum}")


def _valid_visible_token(value: str, *, max_length: int = 255) -> bool:
    return (
        bool(value)
        and len(value) <= max_length
        and value.isprintable()
        and "\x00" not in value
        and not any(char.isspace() for char in value)
        and all(not 0xD800 <= ord(char) <= 0xDFFF for char in value)
    )


def _valid_hostname_or_ip(host: str, *, allow_unspecified: bool = True) -> bool:
    if not host or any(char.isspace() for char in host) or not host.isascii():
        return False
    unbracketed = host[1:-1] if host.startswith("[") and host.endswith("]") else host
    try:
        addr = ipaddress.ip_address(unbracketed)
    except ValueError:
        return bool(_HOSTNAME_RE.fullmatch(host)) and len(host) <= 253
    if not allow_unspecified and addr.is_unspecified:
        return False
    return True


def _validate_host_entry(entry: str, key: str) -> str:
    if not entry or any(char.isspace() for char in entry) or "://" in entry or "/" in entry or "?" in entry or "#" in entry:
        raise ValueError(f"{key} contains an invalid host entry")
    if entry.startswith("["):
        closing = entry.find("]")
        if closing <= 1:
            raise ValueError(f"{key} contains an invalid IPv6 host entry")
        host_part = entry[: closing + 1]
        rest = entry[closing + 1 :]
        if not _valid_hostname_or_ip(host_part):
            raise ValueError(f"{key} contains an invalid IPv6 host entry")
        if not rest:
            return entry
        if not rest.startswith(":"):
            raise ValueError(f"{key} contains an invalid host:port entry")
        port_part = rest[1:]
    elif ":" in entry:
        host_part, sep, port_part = entry.rpartition(":")
        if ":" in host_part or not _valid_hostname_or_ip(host_part):
            raise ValueError(f"{key} contains an invalid host:port entry")
    else:
        if not _valid_hostname_or_ip(entry):
            raise ValueError(f"{key} contains an invalid host entry")
        return entry

    if port_part == "*":
        return entry
    if not _NON_NEGATIVE_INT_RE.fullmatch(port_part) or not 1 <= int(port_part) <= 65535:
        raise ValueError(f"{key} contains an invalid port")
    return entry


def _validate_origin_entry(entry: str, key: str) -> str:
    if not entry or any(char.isspace() for char in entry) or not entry.isascii():
        raise ValueError(f"{key} contains an invalid origin entry")
    if entry.endswith(":*"):
        base = entry[:-2]
        parsed = urlsplit(base)
        if parsed.scheme not in ("http", "https") or not parsed.netloc or parsed.path or parsed.query or parsed.fragment:
            raise ValueError(f"{key} contains an invalid wildcard origin entry")
        if parsed.username is not None or parsed.password is not None or parsed.port is not None:
            raise ValueError(f"{key} contains an invalid wildcard origin entry")
        _validate_host_entry(parsed.netloc, key)
        return entry
    parsed = urlsplit(entry)
    if parsed.scheme not in ("http", "https") or not parsed.netloc or parsed.path or parsed.query or parsed.fragment:
        raise ValueError(f"{key} contains an invalid origin entry")
    if parsed.username is not None or parsed.password is not None:
        raise ValueError(f"{key} contains an invalid origin entry")
    _validate_host_entry(parsed.netloc, key)
    return entry


def _parse_csv(raw: str, key: str) -> tuple[str, ...]:
    if not raw.strip():
        return ()
    items = [part.strip() for part in raw.split(",")]
    if any(not item for item in items):
        raise ValueError(f"{key} must not contain empty entries")
    return tuple(dict.fromkeys(items))


def _format_host_for_header(host: str) -> str:
    cleaned = host.strip()
    if ":" in cleaned and not (cleaned.startswith("[") and cleaned.endswith("]")):
        return f"[{cleaned}]"
    return cleaned


def _allowed_hosts_cover_endpoint(
    allowed_hosts: tuple[str, ...],
    public_host: str,
    endpoint_port: int,
    endpoint_scheme: str,
) -> bool:
    host_lower = _format_host_for_header(public_host).lower()
    accepted = {f"{host_lower}:{endpoint_port}", f"{host_lower}:*"}
    if (endpoint_scheme == "http" and endpoint_port == 80) or (endpoint_scheme == "https" and endpoint_port == 443):
        accepted.add(host_lower)
    return any(entry.lower() in accepted for entry in allowed_hosts)


def _default_loopback_hosts(server_host: str) -> tuple[str, ...]:
    hosts = ["127.0.0.1", "127.0.0.1:*", "localhost", "localhost:*", "[::1]", "[::1]:*"]
    cleaned = server_host.strip()
    if cleaned and cleaned not in hosts:
        formatted = f"[{cleaned}]" if ":" in cleaned and not cleaned.startswith("[") else cleaned
        if formatted not in hosts:
            hosts.extend((formatted, f"{formatted}:*"))
    return tuple(dict.fromkeys(hosts))


def _default_loopback_origins(server_host: str) -> tuple[str, ...]:
    origins = [
        "http://127.0.0.1",
        "http://127.0.0.1:*",
        "http://localhost",
        "http://localhost:*",
        "http://[::1]",
        "http://[::1]:*",
    ]
    cleaned = server_host.strip()
    if cleaned:
        formatted = f"[{cleaned}]" if ":" in cleaned and not cleaned.startswith("[") else cleaned
        for candidate in (f"http://{formatted}", f"http://{formatted}:*"):
            if candidate not in origins:
                origins.append(candidate)
    return tuple(dict.fromkeys(origins))


@dataclass(frozen=True, kw_only=True)
class MCPServiceSettings:
    """Validated runtime settings for the embedded /mcp service-to-service endpoint."""

    enabled: bool
    service_name: str
    contract_version: str | None
    bearer_token: str | None = field(repr=False)
    delegation_secret: str | None = field(repr=False)
    allowed_issuers: tuple[str, ...]
    allowed_hosts: tuple[str, ...]
    allowed_origins: tuple[str, ...]
    delegation_max_ttl_seconds: int
    confirmation_max_ttl_seconds: int
    access_clock_skew_seconds: int
    max_output_bytes: int
    nacos_enabled: bool
    nacos_required: bool
    nacos_public_host: str | None
    nacos_endpoint_port: int
    nacos_endpoint_scheme: str


def load_mcp_service_settings(
    environ: Mapping[str, str],
    *,
    app_env: str,
    app_name: str,
    api_prefix: str,
    server_host: str | None = None,
    server_port: int | None = None,
    has_custom_verifier: bool = False,
    requires_confirmation_secret: bool = False,
) -> MCPServiceSettings:
    """Parse and validate all 17 AGENT_MCP_* environment variables."""
    enabled = _parse_bool(environ, "AGENT_MCP_SERVICE_ENABLED", False)
    nacos_enabled = _parse_bool(environ, "AGENT_MCP_NACOS_ENABLED", False)
    nacos_required = _parse_bool(environ, "AGENT_MCP_NACOS_REQUIRED", False)

    if nacos_enabled and not enabled:
        raise ValueError("AGENT_MCP_NACOS_ENABLED requires AGENT_MCP_SERVICE_ENABLED=true")

    raw_service_name = environ.get("AGENT_MCP_SERVICE_NAME", "").strip()
    service_name = raw_service_name or app_name.strip()
    if not _valid_visible_token(service_name, max_length=255):
        raise ValueError("AGENT_MCP_SERVICE_NAME must be a non-empty visible identifier")

    raw_version = environ.get("AGENT_MCP_CONTRACT_VERSION", "").strip()
    contract_version: str | None = None
    if raw_version:
        if (
            len(raw_version) > 255
            or not _EXACT_VERSION_RE.fullmatch(raw_version)
            or raw_version.lower() == "latest"
            or _WILDCARD_VERSION_RE.fullmatch(raw_version)
        ):
            raise ValueError("AGENT_MCP_CONTRACT_VERSION must be an exact version without wildcards")
        contract_version = raw_version

    delegation_max_ttl = _parse_bounded_int(
        environ,
        "AGENT_MCP_DELEGATION_MAX_TTL_SECONDS",
        DEFAULT_DELEGATION_MAX_TTL_SECONDS,
        minimum=1,
        maximum=MAX_TTL_SECONDS,
    )
    confirmation_max_ttl = _parse_bounded_int(
        environ,
        "AGENT_MCP_CONFIRMATION_MAX_TTL_SECONDS",
        DEFAULT_CONFIRMATION_MAX_TTL_SECONDS,
        minimum=1,
        maximum=MAX_TTL_SECONDS,
    )
    clock_skew = _parse_bounded_int(
        environ,
        "AGENT_MCP_ACCESS_CLOCK_SKEW_SECONDS",
        DEFAULT_ACCESS_CLOCK_SKEW_SECONDS,
        minimum=0,
        maximum=MAX_CLOCK_SKEW_SECONDS,
    )
    max_output_bytes = _parse_bounded_int(
        environ,
        "AGENT_MCP_MAX_OUTPUT_BYTES",
        DEFAULT_MAX_OUTPUT_BYTES,
        minimum=1,
        maximum=MAX_OUTPUT_BYTES_LIMIT,
    )

    issuers_parsed = _parse_csv(environ.get("AGENT_MCP_ALLOWED_ISSUERS", ""), "AGENT_MCP_ALLOWED_ISSUERS")
    allowed_issuers = issuers_parsed or DEFAULT_ALLOWED_ISSUERS
    for issuer in allowed_issuers:
        if not _valid_visible_token(issuer, max_length=255):
            raise ValueError("AGENT_MCP_ALLOWED_ISSUERS contains an invalid issuer")

    scheme = environ.get("AGENT_MCP_NACOS_ENDPOINT_SCHEME", "").strip().lower() or "http"
    if scheme not in ("http", "https"):
        raise ValueError("AGENT_MCP_NACOS_ENDPOINT_SCHEME must be http or https")

    raw_public_host = environ.get("AGENT_MCP_NACOS_PUBLIC_HOST", "").strip()
    public_host: str | None = None
    if raw_public_host:
        if not _valid_hostname_or_ip(raw_public_host, allow_unspecified=False):
            raise ValueError("AGENT_MCP_NACOS_PUBLIC_HOST must be a valid host or non-unspecified IP")
        public_host = raw_public_host

    raw_bearer = environ.get("AGENT_MCP_BEARER_TOKEN", "")
    bearer_token: str | None = None
    if raw_bearer:
        if (
            len(raw_bearer) < MIN_BEARER_TOKEN_LENGTH
            or not raw_bearer.isascii()
            or any(char.isspace() or ord(char) < 32 or ord(char) == 127 for char in raw_bearer)
        ):
            raise ValueError(
                f"AGENT_MCP_BEARER_TOKEN must be at least {MIN_BEARER_TOKEN_LENGTH} ASCII characters without whitespace"
            )
        bearer_token = raw_bearer

    raw_secret = environ.get("AGENT_MCP_DELEGATION_SECRET", "")
    fallback_secret = environ.get("MCP_DELEGATION_SECRET", "")
    delegation_secret: str | None = None
    if raw_secret:
        if len(raw_secret.strip()) < MIN_DELEGATION_SECRET_LENGTH:
            raise ValueError(f"AGENT_MCP_DELEGATION_SECRET must be at least {MIN_DELEGATION_SECRET_LENGTH} characters")
        delegation_secret = raw_secret
    elif fallback_secret:
        if len(fallback_secret.strip()) >= MIN_DELEGATION_SECRET_LENGTH:
            delegation_secret = fallback_secret
        elif enabled:
            raise ValueError(
                f"AGENT_MCP_DELEGATION_SECRET (fallback MCP_DELEGATION_SECRET) must be at least "
                f"{MIN_DELEGATION_SECRET_LENGTH} characters"
            )

    raw_hosts = _parse_csv(environ.get("AGENT_MCP_ALLOWED_HOSTS", ""), "AGENT_MCP_ALLOWED_HOSTS")
    allowed_hosts = tuple(_validate_host_entry(item, "AGENT_MCP_ALLOWED_HOSTS") for item in raw_hosts)
    raw_origins = _parse_csv(environ.get("AGENT_MCP_ALLOWED_ORIGINS", ""), "AGENT_MCP_ALLOWED_ORIGINS")
    allowed_origins = tuple(_validate_origin_entry(item, "AGENT_MCP_ALLOWED_ORIGINS") for item in raw_origins)

    if server_host is None or server_port is None:
        resolved_host, resolved_port = resolve_server_listener(environ)
        if server_host is None:
            server_host = resolved_host
        if server_port is None:
            server_port = resolved_port

    nacos_endpoint_port = _parse_bounded_int(
        environ,
        "AGENT_MCP_NACOS_ENDPOINT_PORT",
        server_port,
        minimum=1,
        maximum=65535,
    )

    if enabled:
        normalized_prefix = api_prefix.strip()
        if normalized_prefix == "/mcp" or normalized_prefix.startswith("/mcp/"):
            raise ValueError("AGENT_API_PREFIX must not overlap with /mcp when AGENT_MCP_SERVICE_ENABLED=true")

        loopback = is_loopback_host(server_host)
        strict_transport = app_env != "local" or not loopback
        if strict_transport and bearer_token is None:
            raise ValueError("AGENT_MCP_BEARER_TOKEN is required outside local loopback")
        if strict_transport and not allowed_hosts:
            raise ValueError("AGENT_MCP_ALLOWED_HOSTS is required outside local loopback")

        if not allowed_hosts and loopback:
            allowed_hosts = _default_loopback_hosts(server_host)
        if not allowed_origins and loopback:
            allowed_origins = _default_loopback_origins(server_host)

        need_shared_secret = (not has_custom_verifier) or requires_confirmation_secret
        if need_shared_secret and delegation_secret is None:
            raise ValueError(
                f"AGENT_MCP_DELEGATION_SECRET must be at least {MIN_DELEGATION_SECRET_LENGTH} characters"
            )

        if nacos_enabled:
            if not contract_version:
                raise ValueError("AGENT_MCP_CONTRACT_VERSION is required when AGENT_MCP_NACOS_ENABLED=true")
            if not public_host:
                raise ValueError("AGENT_MCP_NACOS_PUBLIC_HOST is required when AGENT_MCP_NACOS_ENABLED=true")
            if not environ.get("NACOS_BASE_URL", "").strip():
                raise ValueError("NACOS_BASE_URL is required when AGENT_MCP_NACOS_ENABLED=true")
            if not _allowed_hosts_cover_endpoint(allowed_hosts, public_host, nacos_endpoint_port, scheme):
                raise ValueError(
                    "AGENT_MCP_ALLOWED_HOSTS must cover AGENT_MCP_NACOS_PUBLIC_HOST and "
                    "AGENT_MCP_NACOS_ENDPOINT_PORT when AGENT_MCP_NACOS_ENABLED=true"
                )

    return MCPServiceSettings(
        enabled=enabled,
        service_name=service_name,
        contract_version=contract_version,
        bearer_token=bearer_token,
        delegation_secret=delegation_secret,
        allowed_issuers=allowed_issuers,
        allowed_hosts=allowed_hosts,
        allowed_origins=allowed_origins,
        delegation_max_ttl_seconds=delegation_max_ttl,
        confirmation_max_ttl_seconds=confirmation_max_ttl,
        access_clock_skew_seconds=clock_skew,
        max_output_bytes=max_output_bytes,
        nacos_enabled=nacos_enabled,
        nacos_required=nacos_required,
        nacos_public_host=public_host,
        nacos_endpoint_port=nacos_endpoint_port,
        nacos_endpoint_scheme=scheme,
    )


__all__ = [
    "DEFAULT_ACCESS_CLOCK_SKEW_SECONDS",
    "DEFAULT_ALLOWED_ISSUERS",
    "DEFAULT_CONFIRMATION_MAX_TTL_SECONDS",
    "DEFAULT_DELEGATION_MAX_TTL_SECONDS",
    "DEFAULT_MAX_OUTPUT_BYTES",
    "MAX_CLOCK_SKEW_SECONDS",
    "MAX_OUTPUT_BYTES_LIMIT",
    "MAX_TTL_SECONDS",
    "MCPServiceSettings",
    "MIN_BEARER_TOKEN_LENGTH",
    "MIN_DELEGATION_SECRET_LENGTH",
    "is_loopback_host",
    "load_mcp_service_settings",
]
