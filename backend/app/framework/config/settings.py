import os
import json
import math
from uuid import NAMESPACE_URL, uuid5

from dotenv import load_dotenv

from .paths import APPLICATION_FILE, ENV_FILE, TEMPLATE_FILE

load_dotenv(ENV_FILE)
TEMPLATE = json.loads(TEMPLATE_FILE.read_text(encoding="utf-8"))
PROJECT = (json.loads(APPLICATION_FILE.read_text(encoding="utf-8")) if APPLICATION_FILE.exists()
           else {"name": "agent-service-template-backend", "version": TEMPLATE["version"]})
TEMPLATE_VERSION = PROJECT.get("baseline", TEMPLATE)["version"]

MODEL_ENV = ("OPENAI_BASE_URL", "OPENAI_API_KEY", "OPENAI_MODEL")


def service_identity() -> tuple[str, str]:
    user = os.getenv("AGENT_PRINCIPAL_ID") or PROJECT["name"]
    agent_name = os.getenv("AGENT_ID") or PROJECT["name"]
    # SDK SQL uses globally unique record IDs even though reads are owner-scoped.
    return user, uuid5(NAMESPACE_URL, f"template:{len(user)}:{user}:{agent_name}").hex


def auth_mode() -> str:
    mode = os.getenv("AGENT_AUTH_MODE", "required")
    if mode not in ("required", "development"):
        raise ValueError("AGENT_AUTH_MODE must be required or development")
    return mode


def missing_settings() -> list[str]:
    return [name for name in MODEL_ENV if not os.getenv(name, "").strip()]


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
