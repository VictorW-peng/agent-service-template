"""Shared by the runtime and the dependency-free source packager."""
import json
import math
import os
import re
from collections.abc import Mapping, MutableMapping
from pathlib import Path

from .paths import ROOT
from .startup_contract import ENVIRONMENTS, FORBIDDEN, load, parse_env, unique, valid_value


def inputs(root):
    schema = json.loads(Path(__file__).with_name("startup.schema.json").read_text("utf-8"))
    data = load(root, "agent", schema)
    entries = {i["key"]: i for i in data["inputs"] if i["scope"] != "first_admin"}
    entries.update({i["key"]: dict(i, business=True) for i in data["business_inputs"]})
    return entries


try:
    INPUTS = inputs(ROOT)
except (OSError, ValueError):
    # Keep the command channel available for a sanitised protocol error.
    INPUTS = {}
CONFIG_KEYS = INPUTS.keys()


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


def input_context(name, values):
    light = values.get("AGENT_LIGHT_ENABLED", "false")
    bridge = values.get("AGENT_BRIDGE_ENABLED", "false")
    return dict(environment=name, role="agent", light=light, bridge=bridge,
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


def load_environment(root: Path, environ: MutableMapping[str, str] = os.environ) -> str:
    name = environ.get("APP_ENV", "local")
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
        except (OSError, ValueError):
            raise ValueError(f"{source}: invalid or unreadable environment file, check APP_ENV") from None
    declarations = INPUTS if root == ROOT else inputs(root) if (root / "startup.json").exists() else INPUTS
    if not declarations:
        raise ValueError("Invalid startup.json v2")
    if (environ.get("AGENT_CONTAINER") == "1" and name == "local" and "DATABASE_HOST" not in environ
            and values.get("DATABASE_HOST") in {"127.0.0.1", "localhost", "::1"}):
        values["DATABASE_HOST"] = "host.docker.internal"
    resolved = {}
    for key, item in declarations.items():
        value = environ.get(key, values.get(key, item["defaults"].get(name)))
        if value is None:
            continue
        deferred_empty = item["required"] == "deferred" and name != "production" and value == ""
        if not deferred_empty and not valid_value(item, value):
            raise ValueError(f"{key} is invalid")
        resolved[key] = value
    context = input_context(name, {**resolved, "AGENT_CONTAINER": environ.get("AGENT_CONTAINER")})
    for key, item in declarations.items():
        required = item["required"] == "blocking" or (name == "production" and item["required"] == "deferred")
        if (item.get("business") and required and not resolved.get(key)
                and all(context.get(k, "start") in choices for k, choices in item["when"].items())):
            raise ValueError(f"{key} is required")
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
        if key in declarations or key in environ:
            continue
        if re.fullmatch(r"MCP_[A-Z0-9_]+", key):
            if not value.isascii() or not value.isprintable() or not value.strip():
                raise ValueError(f"{key} is invalid")
        elif key != knowledge_key and not re.fullmatch(
                r"(?:WEKNORA|KNOWLEDGE|TEST_KNOWLEDGE|BROWSER_TEST_KNOWLEDGE)_[A-Z0-9_]+", key):
            continue
        resolved[key] = value
    environ.update(resolved)
    return name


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
    raw = environ.get(key, "").strip()
    if not raw:
        return default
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
    raw = environ.get(key, "").strip()
    if not raw:
        return default
    if raw.isascii() and _NON_NEGATIVE_INT_RE.fullmatch(raw) and len(raw) <= 19:
        value = int(raw)
        if value >= minimum and (maximum is None or value <= maximum):
            return value
    if maximum is None:
        raise ValueError(f"{key} must be an integer >= {minimum}")
    raise ValueError(f"{key} must be an integer between {minimum} and {maximum}")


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
