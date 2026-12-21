import gzip
import json
import os
import runpy
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from release import docker

ROOT = Path(__file__).resolve().parents[2]


def git(*args):
    return subprocess.check_output(["git", *args]).decode().strip()


def save(path, data):
    Path(path).write_text(json.dumps(data), encoding="utf-8")


class ImageRelease(unittest.TestCase):
    def setUp(self):
        environment = patch.dict(os.environ, {"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1",
                                              "GIT_CONFIG_COUNT": "0"})
        environment.start()
        self.addCleanup(environment.stop)
        before = Path.cwd()
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.addCleanup(os.chdir, before)
        self.directory = Path(directory.name)
        self.template = self.directory / "template"
        self.new_repo(self.template)
        self.source = self.template.as_posix()

    def new_repo(self, path):
        path.mkdir()
        os.chdir(path)
        git("init", "-b", "main")
        git("config", "user.name", "Test")
        git("config", "user.email", "test@example.invalid")
        git("config", "commit.gpgsign", "false")
        git("config", "core.autocrlf", "false")

    def commit(self, subject):
        git("add", ".")
        git("commit", "-m", subject)
        return git("rev-parse", "HEAD")

    def application(self, mount, app_name, tag):
        self.root = self.template / mount
        (self.root / "scripts").mkdir(parents=True, exist_ok=True)
        for script in ("release.py", "package_sources.py", "template.py"):
            shutil.copy2(ROOT / "scripts" / script, self.root / "scripts")
        save(self.root / "template.json", {"repository": self.source, "version": "0.1.0"})
        baseline = {"version": "0.1.0", "commit": self.commit("template")}
        save(self.root / "application.json", {
            "name": app_name, "version": "1.0.0", "template": self.source,
            "created_from": baseline, "baseline": baseline,
            "backend_dir": mount, "frontend_dir": None,
        })
        commit = self.commit("application")
        git("tag", tag)
        return commit

    def release(self, tag, registry="local", push=True):
        cli = self.root / "scripts/release.py"
        argv = [str(cli), tag, "--registry", registry, "--output", str(self.directory)]
        if push:
            argv.append("--push")
        with patch.object(sys, "argv", argv):
            runpy.run_path(str(cli), run_name="__main__")

    def test_monorepo_exports_only_tagged_service_and_resumes_push(self):
        Path("frontend").mkdir()
        Path("frontend/other.txt").write_text("other service")
        self.check_delivery("agent", "agent/v1.0.0")

    def test_repository_tag_for_nested_service(self):
        self.check_delivery("services/agent", "v1.0.0")

    def test_standalone_service(self):
        self.check_delivery(".", "v1.0.0")

    def test_tracked_runtime_files_never_enter_build_context(self):
        Path("agent/app").mkdir(parents=True)
        for name in (".env", ".env.example", ".env.local", ".env.test", ".env.production", "app/.env.test"):
            (Path("agent") / name).write_text("SYNTHETIC=value\n")
        self.check_delivery("agent", "v1.0.0")

    def check_delivery(self, mount, tag):
        root = Path(mount)
        root.mkdir(parents=True, exist_ok=True)
        (root / "Dockerfile").write_text("FROM scratch AS backend")
        (root / ".gitignore").write_text("/build.env\n")
        (root / "build.env").write_text("PIP_INDEX_URL=https://mirror.lan/simple")
        commit = self.application(mount, "equipment-agent", tag)
        image = "local/equipment-agent:1.0.0"
        pushed = []
        labels = {}
        popen = subprocess.Popen

        def docker_process(command, *args, **kwargs):
            if command[0] != "docker":
                return popen(command, *args, **kwargs)
            op = command[1]
            if op == "build":
                self.assertEqual(command[command.index("--target") + 1], "backend")
                self.assertEqual(command[command.index("-t") + 1], image)
                self.assertIn("PIP_INDEX_URL=https://mirror.lan/simple", command)
                with tarfile.open(fileobj=kwargs["stdin"], mode="r|") as archive:
                    self.assertEqual({m.name for m in archive if m.isfile()}, {
                        ".gitignore", "Dockerfile", "scripts/package_sources.py", "scripts/release.py",
                        "scripts/template.py", "application.json", "template.json"})
                labels.update(command[i + 1].split("=", 1) for i, arg in enumerate(command) if arg == "--label")
                output = ""
            else:
                self.assertEqual(command[-1], image)
                if op == "buildx":
                    if not pushed:
                        return popen([sys.executable, "-c", "import sys; sys.exit('manifest unknown')"], **kwargs)
                    output = json.dumps({"config": {"digest": "built"}})
                elif op == "image" and command[2] == "ls":
                    output = "built" if labels else ""
                elif op == "image" and command[2] == "inspect":
                    output = json.dumps([{"Config": {"Labels": labels}, "Id": "built"}])
                elif op == "push":
                    pushed.append(image)
                    output = ""
                elif op == "save":
                    output = image
                else:
                    self.fail(command)
            return popen([sys.executable, "-c", f"print({output!r})"], **kwargs)

        with patch("subprocess.Popen", side_effect=docker_process), patch.dict(
                os.environ, {"PIP_INDEX_URL": "", "AGENT_DOCKER_WSL": ""}):
            self.release(tag)
            self.release(tag)
            self.assertEqual(labels["io.agentos.image.role"], "backend")
            labels["io.agentos.image.role"] = "other"
            with self.assertRaisesRegex(SystemExit, "conflicts"):
                self.release(tag)
        self.assertEqual(pushed, [image])
        self.assertEqual(labels["org.opencontainers.image.revision"], commit)
        self.assertEqual(labels["org.opencontainers.image.version"], "1.0.0")
        with gzip.open(self.directory / "equipment-agent-1.0.0.tar.gz", "rt") as archive:
            self.assertEqual(archive.read().strip(), image)

    def test_release_cli_rejects_a_missing_application_name_before_building(self):
        self.application(".", None, "v1.0.0")
        result = subprocess.run([sys.executable, "-B", "scripts/release.py", "v1.0.0",
                                 "--registry", "local", "--output", str(self.directory)],
                                capture_output=True, text=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Application name", result.stderr)
        self.assertNotIn("Traceback", result.stderr)

    def test_wrong_version_and_dirty_checkout_block_release(self):
        self.application(".", "equipment-agent", "v1.0.0")
        git("tag", "v2.0.0")
        with self.assertRaisesRegex(SystemExit, "must agree"):
            self.release("v2.0.0")
        Path("untracked").write_text("dirty")
        with self.assertRaisesRegex(SystemExit, "clean working tree"):
            self.release("v1.0.0")

    @unittest.skipUnless(os.getenv("RUN_IMAGE_RELEASE_TEST"), "requires Docker")
    def test_real_image_delivery(self):
        # Use the production build for deployment acceptance or a tiny fixture for fast delivery checks.
        from uuid import uuid4
        app_name = "delivery-test-" + uuid4().hex[:12]
        registry = os.environ.get("TEST_IMAGE_REGISTRY", "localhost")
        image = f"{registry}/{app_name}:1.0.0"
        mode = os.environ.get("RUN_FULL_IMAGE_RELEASE_TEST")
        full = mode in ("1", "sqlite")
        database = "${IMAGE_TEST_POSTGRESQL_URL}" if mode == "1" else ""
        if database and not os.environ.get("IMAGE_TEST_POSTGRESQL_URL"):
            self.skipTest("requires an explicitly selected migrated PostgreSQL test database reachable by the image")
        Path("agent").mkdir()
        Path("agent/.gitignore").write_text("/build.env\n__pycache__/\n")
        if full:
            for name in ("Dockerfile", ".dockerignore", "build.env.example", "pyproject.toml", "uv.toml",
                         "uv.lock"):
                shutil.copy2(ROOT / name, "agent")
            shutil.copytree(ROOT / "app", "agent/app", ignore=shutil.ignore_patterns("__pycache__", ".env*"))
        else:
            Path("agent/Dockerfile").write_text("FROM scratch AS backend\nARG PIP_INDEX_URL\n"
                                                "LABEL test.pypi=$PIP_INDEX_URL\n"
                                                "COPY application.json /application.json\n")
            Path("agent/build.env").write_text("PIP_INDEX_URL=http://packages.lan/simple\n")
        self.application("agent", app_name, "v1.0.0")
        self.addCleanup(subprocess.run, docker("image", "rm", image), capture_output=True)
        push = "TEST_IMAGE_REGISTRY" in os.environ
        self.release("v1.0.0", registry, push)
        labels = json.loads(subprocess.check_output(docker(
            "image", "inspect", "--format", "{{json .Config.Labels}}", image)))
        self.assertEqual(labels["io.agentos.image.role"], "backend")
        self.assertEqual(labels["org.opencontainers.image.version"], "1.0.0")
        if not full:
            self.assertEqual(labels["test.pypi"], os.getenv("PIP_INDEX_URL") or "http://packages.lan/simple")
        else:
            env = json.loads(subprocess.check_output(docker("image", "inspect", "--format", "{{json .Config.Env}}", image)))
            self.assertIn("APP_ENV=production", env)

        def identity():
            return subprocess.check_output(docker("image", "inspect", "--format", "{{.Id}}", image))

        built = identity()
        self.release("v1.0.0", registry, push)
        subprocess.run(docker("image", "rm", image), check=True)
        if push:
            subprocess.run(docker("pull", image), check=True)
            self.assertEqual(identity(), built)
            if full:
                self.check_deployment(image, app_name, database)
            subprocess.run(docker("image", "rm", image), check=True)
        with (self.directory / f"{app_name}-1.0.0.tar.gz").open("rb") as archive:
            subprocess.run(docker("load"), stdin=archive, check=True)
        self.assertEqual(identity(), built)
        if full:
            self.check_deployment(image, app_name, database)

    def check_deployment(self, image, app_name, database):
        deploy = self.directory / "deploy"
        deploy.mkdir(exist_ok=True)
        shutil.copy2(ROOT / "compose.yaml", deploy)
        (deploy / ".env").write_text(f"BACKEND_IMAGE={image}\nBACKEND_PORT=0\nAPP_ENV=local\n")
        (deploy / ".env.local").write_text(
            "AGENT_AUTH_MODE=development\n"
            "AGENT_API_PREFIX=/api/agent\nOPENAI_MODEL=test\nOPENAI_API_KEY=test\n"
            "OPENAI_BASE_URL=http://127.0.0.1:18743/v1\n"
            f"POSTGRESQL_DATABASE_URL={database}\n")
        env = {k: v for k, v in os.environ.items() if not k.startswith("COMPOSE_") and k not in
               {"APP_ENV", "BACKEND_IMAGE", "BACKEND_PORT", "BIND_ADDRESS"}}
        if env.get("AGENT_DOCKER_WSL") == "1":
            env["WSLENV"] = ":".join(filter(None, (env.get("WSLENV"), "IMAGE_TEST_POSTGRESQL_URL")))
        compose = docker("compose", "-p", app_name)
        try:
            subprocess.run([*compose, "up", "--wait", "--no-build", "--pull", "never", "-d"], cwd=deploy, env=env, check=True)
            probe_host = (["wsl.exe", "--exec", "python3"] if os.environ.get("AGENT_DOCKER_WSL") == "1"
                          else [sys.executable])
            address = subprocess.check_output([*compose, "port", "app", "8000"],
                                              cwd=deploy, env=env, text=True).strip()
            subprocess.run([*probe_host, "-c", "import sys, urllib.request as u; "
                            "assert u.build_opener(u.ProxyHandler({})).open(sys.argv[1], timeout=8).status == 200",
                            f"http://{address}/api/agent/health"], check=True)
            probe = (ROOT / "scripts/tests/image_probe.py").read_bytes()
            command = [*compose, "exec", "-T", "app", ".venv/bin/python", "-"]
            ids = subprocess.check_output(command, cwd=deploy, env=env, input=probe).decode().split()
            self.assertEqual(len(ids), 2)
            subprocess.run([*compose, "restart", "app"], cwd=deploy, env=env, check=True)
            subprocess.run([*compose, "up", "--wait", "--no-build", "--pull", "never", "-d"],
                           cwd=deploy, env=env, check=True)
            subprocess.run([*command, *ids], cwd=deploy, env=env, input=probe, check=True)
        finally:
            subprocess.run([*compose, "down", "--volumes"], cwd=deploy, env=env, check=True)
