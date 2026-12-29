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
    assert app["environment"]["APP_ENV"] == "${APP_ENV:-local}"
    assert app["env_file"] == [{"path": ".env.${APP_ENV:-local}.compose.local", "required": True, "format": "raw"}]
    assert app["environment"]["AGENT_WORKSPACE_DIR"] == "/service/workspace"
    assert app["volumes"] == ["agent-workspace:/service/workspace", "./.startup:/service/backend/.startup:ro"]
    assert app["ports"] == ["${BIND_ADDRESS:-127.0.0.1}:${BACKEND_PORT:-15002}:8000"]


def test_production_compose_uses_existing_image_and_read_only_runtime_configuration():
    config = yaml.safe_load((ROOT / "deploy/compose/compose.yaml").read_text(encoding="utf-8"))
    assert list(config["services"]) == ["app"]
    app = config["services"]["app"]
    assert "build" not in app and app["pull_policy"] == "never"
    assert app["restart"] == "unless-stopped"
    assert app["environment"] == {"APP_ENV": "production", "AGENT_WORKSPACE_DIR": "/service/workspace"}
    assert "env_file" not in app
    workspace, private, binding = app["volumes"]
    assert binding["read_only"] and binding["target"] == "/service/backend/.startup"
    assert "MIGRATION" not in str(app) and "FIRST_ADMIN" not in str(app)
    assert workspace == "agent-workspace:/service/workspace"
    assert private["target"] == "/service/backend/.env.production"
    assert private["read_only"] and not private["bind"]["create_host_path"]
    assert app["ports"] == ["${BIND_ADDRESS:-127.0.0.1}:${BACKEND_PORT:-15002}:8000"]
    probe = app["healthcheck"]["test"]
    assert probe[:4] == ["CMD", ".venv/bin/python", "-m", "app.framework.config.health"]
    assert "--expected-name" in probe and "--expected-version" in probe


def test_job_mounts_are_scoped(tmp_path, monkeypatch):
    import runpy
    import shutil
    import subprocess

    for name in ("source/launch.py", "compose/auto.py"):
        shutil.copy(ROOT / "deploy" / name, tmp_path)
    compose = runpy.run_path(str(tmp_path / "auto.py"))["Compose"]
    runner = object.__new__(compose)
    runner.runtime, runner.migration = 101, 102
    runner.file = tmp_path / "task.json"
    runner.image = "immutable"
    runner.target = tmp_path
    monkeypatch.setenv("RELEASE_NAME", "sample")
    monkeypatch.setenv("RELEASE_VERSION", "1.0.0")
    monkeypatch.setenv("FIRST_ADMIN_FILE", "excluded")
    monkeypatch.setattr(subprocess, "Popen", lambda args, **opts: (args, opts))
    names = set()
    for phase in ("check", "db-migrate", "start"):
        args, options = runner.start(phase, tmp_path / phase / "control")
        command = " ".join(map(str, args))
        names.add(args[args.index("--name") + 1])
        assert ("compose.prepare.yaml" in command) == (phase == "db-migrate")
        assert ("task.json" in command) == (phase == "db-migrate")
        assert ("DATABASE_MIGRATION_CREDENTIAL_FILE" in command) == (phase == "db-migrate")
        assert ("--service-ports" in args) == (phase == "start")
        assert "--rm" in args and options["env"]["RELEASE_IMAGE"] == runner.image
        assert not {"FIRST_ADMIN_FILE", "DATABASE_MIGRATION_CREDENTIAL_FILE"} & options["env"].keys()
    assert len(names) == 3
    assert runner.file is None
    volume, = yaml.safe_load((ROOT / "compose.prepare.yaml").read_text())["services"]["app"]["volumes"]
    assert volume["target"] == "/service/backend/.startup" and not volume["read_only"]
