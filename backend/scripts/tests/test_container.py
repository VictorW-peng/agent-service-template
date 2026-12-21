from pathlib import Path

import yaml


ROOT = Path(__file__).resolve().parents[2]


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
