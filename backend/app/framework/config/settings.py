import os
import json
import math
from collections import ChainMap
from collections.abc import Mapping, MutableMapping
from dataclasses import dataclass
from decimal import Decimal
from threading import RLock
from uuid import NAMESPACE_URL, uuid5

from .startup_contract import valid_value
from .environment import (
    INPUTS, TimeoutSettings, declarations_for, load_environment, resolve_api_prefix, resolve_server_listener,
    resolve_shutdown_timeout, run_token_limit, timeout_seconds, valid_token_limit,
    resolve_window_values, validate_environment,
)
from .paths import APPLICATION_FILE, ROOT, TEMPLATE_FILE

TEMPLATE = json.loads(TEMPLATE_FILE.read_text(encoding="utf-8"))
PROJECT = (json.loads(APPLICATION_FILE.read_text(encoding="utf-8")) if APPLICATION_FILE.exists()
           else {"name": "agent-service-template-backend", "version": TEMPLATE["version"]})
TEMPLATE_VERSION = PROJECT.get("baseline", TEMPLATE)["version"]

MODEL_ENV = ("OPENAI_BASE_URL", "OPENAI_API_KEY", "OPENAI_MODEL")
APP_ENV = os.environ.get("APP_ENV", "local")
_published_env = APP_ENV
_binding_lock = RLock()


@dataclass(frozen=True, repr=False)
class _Binding:
    selector: tuple
    injected: dict[str, str]
    after: dict[str, str]
    defaults: set[str]


_binding: _Binding | None = None
_binding_history: list[_Binding] = []
_SELECTORS = {"APP_ENV", "APP_ENV_FILE", "PYTHON_DOTENV_DISABLED", "AGENT_CONTAINER"}


def selected_environment() -> str:
    # A module override is independent of the last selector published by bind_environment.
    return APP_ENV if APP_ENV != _published_env else os.environ.get("APP_ENV", "local")


def _inherited_values(current):
    # patch.dict can restore an older binding just before the caller changes
    # APP_ENV again. Match the non-selector profile, including overrides, rather
    # than treating a single equal value in a fresh process as inherited.
    values = {k: v for k, v in current.items() if k not in _SELECTORS}
    source = None
    best = 0
    for binding in reversed(_binding_history):
        matching = {k for k, v in values.items() if binding.after.get(k) == v}
        # A restore may remove and override defaults at the same time. Require
        # at least half of the baseline to distinguish it from sparse fresh input.
        if len(binding.defaults & matching) * 2 < len(binding.defaults):
            continue
        if len(matching) > best:
            source, best = binding, len(matching)
    if source is None:
        return {}

    inherited = dict(source.injected)
    # Only the last binding can have just been partially rolled back. An older
    # snapshot can also match explicit overrides applied to a fresh binding.
    if source is not _binding:
        return inherited
    for binding in reversed(_binding_history):
        if binding.selector == source.selector:
            continue
        for key, value in binding.injected.items():
            if key not in inherited and values.get(key) == value and source.after.get(key) != value:
                inherited[key] = value
    return inherited


def bind_environment(environ: MutableMapping[str, str] = os.environ, *, root=ROOT, action="start") -> str:
    """Publish only a fully validated selection. Explicit mappings stay isolated."""
    global APP_ENV, _published_env, _binding
    if environ is not os.environ:
        return load_environment(root, environ, action=action)
    with _binding_lock:
        name = selected_environment()
        selector = (root, name, environ.get("APP_ENV_FILE"), environ.get("PYTHON_DOTENV_DISABLED"),
                    environ.get("AGENT_CONTAINER"))
        declarations = declarations_for(root)
        managed = declarations.keys() | _SELECTORS
        current = {k: environ[k] for k in managed & environ.keys()}
        if _binding and _binding.selector == selector and _binding.after == current:
            validate_environment(name, declarations, environ, action=action, process=environ)
        else:
            injected = _inherited_values(current)
            process = {k: v for k, v in environ.items() if injected.get(k) != v}
            process["APP_ENV"] = name
            supplied = set(process)
            load_environment(root, process, action=action)
            updates = {k: process[k] for k in process.keys() - supplied}
            for key in injected.keys() - process.keys():
                environ.pop(key, None)
            environ.update(updates)
            after = {k: environ[k] for k in managed & environ.keys()}
            defaults = {key for key, item in declarations.items() if name in item["defaults"]}
            _binding = _Binding(selector, updates, after, defaults)
            if _binding in _binding_history:
                _binding_history.remove(_binding)
            _binding_history.append(_binding)
        if APP_ENV == _published_env:
            APP_ENV = _published_env = name
        return name


def ensure_environment(*, action="start") -> None:
    bind_environment(action=action)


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
    name = selected_environment() if environ is None else env.get("APP_ENV", "local")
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
    field = "max_tokens" if "max_tokens" in generation else "max_completion_tokens"
    maximum = generation.get(field, 0)
    size, reserve, ratio = resolve_window_values(environ, maximum=maximum, default_ratio=context_config.trigger_ratio)
    if (field in generation and maximum <= 0) or maximum > reserve:
        raise ValueError(f"Expected positive {field} <= MODEL_OUTPUT_RESERVE < MODEL_CONTEXT_WINDOW")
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
