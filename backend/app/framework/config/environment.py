"""Shared by the runtime and the dependency-free source packager."""
import json
import math
import os
import re
from collections import ChainMap
from collections.abc import Mapping, MutableMapping
from decimal import Decimal, InvalidOperation
from ipaddress import IPv4Address
from pathlib import Path
from urllib.parse import urlsplit

from .paths import ROOT
from .startup_contract import ENVIRONMENTS, FORBIDDEN, load, parse_env, unique, valid_value


def load_declaration(root):
    schema = json.loads(Path(__file__).with_name("startup.schema.json").read_text("utf-8"))
    data = load(root, "agent", schema)
    for item in data["inputs"] + data["business_inputs"]:
        if "AGENT_MIGRATION_INPUT" in (item["key"], item.get("renamed_from")):
            raise ValueError("startup.json cannot declare AGENT_MIGRATION_INPUT")
    return data


def inputs(root):
    return declared_inputs(load_declaration(root))


def declared_inputs(data):
    entries = {i["key"]: i for i in data["inputs"] if i["scope"] != "first_admin"}
    entries.update({i["key"]: dict(i, business=True) for i in data["business_inputs"]})
    return entries


try:
    INPUTS = inputs(ROOT)
except (OSError, ValueError):
    # Keep the command channel available for a sanitised protocol error.
    INPUTS = {}
CONFIG_KEYS = INPUTS.keys()


def error_key(error, keys):
    # Only known field names may cross a diagnostic boundary.
    tokens = re.findall(r"(?<![a-zA-Z0-9_])[A-Z][A-Z0-9_]*(?![a-zA-Z0-9_])", str(error))
    return next((token for token in tokens if token in keys), None)


def valid_knowledge_key(value):
    # Environment names are case-insensitive on Windows.
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z_][A-Za-z_0-9]*", value):
        return False
    key = value.upper()
    return (key not in CONFIG_KEYS and key not in FORBIDDEN and not key.startswith("MCP_")
            and key not in {"TOKEN_SECRET", "FIRST_ADMIN_FILE", "AGENT_CONTAINER", "PYTHON_DOTENV_DISABLED"})


def read_knowledge_file(root, name):
    try:
        path = (root / name.strip()).resolve(strict=True)
        if not path.is_relative_to(root) or not path.is_file():
            raise ValueError
        return json.loads(path.read_text("utf-8-sig"), object_pairs_hook=unique)
    except (OSError, ValueError, RecursionError):
        raise ValueError("AGENT_KNOWLEDGE_CONFIG invalid file") from None


def input_context(name, values, *, action="start"):
    light = values.get("AGENT_LIGHT_ENABLED", "false")
    bridge = values.get("AGENT_BRIDGE_ENABLED", "false")
    return dict(environment=name, action=action, role="agent", light=light, bridge=bridge,
                target="container" if values.get("AGENT_CONTAINER") == "1" else "native",
                session_owner="agent" if light == "true" else "backend" if bridge == "true" else "none",
                login_mode=values.get("AUTH_LOGIN_MODE", "local"), storage=values.get("DATABASE_TYPE", "postgresql"),
                cache=values.get("CACHE_TYPE", "database"), first_visit=values.get("XJ_FIRST_VISIT", "pending"),
                migration_mode=values.get("DATABASE_MIGRATION_MODE", "validate"))


def read_example(root: Path) -> dict[str, str]:
    path = root / ".env.example"
    if path.is_symlink():
        raise ValueError("invalid .env.example")
    declarations = inputs(root)
    text = path.read_bytes().decode("utf-8")
    values = parse_env(text)
    pending = re.findall(r"^# ([A-Z][A-Z0-9_]*)=\r?$", text, re.M)
    if len(set(pending)) != len(pending) or values.keys() & set(pending):
        raise ValueError("duplicate .env.example entry")
    expected = {key: i["defaults"]["local"] for key, i in declarations.items() if "local" in i["defaults"]}
    # Project generators hide inactive groups. Any visible value, even in an
    # inactive group, must still be the exact reviewed public default.
    context = input_context("local", expected)
    active = {key for key, item in declarations.items()
              if all(k not in context or context[k] in choices for k, choices in item["when"].items())}
    if (not values.items() <= expected.items() or not set(pending) <= declarations.keys() - expected.keys()
            or not active <= values.keys() | set(pending)):
        raise ValueError(".env.example differs from declared public defaults")
    return dict.fromkeys(pending, "") | values


def declarations_for(root):
    if root == ROOT or not (root / "startup.json").exists():
        return INPUTS
    return inputs(root)


def read_environment_file(root, name, environ):
    if name not in ENVIRONMENTS:
        raise ValueError("APP_ENV must be local, test or production")
    explicit = "APP_ENV_FILE" in environ
    path = root / (environ["APP_ENV_FILE"] if explicit else f".env.{name}")
    source = "APP_ENV_FILE" if explicit else path.name
    values = {}
    if explicit or (name != "production" and environ.get("PYTHON_DOTENV_DISABLED") != "1"
                    and (path.exists() or path.is_symlink())):
        try:
            if path.is_symlink() or not path.is_file():
                raise ValueError()
            values = parse_env(path.read_bytes().decode("utf-8"))
            if "AGENT_MIGRATION_INPUT" in values:
                raise ValueError("AGENT_MIGRATION_INPUT")
        except (OSError, ValueError):
            raise ValueError(f"{source}: invalid or unreadable environment file, check APP_ENV") from None
    return values


def resolve_environment(
    root: Path, environ: Mapping[str, str] = os.environ, *, action="start", managed: set[str] | None = None,
) -> tuple[str, dict[str, str]]:
    name = environ.get("APP_ENV", "local")
    values = read_environment_file(root, name, environ)
    declarations = declarations_for(root)
    if not declarations:
        raise ValueError("Invalid startup.json v2")
    if (environ.get("AGENT_CONTAINER") == "1" and name == "local" and "DATABASE_HOST" not in environ
            and values.get("DATABASE_HOST") in {"127.0.0.1", "localhost", "::1"}):
        values["DATABASE_HOST"] = "host.docker.internal"
    resolved = resolve_values(name, declarations, environ, values)
    validate_environment(name, declarations, resolved, action=action, process=environ)
    # Private deployments can add credentials without changing the public defaults.
    # Keep obsolete inputs out and never replace an explicit process value.
    knowledge_key = None
    if values and (filename := resolved.get("AGENT_KNOWLEDGE_CONFIG", "").strip()):
        config = read_knowledge_file(root, filename)
        if isinstance(config, dict) and config.get("mode") in ("auto", "agentic", "combined"):
            knowledge_key = config.get("key_env")
            if not valid_knowledge_key(knowledge_key) or knowledge_key.upper() in declarations:
                raise ValueError("AGENT_KNOWLEDGE_CONFIG invalid key_env")
    for key, value in values.items():
        if key in declarations:
            continue
        mcp = re.fullmatch(r"MCP_[A-Z0-9_]+", key)
        if not mcp and key != knowledge_key and not re.fullmatch(
                r"(?:WEKNORA|KNOWLEDGE|TEST_KNOWLEDGE|BROWSER_TEST_KNOWLEDGE)_[A-Z0-9_]+", key):
            continue
        if key in environ:
            # Removing an explicit override must invalidate the binding cache.
            if managed is not None:
                managed.add(key)
            continue
        if mcp and (not value.isascii() or not value.isprintable() or not value.strip()):
            raise ValueError(f"{key} is invalid")
        resolved[key] = value
    return name, resolved


def load_environment(
    root: Path, environ: MutableMapping[str, str] = os.environ, *, action="start", managed: set[str] | None = None,
) -> str:
    name, resolved = resolve_environment(root, environ, action=action, managed=managed)
    environ.update(resolved)
    return name


def resolve_values(name, declarations, process, stored):
    resolved = {}
    for key, item in declarations.items():
        value = process.get(key, stored.get(key, item["defaults"].get(name)))
        if value is not None:
            resolved[key] = value
    return resolved


def validate_fields(name, declarations, values, *, partial=False):
    for key, item in declarations.items():
        if key not in values:
            continue
        value = values[key]
        deferred_empty = item["required"] == "deferred" and name != "production" and value == ""
        if not deferred_empty and not valid_value(item, value):
            raise ValueError(f"{key} is invalid")
    validate_runtime_values(values, partial=partial)


def validate_runtime_values(values, *, partial=False):
    resolve_api_prefix(values)
    resolve_server_listener(values)
    TimeoutSettings(values)
    timeout_seconds("NACOS_QUERY_TIMEOUT_SECONDS", 5, values)
    timeout_seconds("MCP_DISCOVERY_TIMEOUT_SECONDS", 15, values)
    run_token_limit(values.get("AGENT_RUN_TOKEN_LIMIT"))
    resolve_shutdown_timeout(values)
    resolve_integration_settings(values)
    resolve_window_values(values, check_size=not partial)
    resolve_mcp_limits(values)


def validate_environment(name, declarations, values, *, action, process):
    validate_fields(name, declarations, values)
    validate_composition(ChainMap(values, process), name=name)
    if name != "local" and values.get("AGENT_AUTH_MODE", "required") != "required":
        raise ValueError(f"AGENT_AUTH_MODE must be required in {name}")
    validate_business_inputs(name, declarations, values, action=action, container=process.get("AGENT_CONTAINER"))


def validate_business_inputs(name, declarations, values, *, action, container):
    context = input_context(name, ChainMap({"AGENT_CONTAINER": container}, values), action=action)
    for key, item in declarations.items():
        required = item["required"] == "blocking" or (name == "production" and item["required"] == "deferred")
        if (item.get("business") and required and not values.get(key)
                and all(context[k] in choices for k, choices in item["when"].items())):
            raise ValueError(f"{key} is required")


def validate_composition(environ: Mapping[str, str], *, name: str, prefix: str | None = None) -> None:
    for switch in ("AGENT_LIGHT_ENABLED", "AGENT_BRIDGE_ENABLED"):
        if environ.get(switch, "false") not in {"true", "false"}:
            raise ValueError(f"{switch} must be true or false")
    light = environ.get("AGENT_LIGHT_ENABLED") == "true"
    bridge = environ.get("AGENT_BRIDGE_ENABLED") == "true"
    if bridge or light:
        configured = environ.get("AGENT_API_PREFIX", "/api")
        if bridge:
            configured = configured.strip()
        expected = "/api" if bridge else "/api/agent"
        if (bridge and light) or configured != expected or (prefix is not None and prefix != expected):
            raise ValueError("AGENT_API_PREFIX conflicts with bridge or light mode")
        if environ.get("AGENT_AUTH_MODE", "required") != "required":
            raise ValueError("AGENT_AUTH_MODE must be required for bridge or light mode")
        if environ.get("DATABASE_TYPE") == "sqlite":
            raise ValueError("DATABASE_TYPE must be postgresql for bridge or light mode")
    if bridge:
        validate_bridge(name, environ)


def validate_bridge(name, environ):
    app_id = environ.get("AGENT_ID", "")
    if not app_id or app_id.strip() != app_id or not app_id.isprintable():
        raise ValueError("Invalid AGENT_ID")
    if not re.fullmatch(rf"app_session_[a-zA-Z0-9_-]+_{name}", environ.get("AGENT_BRIDGE_COOKIE_NAME", "")):
        raise ValueError("Invalid AGENT_BRIDGE_COOKIE_NAME")
    token = environ.get("AGENT_BRIDGE_TOKEN", "")
    other_secrets = ("TOKEN_SECRET", "MCP_DELEGATION_SECRET", "MCP_SERVICE_AUTH_VALUE",
                     "AGENT_MCP_BEARER_TOKEN", "AGENT_MCP_DELEGATION_SECRET")
    if (not re.fullmatch(r"[!-~]+", token) or "," in token or token.startswith("REPLACE_WITH_")
            or any(token == environ.get(key) for key in other_secrets)):
        raise ValueError("Invalid AGENT_BRIDGE_TOKEN")
    base = environ.get("AGENT_BRIDGE_BASE_URL", "")
    try:
        url = urlsplit(base)
        host, port = url.hostname, url.port
        if host and ":" not in host:
            encoded = host.encode("idna")
            ascii_host = encoded.decode("ascii")
            # ASCII input bypasses the encoder's Punycode validation.
            encoded.decode("idna")
            if len(ascii_host) > 253 or not all(
                re.fullmatch(r"[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?", label)
                for label in ascii_host.split(".")
            ):
                raise ValueError
            if re.fullmatch(r"[0-9]+(?:\.[0-9]+){3}", ascii_host):
                IPv4Address(ascii_host)
    except ValueError:
        raise ValueError("Invalid AGENT_BRIDGE_BASE_URL") from None
    loopback = host in ("localhost", "127.0.0.1", "::1")
    container = environ.get("AGENT_CONTAINER") == "1"
    local = name != "production" and not container and loopback
    if (not host or not re.fullmatch(r"https?://(?:\[[0-9a-fA-F:.]+\]|[^:/?#@\s\\\[\]]+)(?::[0-9]+)?/?", base)
            or port == 0 or (container and loopback)
            or (url.scheme != "https" and not local)):
        raise ValueError("Invalid AGENT_BRIDGE_BASE_URL")


def resolve_server_listener(environ: Mapping[str, str]) -> tuple[str, int]:
    host = environ.get("SERVER_HOST", "127.0.0.1").strip()
    if not host or any(char.isspace() for char in host):
        raise ValueError("SERVER_HOST must be a non-empty address")
    port = environ.get("SERVER_PORT", "15002").strip()
    if not re.fullmatch(r"[0-9]{1,5}", port) or not 1 <= int(port) <= 65535:
        raise ValueError("SERVER_PORT must be an integer between 1 and 65535")
    return host, int(port)


def resolve_api_prefix(environ: Mapping[str, str]) -> str:
    prefix = environ.get("AGENT_API_PREFIX", "/api").strip()
    if not re.fullmatch(r"(?:/[A-Za-z0-9_-]+)+", prefix):
        raise ValueError("AGENT_API_PREFIX must be an absolute path with non-empty segments")
    return prefix


MIN_SHUTDOWN_TIMEOUT_SECONDS = 1.0
SHUTDOWN_TIMEOUT_DEFAULT_SECONDS = 10.0
MAX_SHUTDOWN_TIMEOUT_SECONDS = 60.0
SHUTDOWN_TIMEOUT_MAX_SECONDS = MAX_SHUTDOWN_TIMEOUT_SECONDS
INTEGRATION_MAX_TIMEOUT_SECONDS = 60.0
INTEGRATION_MAX_HTTP_CONCURRENCY = 100
INTEGRATION_MAX_ASYNC_CONCURRENCY = 100
INTEGRATION_MAX_BLOCKING_WORKERS = 32
INTEGRATION_MAX_QUERY_ROWS = 1000
INTEGRATION_DEFAULT_HTTP_RESPONSE_BYTES = 2 * 1024 * 1024
INTEGRATION_MAX_HTTP_RESPONSE_BYTES = 10 * 1024 * 1024
_NON_NEGATIVE_INT_RE = re.compile(r"[0-9]+")


def _parse_positive_float(
    environ: Mapping[str, str],
    key: str,
    default: float,
    *,
    minimum: float | None = None,
    maximum: float,
) -> float:
    if key not in environ:
        return default
    raw = environ[key].strip()
    if "_" not in raw and raw.isascii():
        try:
            value = float(raw)
        except ValueError:
            pass
        else:
            if math.isfinite(value) and value <= maximum:
                if minimum is None and value > 0:
                    return value
                if minimum is not None and value >= minimum:
                    return value
    if minimum is None:
        raise ValueError(f"{key} must be a finite number in (0, {maximum:g}]")
    raise ValueError(f"{key} must be a finite number in [{minimum:g}, {maximum:g}]")


def _parse_bounded_int(
    environ: Mapping[str, str],
    key: str,
    default: int,
    *,
    minimum: int,
    maximum: int | None = None,
) -> int:
    if key not in environ:
        return default
    raw = environ[key].strip()
    if raw.isascii() and _NON_NEGATIVE_INT_RE.fullmatch(raw) and len(raw) <= 19:
        value = int(raw)
        if value >= minimum and (maximum is None or value <= maximum):
            return value
    if maximum is None:
        raise ValueError(f"{key} must be an integer >= {minimum}")
    raise ValueError(f"{key} must be an integer between {minimum} and {maximum}")


DEFAULT_DELEGATION_MAX_TTL_SECONDS = 300
DEFAULT_CONFIRMATION_MAX_TTL_SECONDS = 300
DEFAULT_ACCESS_CLOCK_SKEW_SECONDS = 30
DEFAULT_MAX_OUTPUT_BYTES = 65536
MAX_TTL_SECONDS = 3600
MAX_CLOCK_SKEW_SECONDS = 300
MAX_OUTPUT_BYTES_LIMIT = 1048576


def resolve_mcp_limits(environ):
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
    return delegation_max_ttl, confirmation_max_ttl, clock_skew, max_output_bytes


def resolve_shutdown_timeout(environ: Mapping[str, str]) -> float:
    return _parse_positive_float(
        environ,
        "AGENT_SHUTDOWN_TIMEOUT_SECONDS",
        SHUTDOWN_TIMEOUT_DEFAULT_SECONDS,
        minimum=MIN_SHUTDOWN_TIMEOUT_SECONDS,
        maximum=MAX_SHUTDOWN_TIMEOUT_SECONDS,
    )


def resolve_integration_settings(environ: Mapping[str, str]) -> dict[str, int | float]:
    return {
        "timeout_seconds": _parse_positive_float(
            environ,
            "AGENT_INTEGRATION_TIMEOUT_SECONDS",
            10.0,
            maximum=INTEGRATION_MAX_TIMEOUT_SECONDS,
        ),
        "http_connect_timeout_seconds": _parse_positive_float(
            environ,
            "AGENT_INTEGRATION_HTTP_CONNECT_TIMEOUT_SECONDS",
            3.0,
            maximum=INTEGRATION_MAX_TIMEOUT_SECONDS,
        ),
        "http_read_timeout_seconds": _parse_positive_float(
            environ,
            "AGENT_INTEGRATION_HTTP_READ_TIMEOUT_SECONDS",
            8.0,
            maximum=INTEGRATION_MAX_TIMEOUT_SECONDS,
        ),
        "http_max_concurrency": _parse_bounded_int(
            environ,
            "AGENT_INTEGRATION_HTTP_MAX_CONCURRENCY",
            20,
            minimum=1,
            maximum=INTEGRATION_MAX_HTTP_CONCURRENCY,
        ),
        "async_max_concurrency": _parse_bounded_int(
            environ,
            "AGENT_INTEGRATION_ASYNC_MAX_CONCURRENCY",
            20,
            minimum=1,
            maximum=INTEGRATION_MAX_ASYNC_CONCURRENCY,
        ),
        "blocking_max_workers": _parse_bounded_int(
            environ,
            "AGENT_INTEGRATION_BLOCKING_MAX_WORKERS",
            4,
            minimum=1,
            maximum=INTEGRATION_MAX_BLOCKING_WORKERS,
        ),
        "queue_max_size": _parse_bounded_int(
            environ,
            "AGENT_INTEGRATION_QUEUE_MAX_SIZE",
            20,
            minimum=0,
        ),
        "queue_timeout_ms": _parse_bounded_int(
            environ,
            "AGENT_INTEGRATION_QUEUE_TIMEOUT_MS",
            500,
            minimum=0,
        ),
        "query_max_rows": _parse_bounded_int(
            environ,
            "AGENT_INTEGRATION_QUERY_MAX_ROWS",
            100,
            minimum=1,
            maximum=INTEGRATION_MAX_QUERY_ROWS,
        ),
        "http_max_response_bytes": _parse_bounded_int(
            environ,
            "AGENT_INTEGRATION_HTTP_MAX_RESPONSE_BYTES",
            INTEGRATION_DEFAULT_HTTP_RESPONSE_BYTES,
            minimum=1,
            maximum=INTEGRATION_MAX_HTTP_RESPONSE_BYTES,
        ),
    }


def resolve_window_values(environ, *, maximum=0, default_ratio=0.8, check_size=True):
    def positive_integer(name, default):
        raw = environ.get(name, "").strip()
        if name not in environ or (name == "MODEL_OUTPUT_RESERVE" and not raw):
            return default
        try:
            if raw.isdecimal() and (value := int(raw)) > 0:
                return value
        except ValueError:
            pass
        raise ValueError(f"{name} must be a positive integer")

    size = positive_integer("MODEL_CONTEXT_WINDOW", 1_000_000)
    reserve = positive_integer("MODEL_OUTPUT_RESERVE", max(maximum, min(8192, max(1, size // 8))))
    if check_size and reserve >= size:
        raise ValueError("MODEL_OUTPUT_RESERVE must be less than MODEL_CONTEXT_WINDOW")
    raw = environ.get("MODEL_COMPRESSION_TRIGGER_RATIO", "").strip()
    try:
        ratio = Decimal(raw or str(default_ratio))
    except InvalidOperation:
        ratio = Decimal("NaN")
    if not ratio.is_finite() or not 0 < ratio <= Decimal("0.9") or "_" in raw:
        raise ValueError("MODEL_COMPRESSION_TRIGGER_RATIO (ContextConfig.trigger_ratio) must be in (0, 0.9]")
    return size, reserve, ratio


def valid_token_limit(value: int) -> bool:
    return type(value) is int and 0 < value < 2**63


def run_token_limit(value: str | None) -> int | None:
    raw = (value or "").strip()
    if not raw:
        return None
    digits = raw.lstrip("0")
    if digits.isascii() and digits.isdecimal() and len(digits) <= 19 and valid_token_limit(limit := int(digits)):
        return limit
    raise ValueError("AGENT_RUN_TOKEN_LIMIT must be a positive decimal integer in signed int64 range")


def timeout_seconds(name: str, default: float, environ: Mapping[str, str] | None = None) -> float:
    env = os.environ if environ is None else environ
    try:
        seconds = float(env[name]) if name in env else default
        if math.isfinite(seconds) and seconds > 0:
            return seconds
    except ValueError:
        pass
    raise ValueError(f"{name} must be a positive finite number of seconds")


class TimeoutSettings:
    """Read once at startup. Each model call owns its own countdowns."""

    def __init__(self, environ: Mapping[str, str] | None = None):
        self.connect = timeout_seconds("MODEL_CONNECT_TIMEOUT_SECONDS", 10, environ)
        self.first_response = timeout_seconds("MODEL_FIRST_RESPONSE_TIMEOUT_SECONDS", 60, environ)
        self.stream_idle = timeout_seconds("MODEL_STREAM_IDLE_TIMEOUT_SECONDS", 60, environ)
        self.mcp_call = timeout_seconds("MCP_CALL_TIMEOUT_SECONDS", 20, environ)
        self.access = timeout_seconds("AGENT_ACCESS_TIMEOUT_SECONDS", 5, environ)
        self.access_recheck = timeout_seconds("AGENT_ACCESS_RECHECK_SECONDS", 15, environ)
        self.confirmation = timeout_seconds("AGENT_CONFIRMATION_TIMEOUT_SECONDS", 120, environ)
        self.run = timeout_seconds("RUN_TIMEOUT_SECONDS", 600, environ)
