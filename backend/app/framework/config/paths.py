"""Both source and image layouts place the manifests one level above backend."""
import os
from pathlib import Path

APP = Path(__file__).resolve().parents[2]
ROOT = APP.parent.parent
BUSINESS_ROOT = APP / "business"
ENV_FILE = ROOT / ".env"
TEMPLATE_FILE = ROOT / "template.json"
APPLICATION_FILE = ROOT / "application.json"


def static_mcp_file() -> Path | None:
    path = os.getenv("AGENT_STATIC_MCP_FILE")
    return ROOT / path if path else None


def site_directory():
    return os.getenv("AGENT_SITE")


def workspace_directory() -> Path:
    return Path(os.getenv("AGENT_WORKSPACE_DIR", ".agent-workspace")).absolute()


def skills_directory() -> Path | None:
    path = os.getenv("AGENT_SKILLS_DIR", "").strip()
    if not path:
        return None
    root = ROOT / path
    actual, workspace = root.resolve(), workspace_directory().resolve()
    if actual.is_relative_to(workspace) or workspace.is_relative_to(actual):
        raise ValueError("AGENT_SKILLS_DIR and AGENT_WORKSPACE_DIR must be separate")
    return root
