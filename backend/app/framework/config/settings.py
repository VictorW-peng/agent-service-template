import os
import json
import math
from collections import ChainMap
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from uuid import NAMESPACE_URL, uuid5

from .startup_contract import valid_value
from .environment import INPUTS, load_environment, resolve_api_prefix, resolve_server_listener, resolve_shutdown_timeout
from .paths import APPLICATION_FILE, ROOT, TEMPLATE_FILE

try:
    APP_ENV = load_environment(ROOT)
except ValueError as error:
    # A failed bootstrap cannot export its diagnostics to the CLI. Carry only the
    # declared key across that boundary, retaining the original exception type.
    from .startup import config_error

    error.startup_config_key = config_error(error).item["key"]
    raise
TEMPLATE = json.loads(TEMPLATE_FILE.read_text(encoding="utf-8"))
PROJECT = (json.loads(APPLICATION_FILE.read_text(encoding="utf-8")) if APPLICATION_FILE.exists()
           else {"name": "agent-service-template-backend", "version": TEMPLATE["version"]})
TEMPLATE_VERSION = PROJECT.get("baseline", TEMPLATE)["version"]

MODEL_ENV = ("OPENAI_BASE_URL", "OPENAI_API_KEY", "OPENAI_MODEL")


def api_prefix(override: str | None = None) -> str:
    return resolve_api_prefix(os.environ if override is None else {"AGENT_API_PREFIX": override})


def server_listener(host: str | None = None, port: str | None = None) -> tuple[str, int]:
    overrides = {}
    if host is not None:
        overrides["SERVER_HOST"] = host
    if port is not None:
        overrides["SERVER_PORT"] = port
    return resolve_server_listener(ChainMap(overrides, os.environ))


def shutdown_timeout() -> float:
    return resolve_shutdown_timeout(os.environ)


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


def service_identity() -> tuple[str, str]:
    user = os.getenv("AGENT_PRINCIPAL_ID") or PROJECT["name"]
    agent_name = os.getenv("AGENT_ID") or PROJECT["name"]
    # SDK SQL uses globally unique record IDs even though reads are owner-scoped.
    return user, uuid5(NAMESPACE_URL, f"template:{len(user)}:{user}:{agent_name}").hex


def auth_mode(*, debug_model_requests: bool = False) -> str:
    mode = os.getenv("AGENT_AUTH_MODE", "required")
    if mode not in ("required", "development"):
        raise ValueError("AGENT_AUTH_MODE must be required or development")
    if APP_ENV != "local" and mode != "required":
        raise ValueError(f"AGENT_AUTH_MODE must be required in {APP_ENV}")
    if debug_model_requests and mode != "development":
        raise ValueError("debug_model_requests requires AGENT_AUTH_MODE=development")
    return mode


def missing_settings() -> list[str]:
    return [name for name in MODEL_ENV
            if not valid_value(INPUTS[name], raw := os.getenv(name, ""))
            or not (value := raw.strip()) or value.startswith("REPLACE_WITH_")
            or value.lower() in {"placeholder", "change_me", "changeme"}]


@dataclass(frozen=True)
class Window:
    size: int
    output_reserve: int
    trigger_ratio: Decimal
    recent_tokens: int

    @property
    def available(self):
        return self.size - self.output_reserve

    @property
    def trigger(self):
        return math.ceil(self.available * self.trigger_ratio)


def resolve_window(environ, generation, context_config) -> Window:
    def positive_integer(name, default):
        raw = environ.get(name, "").strip()
        if not raw:
            return default
        try:
            if raw.isdecimal() and (value := int(raw)) > 0:
                return value
        except ValueError:
            pass
        raise ValueError(f"{name} must be a positive integer")

    size = positive_integer("MODEL_CONTEXT_WINDOW", 1_000_000)
    field = "max_tokens" if "max_tokens" in generation else "max_completion_tokens"
    maximum = generation.get(field, 0)
    reserve = positive_integer("MODEL_OUTPUT_RESERVE", max(maximum, min(8192, max(1, size // 8))))
    if (field in generation and maximum <= 0) or maximum > reserve or reserve >= size:
        raise ValueError(f"Expected positive {field} <= MODEL_OUTPUT_RESERVE < MODEL_CONTEXT_WINDOW")
    raw = environ.get("MODEL_COMPRESSION_TRIGGER_RATIO", "").strip()
    try:
        ratio = Decimal(raw or str(context_config.trigger_ratio))
    except InvalidOperation:
        ratio = Decimal("NaN")
    if not ratio.is_finite() or not 0 < ratio <= Decimal("0.9") or "_" in raw:
        raise ValueError("MODEL_COMPRESSION_TRIGGER_RATIO (ContextConfig.trigger_ratio) must be in (0, 0.9]")
    conflicts = [f"ContextConfig.{name}" for name in ("reserve_ratio", "context_buffer_ratio")
                 if not getattr(context_config, name) < float(ratio)]
    if conflicts:
        raise ValueError(f"{', '.join(conflicts)} must be smaller than MODEL_COMPRESSION_TRIGGER_RATIO")
    recent = math.floor((size - reserve) * Decimal(str(context_config.reserve_ratio)))
    return Window(size, reserve, ratio, recent)


def timeout_seconds(name: str, default: float) -> float:
    value = os.getenv(name, "").strip()
    try:
        seconds = float(value) if value else default
        if math.isfinite(seconds) and seconds > 0:
            return seconds
    except ValueError:
        pass
    raise ValueError(f"{name} must be a positive finite number of seconds")


class TimeoutSettings:
    """Read once at startup. Each model call owns its own countdowns."""

    def __init__(self):
        self.connect = timeout_seconds("MODEL_CONNECT_TIMEOUT_SECONDS", 10)
        self.first_response = timeout_seconds("MODEL_FIRST_RESPONSE_TIMEOUT_SECONDS", 60)
        self.stream_idle = timeout_seconds("MODEL_STREAM_IDLE_TIMEOUT_SECONDS", 60)
        self.mcp_call = timeout_seconds("MCP_CALL_TIMEOUT_SECONDS", 20)
        self.access = timeout_seconds("AGENT_ACCESS_TIMEOUT_SECONDS", 5)
        self.access_recheck = timeout_seconds("AGENT_ACCESS_RECHECK_SECONDS", 15)
        self.confirmation = timeout_seconds("AGENT_CONFIRMATION_TIMEOUT_SECONDS", 120)
        self.run = timeout_seconds("RUN_TIMEOUT_SECONDS", 600)


class NacosSettings:
    """Connection settings are read once per application lifespan."""

    def __init__(self):
        self.base_url = os.getenv("NACOS_BASE_URL", "").strip().rstrip("/")
        self.namespace = os.getenv("NACOS_NAMESPACE_ID", "").strip()
        self.config_group = os.getenv("NACOS_CONFIG_GROUP", "").strip() or "DEFAULT_GROUP"
        self.data_id = os.getenv("NACOS_MCP_POLICY_DATA_ID", "").strip()
        self.auth_mode = os.getenv("NACOS_AUTH_MODE", "").strip()
        self.username = os.getenv("NACOS_USERNAME", "")
        self.password = os.getenv("NACOS_PASSWORD", "")
