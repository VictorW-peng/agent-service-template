from pathlib import Path

import yaml

from compose_env import isolated_compose_env


ROOT = Path(__file__).resolve().parents[2]


def test_compose_tests_do_not_inherit_local_files_or_ports(monkeypatch):
    keys = {"COMPOSE_ENV_FILES", "COMPOSE_FILE", "APP_ENV", "BIND_ADDRESS", "BACKEND_IMAGE", "BACKEND_PORT"}
    for key in keys:
        monkeypatch.setenv(key, "host-value")
    monkeypatch.setenv("AGENT_DOCKER_WSL", "1")
    env = isolated_compose_env()
    assert keys.isdisjoint(env)
    assert env["AGENT_DOCKER_WSL"] == "1"


def test_production_image_and_single_service_debug_compose():
    dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    stages = [line.split()[-1] for line in dockerfile.splitlines() if line.startswith("FROM ")]
    assert stages == ["sources", "dependencies", "backend"]
    assert "ENV APP_ENV=production" in dockerfile
    assert ".env." not in dockerfile
    ignored = (ROOT / ".dockerignore").read_text(encoding="utf-8").splitlines()
    assert "**/.env" in ignored and "**/.env.*" in ignored
    assert not any(line.startswith(("!.env", "!**/.env")) for line in ignored)
    assert "frontend" not in dockerfile
    services = yaml.safe_load((ROOT / "compose.yaml").read_text(encoding="utf-8"))["services"]
    assert list(services) == ["app"]
    app = services["app"]
    assert app["build"]["context"] == "."
    assert app["build"]["target"] == "backend"
    assert app["environment"]["APP_ENV"] == "${APP_ENV:-local}"
    assert app["env_file"] == [{"path": ".env.${APP_ENV:-local}", "required": False}]
    assert app["environment"]["AGENT_WORKSPACE_DIR"] == "/service/workspace"
    assert app["volumes"] == ["agent-workspace:/service/workspace"]
    assert app["ports"] == ["${BIND_ADDRESS:-127.0.0.1}:${BACKEND_PORT:-15002}:8000"]
