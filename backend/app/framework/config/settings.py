import os
import json
import math
from collections import ChainMap
from collections.abc import Mapping, MutableMapping
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from uuid import NAMESPACE_URL, uuid5

from .startup_contract import valid_value
from .environment import (
    INPUTS, TimeoutSettings, declarations_for, load_environment, resolve_api_prefix, resolve_server_listener,
    resolve_shutdown_timeout, run_token_limit, timeout_seconds, valid_token_limit,
    validate_business_inputs, validate_environment,
)
from .paths import APPLICATION_FILE, ROOT, TEMPLATE_FILE

TEMPLATE = json.loads(TEMPLATE_FILE.read_text(encoding="utf-8"))
PROJECT = (json.loads(APPLICATION_FILE.read_text(encoding="utf-8")) if APPLICATION_FILE.exists()
           else {"name": "agent-service-template-backend", "version": TEMPLATE["version"]})
TEMPLATE_VERSION = PROJECT.get("baseline", TEMPLATE)["version"]

MODEL_ENV = ("OPENAI_BASE_URL", "OPENAI_API_KEY", "OPENAI_MODEL")
_bound_root = ROOT


def bind_environment(environ: MutableMapping[str, str] = os.environ, *, root=ROOT, action="start") -> str:
    """Bind process defaults once. A supplied mapping stays independent of the process."""
    if environ is not os.environ:
        return load_environment(root, environ, action=action)
    global APP_ENV, _bound_root
    if "APP_ENV" not in globals() or root != _bound_root:
        APP_ENV = load_environment(root, environ, action=action)
        _bound_root = root
    else:
        # Successive commands can have different action-scoped requirements.
        validate_environment(environ.get("APP_ENV", APP_ENV), declarations_for(root), environ,
                             action=action, container=environ.get("AGENT_CONTAINER"))
    return APP_ENV


def ensure_environment(*, action=None) -> None:
    if "APP_ENV" not in globals():
        bind_environment(action=action or "start")
    elif action is not None:
        validate_business_inputs(APP_ENV, declarations_for(_bound_root), os.environ,
                                 action=action, container=os.getenv("AGENT_CONTAINER"))


def __getattr__(name):
    if name == "APP_ENV":
        return bind_environment()
    raise AttributeError(name)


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


def service_identity(environ: Mapping[str, str] | None = None) -> tuple[str, str]:
    env = os.environ if environ is None else environ
    user = env.get("AGENT_PRINCIPAL_ID") or PROJECT["name"]
    agent_name = env.get("AGENT_ID") or PROJECT["name"]
    # SDK SQL uses globally unique record IDs even though reads are owner-scoped.
    return user, uuid5(NAMESPACE_URL, f"template:{len(user)}:{user}:{agent_name}").hex


def auth_mode(environ: Mapping[str, str] | None = None, *, debug_model_requests: bool = False) -> str:
    env = os.environ if environ is None else environ
    name = env.get("APP_ENV", "local")
    if environ is None:
        name = globals().get("APP_ENV", name)
    mode = env.get("AGENT_AUTH_MODE", "required")
    if mode not in ("required", "development"):
        raise ValueError("AGENT_AUTH_MODE must be required or development")
    if name != "local" and mode != "required":
        raise ValueError(f"AGENT_AUTH_MODE must be required in {name}")
    if debug_model_requests and mode != "development":
        raise ValueError("debug_model_requests requires AGENT_AUTH_MODE=development")
    return mode


def missing_settings(environ: Mapping[str, str] | None = None) -> list[str]:
    env = os.environ if environ is None else environ
    return [name for name in MODEL_ENV
            if not valid_value(INPUTS[name], raw := env.get(name, ""))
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


class NacosSettings:
    """Connection settings are read once per application lifespan."""

    def __init__(self, environ: Mapping[str, str] | None = None):
        env = os.environ if environ is None else environ
        self.base_url = env.get("NACOS_BASE_URL", "").strip().rstrip("/")
        self.namespace = env.get("NACOS_NAMESPACE_ID", "").strip()
        self.config_group = env.get("NACOS_CONFIG_GROUP", "").strip() or "DEFAULT_GROUP"
        self.data_id = env.get("NACOS_MCP_POLICY_DATA_ID", "").strip()
        self.auth_mode = env.get("NACOS_AUTH_MODE", "").strip()
        self.username = env.get("NACOS_USERNAME", "")
        self.password = env.get("NACOS_PASSWORD", "")
