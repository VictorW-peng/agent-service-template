from pathlib import Path
import os
import json

from dotenv import load_dotenv


BACKEND = Path(__file__).resolve().parents[1]
load_dotenv(BACKEND.parent / ".env")
TEMPLATE = json.loads((BACKEND.parent / "template.json").read_text(encoding="utf-8"))
application = BACKEND.parent / "application.json"
PROJECT = (json.loads(application.read_text(encoding="utf-8")) if application.exists()
           else {"name": "agent-service-template-backend", "version": TEMPLATE["version"]})
TEMPLATE_VERSION = PROJECT.get("baseline", TEMPLATE)["version"]

MODEL_ENV = ("OPENAI_BASE_URL", "OPENAI_API_KEY", "OPENAI_MODEL")


def missing_settings() -> list[str]:
    return [name for name in MODEL_ENV if not os.getenv(name, "").strip()]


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
        self.access_token = os.getenv("NACOS_ACCESS_TOKEN", "")
