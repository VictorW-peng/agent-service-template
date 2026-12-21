"""Keep deployment tests on their disposable Compose project and environment files."""
import os


def isolated_compose_env():
    project_vars = {"APP_ENV", "BACKEND_IMAGE", "BACKEND_PORT", "BIND_ADDRESS"}
    return {key: value for key, value in os.environ.items()
            if not key.startswith("COMPOSE_") and key not in project_vars}
