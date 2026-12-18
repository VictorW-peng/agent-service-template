"""Both source and image layouts place the manifests one level above backend."""
import os
from pathlib import Path

APP = Path(__file__).resolve().parents[2]
ROOT = APP.parent.parent
BUSINESS_ROOT = APP / "business"
ENV_FILE = ROOT / ".env"
TEMPLATE_FILE = ROOT / "template.json"
APPLICATION_FILE = ROOT / "application.json"


def site_directory():
    return os.getenv("AGENT_SITE")


def workspace_directory() -> Path:
    return Path(os.getenv("AGENT_WORKSPACE_DIR", ".agent-workspace")).absolute()
