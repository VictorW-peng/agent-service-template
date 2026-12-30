import json
import subprocess
import sys
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from threading import Thread

import yaml

from compose_env import isolated_compose_env


ROOT = Path(__file__).resolve().parents[2]


def test_compose_tests_do_not_inherit_local_files_or_ports(monkeypatch):
    keys = {"COMPOSE_ENV_FILES", "COMPOSE_FILE", "APP_ENV", "BIND_ADDRESS", "BACKEND_IMAGE", "BACKEND_PORT",
            "DATABASE_HOST", "DATABASE_PASSWORD", "AGENT_TARGET_DIR", "APP_ENV_FILE", "FIRST_ADMIN_FILE"}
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
    assert "!startup.json" in (ROOT / ".dockerignore").read_text()
    assert "AGENT_CONTAINER=1" in dockerfile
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
    assert app["environment"]["APP_ENV"] == "local"
    assert app["environment"]["APP_ENV_FILE"] == "/run/config/local.env"
    assert app["environment"]["DATABASE_HOST"] is None
    assert "env_file" not in app
    assert app["environment"]["AGENT_WORKSPACE_DIR"] == "/service/workspace"
    _, private, targets = app["volumes"]
    assert private["source"] == "./.env.local" and private["read_only"]
    assert targets["target"] == "/service/backend/.startup/targets" and targets["read_only"]
    assert app["ports"] == ["${BIND_ADDRESS:-127.0.0.1}:${BACKEND_PORT:-15002}:8000"]


def test_production_compose_uses_existing_image_and_read_only_runtime_configuration():
    config = yaml.safe_load((ROOT / "deploy/compose/compose.yaml").read_text(encoding="utf-8"))
    assert list(config["services"]) == ["app"]
    app = config["services"]["app"]
    assert "build" not in app and app["pull_policy"] == "never"
    assert app["restart"] == "unless-stopped"
    assert app["environment"]["APP_ENV"] == "production" and "APP_ENV_FILE" not in app["environment"]
    assert "env_file" not in app
    workspace, binding = app["volumes"]
    private, = yaml.safe_load((ROOT / "deploy/compose/compose.file.yaml").read_text())["services"]["app"]["volumes"]
    assert binding["read_only"] and binding["target"] == "/service/backend/.startup/targets"
    assert "MIGRATION_CREDENTIAL" not in str(app) and "FIRST_ADMIN" not in str(app)
    assert workspace == "agent-workspace:/service/workspace"
    assert private["target"] == "/run/config/production.env"
    assert private["read_only"] and not private["bind"]["create_host_path"]
    assert app["ports"] == ["${BIND_ADDRESS:-127.0.0.1}:${BACKEND_PORT:-15002}:8000"]
    probe = app["healthcheck"]["test"]
    assert probe[:4] == ["CMD", ".venv/bin/python", "-m", "app.framework.config.health"]
    assert "--expected-name" in probe and "--expected-version" in probe


def test_job_mounts_are_scoped():
    volume, = yaml.safe_load((ROOT / "compose.prepare.yaml").read_text())["services"]["app"]["volumes"]
    assert volume["target"] == "/service/backend/.startup/targets" and not volume["read_only"]
    for name in ("compose.yaml", "deploy/compose/compose.yaml"):
        app = yaml.safe_load((ROOT / name).read_text())["services"]["app"]
        assert "FIRST_ADMIN_FILE" not in app["environment"]
        assert app["environment"]["DATABASE_MIGRATION_MODE"] is None
        assert not any("CREDENTIAL" in key for key in app["environment"])


def test_local_compose_healthcheck_uses_mounted_prefix(tmp_path):
    from app.framework.config.settings import PROJECT

    app = yaml.safe_load((ROOT / "compose.yaml").read_text("utf-8"))["services"]["app"]
    probe = app["healthcheck"]["test"]
    assert probe == ["CMD", ".venv/bin/python", "-m", "app.framework.config.health",
                     "--host", "127.0.0.1", "--port", "8000"]
    private = tmp_path / "local.env"
    private.write_text("AGENT_API_PREFIX=/api/agent\nRUN_TIMEOUT_SECONDS=invalid\n")
    env = dict(isolated_compose_env(), APP_ENV=app["environment"]["APP_ENV"], APP_ENV_FILE=str(private))
    paths = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            paths.append(self.path)
            self.send_response(200)
            self.end_headers()
            self.wfile.write(json.dumps(dict(status="ok", app=PROJECT["name"], version=PROJECT["version"],
                                             model_configured=False)).encode())

    with HTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = Thread(target=server.serve_forever, args=(0.01,))
        thread.start()
        try:
            # Run the declared module with an ephemeral port instead of claiming port 8000.
            subprocess.run([sys.executable, "-B", "-S", *probe[2:-1], str(server.server_port)],
                           cwd=ROOT, env=env, check=True, timeout=15)
        finally:
            server.shutdown()
            thread.join()
    assert paths == ["/api/agent/health"]
