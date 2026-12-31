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

from scripts.tests.compose_env import isolated_compose_env

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from release import docker

ROOT = Path(__file__).resolve().parents[2]


def git(*args):
    return subprocess.check_output(["git", *args]).decode().strip()


def save(path, data):
    Path(path).write_text(json.dumps(data), encoding="utf-8")


STARTUP_FILES = (
    "app/startup.py", "app/migrate.py", "app/bootstrap_admin.py", "app/framework/config/paths.py",
    "app/framework/config/startup.schema.json", "app/framework/config/startup_contract.py",
    "app/framework/db/protocol_v2/project-meta.sql", "app/framework/db/protocol_v2/structure.json",
    "app/framework/db/protocol_v2/review.sql", "app/framework/db/protocol_v2/README.md",
)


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
        shutil.copytree(ROOT / "deploy/compose", self.root / "deploy/compose")
        (self.root / "deploy/source").mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / "startup.json", self.root / "startup.json")
        shutil.copyfile(ROOT / "compose.prepare.yaml", self.root / "compose.prepare.yaml")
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

    def release(self, tag, registry="local", push=True, *, export=True):
        cli = self.root / "scripts/release.py"
        argv = [str(cli), tag, "--registry", registry]
        if export:
            argv.extend(["--output", str(self.directory)])
        if push:
            argv.append("--push")
        with patch.object(sys, "argv", argv):
            runpy.run_path(str(cli), run_name="__main__")

    def source_project(self, mount=".", tag="v1.0.0"):
        root = Path(mount)
        for path in (*STARTUP_FILES, "service.sh", "scripts/linux/service.sh", "scripts/linux/project.sh",
                     "scripts/listener.py", "scripts/service_identity.py", "deploy/source/agent.service.in",
                     ".env.example", "uv.toml", ".python-version", "startup.json",
                     "pyproject.toml", "uv.lock", "app/serve.py", "app/framework/config/environment.py"):
            (root / path).parent.mkdir(parents=True, exist_ok=True)
            data = (ROOT / path).read_bytes()
            if path.endswith((".sh", ".service.in")):
                data = data.replace(b"\r\n", b"\n").replace(b"\n", b"\r\n")
            (root / path).write_bytes(data)
        for path in ("app/business/prompt.jinja", "app/migrations/01.sql", "app/business/data.csv"):
            (root / path).parent.mkdir(parents=True, exist_ok=True)
            (root / path).write_bytes(b"tagged")
        for path in ("scripts/windows/project.ps1", "service.ps1", "scripts/tests/example.py",
                     "tests/test.py", ".env.production",
                     "app/.env.test", "app/.venv/lib.py", "app/.runtime/log", "app/.agent-workspace/data",
                     "app/tests/hidden.py", "app/__pycache__/cached.pyc", "app/dist/file", "build.env"):
            (root / path).parent.mkdir(parents=True, exist_ok=True)
            if not (root / path).exists():
                (root / path).write_bytes(b"excluded")
        return self.application(mount, "equipment-agent", tag)

    def source_release(self, tag="v1.0.0"):
        return subprocess.run([sys.executable, "-B", self.root / "scripts/release.py", tag,
                               "--artifact", "source", "--output", self.directory / "out"],
                              capture_output=True, encoding="utf-8", errors="replace")

    def test_source_from_nested_tag_includes_only_runtime_and_linux_deployment(self):
        Path("test-host").mkdir()
        Path("test-host/example").write_text("excluded")
        commit = self.source_project("services/agent", "agent/v1.0.0")
        result = self.source_release("agent/v1.0.0")
        self.assertEqual(result.returncode, 0, result.stderr)
        output = self.directory / "out"
        [archive] = output.iterdir()
        self.assertEqual(archive.name, "equipment-agent-1.0.0-source.tar.gz")
        with tarfile.open(archive) as bundle:
            files = {}
            for member in bundle:
                self.assertTrue(member.isfile() and member.name.startswith("equipment-agent-1.0.0/"))
                files[member.name.split("/", 1)[1]] = bundle.extractfile(member).read()
                if member.name.endswith(".sh"):
                    self.assertTrue(member.mode & 0o111)
            bundle.extractall(output, filter="data")
        self.assertEqual(set(files), {
            *STARTUP_FILES,
            "application.json", "template.json", ".python-version", "pyproject.toml", "uv.lock",
            "startup.json", "uv.toml", ".env.example", "service.sh", "deploy/source/agent.service.in", "release.json",
            "scripts/linux/service.sh", "scripts/linux/project.sh", "scripts/listener.py",
            "scripts/service_identity.py", "app/serve.py",
            "app/framework/config/environment.py", "app/business/prompt.jinja", "app/business/data.csv",
            "app/migrations/01.sql",
        })
        for name, data in files.items():
            if name.endswith((".sh", ".service.in")):
                self.assertEqual(data, (ROOT / name).read_bytes().replace(b"\r\n", b"\n"))
        extracted = output / "equipment-agent-1.0.0"
        identity = subprocess.check_output(
            [sys.executable, "-I", "-B", extracted / "scripts/service_identity.py", "--production"],
            cwd=output, text=True)
        self.assertEqual(identity.strip(), "equipment-agent 1.0.0")
        if sys.platform == "linux":
            entry = extracted / "service.sh"
            help_text = subprocess.check_output(["bash", entry], cwd=output, text=True)
            self.assertIn("production", help_text)
            self.assertEqual(subprocess.run(["bash", entry, "status"], cwd=output).returncode, 3)
        self.assertEqual(json.loads(files["release.json"]), {
            "name": "equipment-agent", "version": "1.0.0", "commit": commit,
            "baseline": json.loads(files["application.json"])["baseline"],
        })

    def test_standalone_source_checks_offline_from_tag(self):
        paths = subprocess.check_output(["git", "ls-files", "-z", "app"], cwd=ROOT).decode().split("\0")
        for name in filter(None, paths):
            target = Path(name)
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(ROOT / name, target)
        self.source_project()
        result = self.source_release()
        self.assertEqual(result.returncode, 0, result.stderr)
        output = self.directory / "out"
        archive = output / "equipment-agent-1.0.0-source.tar.gz"
        with tarfile.open(archive) as bundle:
            bundle.extractall(output, filter="data")
        root = output / "equipment-agent-1.0.0"
        declared = json.loads((root / "startup.json").read_text("utf-8"))
        self.assertTrue(all((root / name).is_file() for name in declared["upgrade"]["light_managed"]))
        env = {k: v for k, v in os.environ.items() if k.upper() in {"PATH", "SYSTEMROOT", "TEMP", "TMP"}}
        env.update(AGENT_AUTH_MODE="development", DATABASE_TYPE="sqlite")
        check = subprocess.run([sys.executable, "-E", "-B", "-X", "utf8", "-m", "app.startup", "check",
                                "local", "--json"], env=env, cwd=root, capture_output=True, timeout=120)
        self.assertEqual(check.returncode, 0, check.stdout)
        self.assertEqual(json.loads(check.stdout)["status"], "ok")
        print("Source archive bytes", archive.stat().st_size)

    def test_source_reuses_identical_archive_and_preserves_conflicts(self):
        self.source_project()
        result = self.source_release()
        self.assertEqual(result.returncode, 0, result.stderr)
        archive = self.directory / "out/equipment-agent-1.0.0-source.tar.gz"
        self.assertEqual(self.source_release().returncode, 0)
        archive.write_bytes(b"previous release")
        conflict = self.source_release()
        self.assertNotEqual(conflict.returncode, 0)
        self.assertIn("conflicts", conflict.stderr)
        self.assertEqual(archive.read_bytes(), b"previous release")

    def test_source_rejects_stale_lock_before_publication(self):
        self.source_project()
        project = Path("pyproject.toml")
        project.write_text(project.read_text().replace('"aiohttp"', '"aiohttp==0.0.1"'))
        self.commit("stale lock")
        git("tag", "agent/v1.0.0")
        result = self.source_release("agent/v1.0.0")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("uv.lock", result.stderr)
        self.assertFalse(list((self.directory / "out").glob("*")))

    def test_source_requires_deployment_templates_even_when_git_ignores_exports(self):
        self.source_project()
        Path(".gitattributes").write_text("deploy/source/agent.service.in export-ignore\n")
        self.commit("missing deployment unit")
        git("tag", "agent/v1.0.0")
        result = self.source_release("agent/v1.0.0")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("agent.service.in", result.stderr)
        self.assertNotIn("Traceback", result.stderr)

    def test_release_identity_and_resources_come_from_tag_even_with_hidden_local_edits(self):
        self.source_project()
        git("update-index", "--assume-unchanged", "application.json", "app/business/data.csv")
        manifest = json.loads(Path("application.json").read_bytes())
        save("application.json", dict(manifest, name="wrong-agent"))
        Path("app/business/data.csv").write_bytes(b"worktree")
        result = self.source_release()
        self.assertEqual(result.returncode, 0, result.stderr)
        with tarfile.open(self.directory / "out/equipment-agent-1.0.0-source.tar.gz") as bundle:
            self.assertEqual(bundle.extractfile("equipment-agent-1.0.0/app/business/data.csv").read(), b"tagged")

    def test_release_rejects_invalid_baseline_before_packaging(self):
        self.source_project()
        manifest = json.loads(Path("application.json").read_bytes())
        manifest["baseline"]["commit"] = "unresolved"
        save("application.json", manifest)
        self.commit("invalid baseline")
        git("tag", "agent/v1.0.0")
        result = self.source_release("agent/v1.0.0")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("baseline", result.stderr)
        self.assertNotIn("Traceback", result.stderr)
        self.assertFalse((self.directory / "out").exists())

    def test_untracked_neighbor_blocks_release_even_when_status_hides_files(self):
        self.source_project("agent")
        git("config", "status.showUntrackedFiles", "no")
        Path("other-service.txt").write_text("uncommitted")
        result = self.source_release()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("clean working tree", result.stderr)

    def test_source_rejects_sensitive_example(self):
        self.source_project()
        example = Path(".env.example")
        example.write_bytes(example.read_bytes().replace(b"OPENAI_API_KEY=", b"OPENAI_API_KEY=forbidden"))
        self.commit("invalid example")
        git("tag", "agent/v1.0.0")
        result = self.source_release("agent/v1.0.0")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(".env.example", result.stderr)
        self.assertNotIn("forbidden", result.stderr)
        self.assertFalse(list((self.directory / "out").glob("*")))

    def test_release_requires_tagged_head_and_matching_mount(self):
        self.source_project("agent")
        app = Path("agent/application.json")
        save(app, dict(json.loads(app.read_bytes()), backend_dir="."))
        self.commit("wrong mount")
        git("tag", "agent/v1.0.0")
        for tag, reason in (("v1.0.0", "clean working tree"), ("agent/v1.0.0", "backend directory")):
            result = self.source_release(tag)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn(reason, result.stderr)

    def test_monorepo_exports_only_tagged_service_and_resumes_push(self):
        Path("frontend").mkdir()
        Path("frontend/other.txt").write_text("other service")
        self.check_delivery("agent", "agent/v1.0.0")

    def test_repository_tag_for_nested_service(self):
        self.check_delivery("services/agent", "v1.0.0")

    def test_standalone_service(self):
        self.check_delivery(".", "v1.0.0", with_source=True)

    def test_wrong_local_image_does_not_publish_deployment_files(self):
        self.application(".", "equipment-agent", "v1.0.0")
        popen = subprocess.Popen

        def wrong_image(command, *args, **kwargs):
            if command[0] != "docker":
                return popen(command, *args, **kwargs)
            self.assertEqual(command[1], "image")
            output = "built" if command[2] == "ls" else '[{"Config":{"Labels":{}}}]'
            return popen([sys.executable, "-c", f"print({output!r})"], **kwargs)

        with patch("subprocess.Popen", side_effect=wrong_image), patch.dict(os.environ, {"AGENT_DOCKER_WSL": ""}):
            with self.assertRaisesRegex(SystemExit, "conflicts"):
                self.release("v1.0.0", push=False)
        self.assertFalse((self.directory / "equipment-agent-1.0.0-compose").exists())

    def test_tracked_runtime_files_never_enter_build_context(self):
        Path("agent/app").mkdir(parents=True)
        for name in (".env", ".env.example", ".env.local", ".env.test", ".env.production", "app/.env.test",
                     "app/first-admin.json", "app/test.key", "app/site.pem", "app/.startup/targets/local.json"):
            (Path("agent") / name).parent.mkdir(parents=True, exist_ok=True)
            (Path("agent") / name).write_text("SYNTHETIC=value\n")
        self.check_delivery("agent", "v1.0.0")

    def test_release_includes_framework_integrations_and_excludes_equipment_example(self):
        integrations_dir = ROOT / "app/framework/integrations"
        integration_files = sorted(path.name for path in integrations_dir.glob("*.py"))
        self.assertTrue(integration_files)

        example_root = Path("examples/equipment-integration")
        example_root.mkdir(parents=True)
        (example_root / "application.py").write_text("# example only\n", encoding="utf-8")
        (example_root / "verify.py").write_text("# example only\n", encoding="utf-8")

        mount = Path("agent")
        for path in ("Dockerfile", ".dockerignore", "build.env.example"):
            (mount / path).parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(ROOT / path, mount / path)
        (mount / ".gitignore").write_text("/build.env\n/dist/\n", encoding="utf-8")
        (mount / "build.env").write_text("PIP_INDEX_URL=https://mirror.lan/simple\n", encoding="utf-8")
        for name in integration_files:
            target = mount / "app/framework/integrations" / name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(integrations_dir / name, target)

        self.source_project("agent", "agent/v1.0.0")
        result = self.source_release("agent/v1.0.0")
        self.assertEqual(result.returncode, 0, result.stderr)

        archive = self.directory / "out/equipment-agent-1.0.0-source.tar.gz"
        with tarfile.open(archive) as bundle:
            source_members = {member.name.split("/", 1)[1] for member in bundle if member.isfile()}
        for name in integration_files:
            self.assertIn(f"app/framework/integrations/{name}", source_members)
        self.assertFalse(any("examples" in member or "equipment-integration" in member for member in source_members))

        context_members: set[str] = set()
        labels_captured: dict[str, str] = {}
        popen = subprocess.Popen

        def docker_mock(command, *args, **kwargs):
            if command[0] != "docker":
                return popen(command, *args, **kwargs)
            op = command[1]
            if op == "build":
                with tarfile.open(fileobj=kwargs["stdin"], mode="r|") as tar:
                    context_members.update(member.name for member in tar if member.isfile())
                labels_captured.update(
                    command[i + 1].split("=", 1) for i, arg in enumerate(command) if arg == "--label"
                )
                output = ""
            elif op == "image" and command[2] == "ls":
                output = "built" if labels_captured else ""
            elif op == "image" and command[2] == "inspect":
                output = json.dumps([{"Config": {"Labels": labels_captured}, "Id": "built"}])
            elif op == "save":
                output = "local/equipment-agent:1.0.0"
            else:
                output = ""
            return popen([sys.executable, "-c", f"print({output!r})"], **kwargs)

        with patch("subprocess.Popen", side_effect=docker_mock), patch.dict(
            os.environ, {"PIP_INDEX_URL": "", "AGENT_DOCKER_WSL": ""}
        ):
            self.release("agent/v1.0.0", push=False)

        for name in integration_files:
            self.assertIn(f"app/framework/integrations/{name}", context_members)
        self.assertFalse(any("examples" in member or "equipment-integration" in member for member in context_members))

    def test_release_includes_mcp_service_and_migration_and_excludes_snapshot_and_example(self):
        mcp_service_dir = ROOT / "app/framework/mcp_service"
        mcp_service_files = sorted(path.name for path in mcp_service_dir.glob("*.py"))
        self.assertTrue(mcp_service_files)
        migration_rel = "app/framework/db/alembic/versions/0010_embedded_mcp_service.py"
        snapshot_rel = "scripts/mcp_contract_snapshot.py"
        self.assertTrue((ROOT / migration_rel).is_file())
        self.assertTrue((ROOT / snapshot_rel).is_file())

        example_root = Path("examples/equipment-integration")
        example_root.mkdir(parents=True)
        (example_root / "application.py").write_text("# example only\n", encoding="utf-8")
        (example_root / "verify.py").write_text("# example only\n", encoding="utf-8")

        mount = Path("agent")
        for path in ("Dockerfile", ".dockerignore", "build.env.example", migration_rel, snapshot_rel):
            (mount / path).parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(ROOT / path, mount / path)
        (mount / ".gitignore").write_text("/build.env\n/dist/\n", encoding="utf-8")
        (mount / "build.env").write_text("PIP_INDEX_URL=https://mirror.lan/simple\n", encoding="utf-8")
        for name in mcp_service_files:
            target = mount / "app/framework/mcp_service" / name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(mcp_service_dir / name, target)

        self.source_project("agent", "agent/v1.0.0")
        result = self.source_release("agent/v1.0.0")
        self.assertEqual(result.returncode, 0, result.stderr)

        archive = self.directory / "out/equipment-agent-1.0.0-source.tar.gz"
        with tarfile.open(archive) as bundle:
            source_members = {member.name.split("/", 1)[1] for member in bundle if member.isfile()}
        for name in mcp_service_files:
            self.assertIn(f"app/framework/mcp_service/{name}", source_members)
        self.assertIn(migration_rel, source_members)
        self.assertNotIn(snapshot_rel, source_members)
        self.assertFalse(any("mcp_contract_snapshot" in member for member in source_members))
        self.assertFalse(any("examples" in member or "equipment-integration" in member for member in source_members))

        context_members: set[str] = set()
        labels_captured: dict[str, str] = {}
        popen = subprocess.Popen

        def docker_mock(command, *args, **kwargs):
            if command[0] != "docker":
                return popen(command, *args, **kwargs)
            op = command[1]
            if op == "build":
                with tarfile.open(fileobj=kwargs["stdin"], mode="r|") as tar:
                    context_members.update(member.name for member in tar if member.isfile())
                labels_captured.update(
                    command[i + 1].split("=", 1) for i, arg in enumerate(command) if arg == "--label"
                )
                output = ""
            elif op == "image" and command[2] == "ls":
                output = "built" if labels_captured else ""
            elif op == "image" and command[2] == "inspect":
                output = json.dumps([{"Config": {"Labels": labels_captured}, "Id": "built"}])
            elif op == "save":
                output = "local/equipment-agent:1.0.0"
            else:
                output = ""
            return popen([sys.executable, "-c", f"print({output!r})"], **kwargs)

        with patch("subprocess.Popen", side_effect=docker_mock), patch.dict(
            os.environ, {"PIP_INDEX_URL": "", "AGENT_DOCKER_WSL": ""}
        ):
            self.release("agent/v1.0.0", push=False)

        for name in mcp_service_files:
            self.assertIn(f"app/framework/mcp_service/{name}", context_members)
        self.assertIn(migration_rel, context_members)
        self.assertNotIn(snapshot_rel, context_members)
        self.assertFalse(any("mcp_contract_snapshot" in member for member in context_members))
        self.assertFalse(any("examples" in member or "equipment-integration" in member for member in context_members))

    def check_delivery(self, mount, tag, *, with_source=False):
        root = Path(mount)
        root.mkdir(parents=True, exist_ok=True)
        for path in ("Dockerfile", ".dockerignore", "build.env.example", "pyproject.toml",
                     "uv.toml", "uv.lock", "app/serve.py"):
            (root / path).parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(ROOT / path, root / path)
        (root / ".gitignore").write_text("/build.env\n/dist/\n")
        (root / "build.env").write_text("PIP_INDEX_URL=https://mirror.lan/simple")
        if with_source:
            commit = self.source_project(mount, tag)
            result = self.source_release(tag)
            self.assertEqual(result.returncode, 0, result.stderr)
            with tarfile.open(self.directory / "out/equipment-agent-1.0.0-source.tar.gz") as bundle:
                release = json.load(bundle.extractfile("equipment-agent-1.0.0/release.json"))
        else:
            commit = self.application(mount, "equipment-agent", tag)
        image = "local/equipment-agent:1.0.0"
        script = root / "deploy/compose/deploy.sh"
        git("update-index", "--assume-unchanged", script.as_posix())
        script.write_bytes(b"local edit")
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
                    members = {m.name for m in archive if m.isfile()}
                    expected = {"Dockerfile", ".dockerignore", "scripts/package_sources.py",
                                "build.env.example", "pyproject.toml", "uv.toml", "uv.lock",
                                "application.json", "template.json", "startup.json", "app/serve.py"}
                    if with_source:
                        expected.update(STARTUP_FILES)
                        expected.update({"app/business/prompt.jinja", "app/migrations/01.sql",
                                         "app/business/data.csv", "app/framework/config/environment.py"})
                    self.assertEqual(members, expected)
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
            if with_source:
                self.release(tag, push=False)
                self.assertEqual(pushed, [])
                self.assertEqual(labels["org.opencontainers.image.title"], release["name"])
                self.assertEqual(labels["org.opencontainers.image.version"], release["version"])
                self.assertEqual(labels["org.opencontainers.image.revision"], release["commit"])
                self.assertEqual(labels["io.agentos.template.revision"], release["baseline"]["commit"])
                self.assertEqual(labels["io.agentos.template.version"], release["baseline"]["version"])
            self.release(tag)
            self.release(tag)
            if with_source:
                self.release(tag, export=False)
                self.release(tag, export=False)
                self.assertEqual(list((root / "dist").glob("*.tar.gz")), [])
                with self.assertRaisesRegex(SystemExit, "conflicts"):
                    self.release(tag, registry="elsewhere", export=False)
                archive = self.directory / "equipment-agent-1.0.0.tar.gz"
                original = archive.read_bytes()
                archive.write_bytes(b"another release")
                with self.assertRaisesRegex(SystemExit, "conflicts"):
                    self.release(tag, push=False)
                self.assertEqual(archive.read_bytes(), b"another release")
                archive.write_bytes(original)
            self.assertEqual(labels["io.agentos.image.role"], "backend")
            labels["io.agentos.image.role"] = "other"
            with self.assertRaisesRegex(SystemExit, "conflicts"):
                self.release(tag)
        self.assertEqual(pushed, [image])
        self.assertEqual(labels["org.opencontainers.image.revision"], commit)
        self.assertEqual(labels["org.opencontainers.image.version"], "1.0.0")
        for output in ([self.directory, root / "dist"] if with_source else [self.directory]):
            deploy = output / "equipment-agent-1.0.0-compose"
            self.assertEqual({p.name for p in deploy.iterdir()}, {"deploy.sh", "compose.yaml", "release.env", "compose.file.yaml", "compose.certificates.yaml", "compose.admin.yaml", "compose.prepare.yaml"})
            for resource in ("deploy.sh", "compose.yaml"):
                tagged = (ROOT / "deploy/compose" / resource).read_bytes().replace(b"\r\n", b"\n")
                self.assertEqual((deploy / resource).read_bytes(), tagged)
            self.assertEqual(dict(line.split("=", 1) for line in (deploy / "release.env").read_text().splitlines()),
                             {"RELEASE_IMAGE": image, "RELEASE_NAME": "equipment-agent", "RELEASE_VERSION": "1.0.0",
                              "RELEASE_COMMIT": commit, "BASELINE_VERSION": "0.1.0",
                              "BASELINE_COMMIT": labels["io.agentos.template.revision"]})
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
        database = mode == "1"
        if database and not all(os.environ.get(k) for k in ("IMAGE_TEST_DATABASE_ENV_FILE", "IMAGE_TEST_DATABASE_TARGET_FILE")):
            self.skipTest("requires a migrated disposable PostgreSQL test database and approved target binding")
        Path("agent").mkdir()
        Path("agent/.gitignore").write_text("/build.env\n__pycache__/\n")
        if full:
            shutil.copytree(ROOT / "app", "agent/app", ignore=shutil.ignore_patterns("__pycache__", ".env*"))
        else:
            Path("agent/Dockerfile").write_text("FROM scratch AS backend\nARG PIP_INDEX_URL\n"
                                                "LABEL test.pypi=$PIP_INDEX_URL\n"
                                                "COPY application.json /application.json\n")
            Path("agent/build.env").write_text("PIP_INDEX_URL=http://packages.lan/simple\n")
            Path("agent/app").mkdir()
            shutil.copyfile(ROOT / "app/serve.py", "agent/app/serve.py")
        for name in (".dockerignore", "build.env.example", "pyproject.toml", "uv.toml", "uv.lock"):
            shutil.copy2(ROOT / name, "agent")
        if full:
            shutil.copy2(ROOT / "Dockerfile", "agent")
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
        (deploy / ".startup/targets").mkdir(parents=True, exist_ok=True)
        inputs = "DATABASE_TYPE=sqlite\n"
        if database:
            target = deploy / ".startup/targets/local.json"
            shutil.copyfile(os.environ["IMAGE_TEST_DATABASE_TARGET_FILE"], target)
            values = json.loads(target.read_text("utf-8"))
            assert values["database_id"] and values["environment"] == "local"
            from app.framework.config.startup_contract import parse_env

            fields = Path(os.environ["IMAGE_TEST_DATABASE_ENV_FILE"]).read_text("utf-8")
            expected = {"DATABASE_HOST", "DATABASE_PORT", "DATABASE_NAME", "DATABASE_USERNAME",
                        "DATABASE_PASSWORD", "DATABASE_SSL_MODE"}
            assert set(parse_env(fields)) == expected
            inputs = (fields + "\nDATABASE_TYPE=postgresql\nDATABASE_MIGRATION_MODE=validate\n"
                      + "PROJECT_ID=" + values["project_id"] + "\n")
        (deploy / ".env.local").write_text(
            inputs + "AGENT_AUTH_MODE=development\n"
            "AGENT_API_PREFIX=/api/agent\nOPENAI_MODEL=test\nOPENAI_API_KEY=test\n"
            "OPENAI_BASE_URL=http://127.0.0.1:18743/v1\n", "utf-8")
        env = isolated_compose_env()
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
