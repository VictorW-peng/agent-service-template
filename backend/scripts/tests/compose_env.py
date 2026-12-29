"""Keep deployment tests on their disposable Compose project and environment files."""
import json
import os
from pathlib import Path


def isolated_compose_env():
    project_vars = {"APP_ENV", "BACKEND_IMAGE", "BACKEND_PORT", "BIND_ADDRESS"}
    declaration = json.loads((Path(__file__).resolve().parents[2] / "startup.json").read_bytes())
    project_vars.update(i["key"] for i in declaration["inputs"] + declaration["business_inputs"])
    project_vars.update({"APP_ENV_FILE", "AGENT_TARGET_DIR", "AGENT_CERT_DIR", "AGENT_CONTAINER"})
    return {key: value for key, value in os.environ.items()
            if not key.startswith("COMPOSE_") and key not in project_vars}
