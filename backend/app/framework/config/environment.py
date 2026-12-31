"""Shared by the runtime and the dependency-free source packager."""
import math
import os
import re
from collections.abc import Mapping, MutableMapping
from pathlib import Path

ENVIRONMENTS = ("local", "test", "production")
_APPLICATION_GROUPS = {
    "AGENT_BRIDGE_ENABLED": {"AGENT_BRIDGE_BASE_URL", "AGENT_BRIDGE_COOKIE_NAME", "AGENT_BRIDGE_TOKEN"},
    "AGENT_LIGHT_ENABLED": {"AUTH__WEB_ORIGINS", "AUTH__COOKIE_PATH", "AUTH__COOKIE_PERSISTENT",
                            "AUTH__EXPIRE_MINUTES"},
    "AUTH_LOGIN_MODE": {"XJ_ENTRY_ENABLED", "XJ_PUBLIC_KEY_FILE", "XJ_KID", "XJ_AUDIENCE",
                        "XJ_RESOURCE_CODE", "XJ_FIRST_VISIT", "XJ_BASE_ROLE_KEY", "XJ_LOCAL_MEMBER_IDS"},
}
CONFIG_KEYS = {
    *_APPLICATION_GROUPS, *set().union(*_APPLICATION_GROUPS.values()),
    "SERVER_HOST", "SERVER_PORT", "AGENT_API_PREFIX", "MCP_SERVICE_AUTH_VALUE", "MCP_DELEGATION_SECRET",
    "POSTGRESQL_DATABASE_URL", "PROJECT_ID", "DATABASE_TARGET_FILE", "DATABASE_MIGRATION_MODE",
    "AGENT_WORKSPACE_DIR", "AGENT_SKILLS_DIR", "AGENT_STATIC_MCP_FILE", "AGENT_KNOWLEDGE_CONFIG",
    "AGENT_AUTH_MODE", "AGENT_ACCESS_RECHECK_SECONDS", "AGENT_ACCESS_TIMEOUT_SECONDS",
    "AGENT_RUN_TOKEN_LIMIT", "AGENT_PRINCIPAL_ID", "AGENT_ID",
    "AGENT_DISPLAY_NAME", "AGENT_WELCOME", "AGENT_SUGGESTIONS",
    "OPENAI_BASE_URL", "OPENAI_API_KEY", "OPENAI_MODEL",
    "MODEL_GENERATION_PARAMS", "MODEL_MAX_TOKENS_FIELD", "MODEL_THINKING_PARAM", "THINKING_RETENTION_DAYS",
    "MODEL_CONTEXT_WINDOW", "MODEL_OUTPUT_RESERVE", "MODEL_COMPRESSION_TRIGGER_RATIO",
    "MODEL_CONNECT_TIMEOUT_SECONDS", "MODEL_FIRST_RESPONSE_TIMEOUT_SECONDS",
    "MODEL_STREAM_IDLE_TIMEOUT_SECONDS", "MCP_CALL_TIMEOUT_SECONDS", "RUN_TIMEOUT_SECONDS",
    "AGENT_CONFIRMATION_TIMEOUT_SECONDS",
    "AGENT_SHUTDOWN_TIMEOUT_SECONDS",
    "AGENT_INTEGRATION_TIMEOUT_SECONDS",
    "AGENT_INTEGRATION_HTTP_CONNECT_TIMEOUT_SECONDS",
    "AGENT_INTEGRATION_HTTP_READ_TIMEOUT_SECONDS",
    "AGENT_INTEGRATION_HTTP_MAX_CONCURRENCY",
    "AGENT_INTEGRATION_ASYNC_MAX_CONCURRENCY",
    "AGENT_INTEGRATION_BLOCKING_MAX_WORKERS",
    "AGENT_INTEGRATION_QUEUE_MAX_SIZE",
    "AGENT_INTEGRATION_QUEUE_TIMEOUT_MS",
    "AGENT_INTEGRATION_QUERY_MAX_ROWS",
    "AGENT_INTEGRATION_HTTP_MAX_RESPONSE_BYTES",
    "NACOS_BASE_URL", "NACOS_NAMESPACE_ID", "NACOS_CONFIG_GROUP", "NACOS_MCP_POLICY_DATA_ID",
    "NACOS_AUTH_MODE", "NACOS_USERNAME", "NACOS_PASSWORD",
    "NACOS_QUERY_TIMEOUT_SECONDS", "MCP_DISCOVERY_TIMEOUT_SECONDS",
    "AGENT_MCP_SERVICE_ENABLED",
    "AGENT_MCP_SERVICE_NAME",
    "AGENT_MCP_CONTRACT_VERSION",
    "AGENT_MCP_BEARER_TOKEN",
    "AGENT_MCP_DELEGATION_SECRET",
    "AGENT_MCP_ALLOWED_ISSUERS",
    "AGENT_MCP_ALLOWED_HOSTS",
    "AGENT_MCP_ALLOWED_ORIGINS",
    "AGENT_MCP_DELEGATION_MAX_TTL_SECONDS",
    "AGENT_MCP_CONFIRMATION_MAX_TTL_SECONDS",
    "AGENT_MCP_ACCESS_CLOCK_SKEW_SECONDS",
    "AGENT_MCP_MAX_OUTPUT_BYTES",
    "AGENT_MCP_NACOS_ENABLED",
    "AGENT_MCP_NACOS_REQUIRED",
    "AGENT_MCP_NACOS_PUBLIC_HOST",
    "AGENT_MCP_NACOS_ENDPOINT_PORT",
    "AGENT_MCP_NACOS_ENDPOINT_SCHEME",
}
_CREDENTIALS = re.compile(r"(?:^|_)(?:API_KEY|TOKEN|SECRET|USERNAME|PASSWORD|AUTH_VALUE|DATABASE_URL)$")
_DESCRIPTION = re.compile(r"#.*[\u4e00-\u9fff].*，单位：[^，]+，(非敏感|敏感)")


def _read(path: Path, *, example: bool = False) -> dict[str, str]:
    if path.is_symlink() or not path.is_file():
        raise ValueError(f"{path}: expected a regular file")
    lines = path.read_text("utf-8-sig").splitlines()
    values = {}
    for index, raw in enumerate(lines):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        key, sep, value = line.partition("=")
        if "\0" in line or not sep or not re.fullmatch(r"[A-Z_][A-Z0-9_]*", key) or key in values:
            raise ValueError(f"{path}:{index + 1}: invalid or duplicate variable")
        if key in {"APP_ENV", "DATABASE_MIGRATION_CREDENTIAL_FILE", "FIRST_ADMIN_FILE", "AGENT_STARTUP_SOCKET", "AGENT_MIGRATION_INPUT"}:
            raise ValueError(f"{path}:{index + 1}: {key} is process-only")
        value = value.strip()
        if value.startswith(("'", '"')):
            if len(value) < 2 or value[-1] != value[0]:
                raise ValueError(f"{path}:{index + 1}: unclosed quoted value for {key}")
            value = value[1:-1]
        values[key] = value
        if not example:
            continue
        description = _DESCRIPTION.fullmatch(lines[index - 1].strip()) if index else None
        if not description:
            raise ValueError(f"{path}:{index + 1}: {key} requires a Chinese description, unit and sensitivity")
        sensitive = description[1] == "敏感"
        if _CREDENTIALS.search(key) and not sensitive:
            raise ValueError(f"{path}: {key} must be marked sensitive")
        if sensitive and value:
            raise ValueError(f"{path}: {key} must be empty")
    return values


def read_example(root: Path) -> dict[str, str]:
    path = root / ".env.example"
    values = _read(path, example=True)
    # Omission selects the endpoint default. A copied example must not force
    # the legacy "none" override onto a direct deployment.
    missing = CONFIG_KEYS - values.keys() - {"MODEL_THINKING_PARAM"}
    # A custom business can omit an application group. Shipped examples must keep it opt-in.
    for switch, fields in _APPLICATION_GROUPS.items():
        default = "local" if switch == "AUTH_LOGIN_MODE" else "false"
        if switch not in values:
            missing.difference_update({switch, *fields})
        elif values[switch] != default:
            raise ValueError(f"{path}: local example must set {switch}={default}")
    if missing:
        raise ValueError(f"{path}: missing keys: {sorted(missing)}")
    if values.get("AGENT_AUTH_MODE") != "development":
        raise ValueError(f"{path}: local example must set AGENT_AUTH_MODE=development")
    return values


def load_environment(root: Path, environ: MutableMapping[str, str] = os.environ) -> str:
    name = environ.get("APP_ENV", "local")
    if name not in ENVIRONMENTS:
        raise ValueError("APP_ENV must be local, test or production")
    if environ.get("PYTHON_DOTENV_DISABLED") == "1":
        return name
    path = root / f".env.{name}"
    if not path.exists() and not path.is_symlink():
        return name
    values = _read(path)
    for key, value in values.items():
        environ.setdefault(key, value)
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
