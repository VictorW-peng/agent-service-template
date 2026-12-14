import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from argparse import Namespace
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import release
from template import finish, git, initialize, read, save, upgrade


class Lifecycle(unittest.TestCase):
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

    def declaration(self, version):
        save("template.json", {"repository": self.source, "version": version})

    def test_independent_upgrade(self):
        self.declaration("0.1.0")
        for name in ("custom.txt", "conflict.txt", "obsolete.txt"):
            Path(name).write_text("original\n")
        Path("binary.dat").write_bytes(b"\0old")
        self.commit("template")
        git("tag", "v0.1.0")
        business = self.directory / "business"
        self.new_repo(business)
        for p in self.template.iterdir():
            if p.is_file():
                Path(p.name).write_bytes(p.read_bytes())
        self.commit("generated")
        initialize("quality-agent", "1.0.0")
        before = read("application.json")
        with self.assertRaises(ValueError):
            initialize("other", "1.0.0")
        Path("custom.txt").write_text("business only\n")
        Path("conflict.txt").write_text("business choice\n")
        self.commit("customize")
        git("switch", "-c", "adopt")
        os.chdir(self.template)
        self.declaration("0.2.0")
        Path("conflict.txt").write_text("new upstream choice\n")
        Path("obsolete.txt").unlink()
        Path("new.txt").write_text("added")
        Path("binary.dat").write_bytes(b"\0new")
        target = self.commit("upgrade")
        git("tag", "v0.2.0")
        os.chdir(business)
        pending = Path(".git/template-upgrade.json")
        with self.assertRaisesRegex(ValueError, "conflicts"):
            upgrade("v0.2.0", pending)
        with self.assertRaises(ValueError):
            finish(pending)
        self.assertEqual(read("application.json"), before)
        Path("conflict.txt").write_text("reviewed")
        git("add", "conflict.txt")
        finish(pending)
        app = read("application.json")
        self.assertEqual(app["created_from"], before["created_from"])
        self.assertEqual(app["baseline"], {"version": "0.2.0", "commit": target})
        self.assertEqual(Path("custom.txt").read_text(), "business only\n")
        self.assertFalse(Path("obsolete.txt").exists())
        self.assertTrue(Path("new.txt").exists())
        self.assertEqual(Path("binary.dat").read_bytes(), b"\0new")

    def test_release_resumes_after_tag_and_preserves_stable(self):
        remote = self.directory / "origin.git"
        git("init", "--bare", str(remote))
        self.source = "https://github.com/example/template"
        git("config", f"url.{remote.as_posix()}.insteadOf", self.source)
        git("remote", "add", "origin", self.source)
        self.declaration("0.1.0")
        Path("docs/releases/notes").mkdir(parents=True)
        Path("docs/feature-catalog.md").write_text("catalog")
        Path("docs/releases/notes/v0.1.0.md").write_text("features")
        selected = self.commit("first release")
        self.declaration("0.2.0")
        Path("docs/releases/notes/v0.1.0.md").write_text("later edit")
        self.commit("development")
        git("push", "origin", "main")
        real_run = subprocess.run
        notes = {}
        def fake_gh(args, **kwargs):
            if args[0] != "gh":
                return real_run(args, **kwargs)
            command = tuple(args[1:3])
            if command == ("release", "view"):
                return subprocess.CompletedProcess(args, 0 if notes else 1, json.dumps(notes), "release not found")
            if command == ("release", "create"):
                notes.update(body=kwargs["input"].decode(), isDraft=False, isPrerelease=False)
                raise subprocess.CalledProcessError(1, args)
            return subprocess.CompletedProcess(args, 0, "main\n", "")
        with patch("subprocess.run", side_effect=fake_gh):
            with self.assertRaises(subprocess.CalledProcessError):
                release.template_release("v0.1.0", selected)
            self.assertFalse(git("ls-remote", "--heads", "origin", "stable"))
            release.template_release("v0.1.0", selected)
            release.template_release("v0.1.0", selected)
            self.assertTrue(git("ls-remote", "origin", "stable").startswith(selected))
            self.assertTrue(git("ls-remote", "origin", "v0.1.0").startswith(selected))
            self.assertEqual(notes["body"].splitlines()[0], "features")
            self.assertIn("blob/v0.1.0/docs/feature-catalog.md", notes["body"])
            Path("docs/releases/notes/v0.2.0.md").write_text("update")
            second = self.commit("prepare second release")
            git("push", "origin", "main", f"{selected}:refs/tags/v0.2.0")
            with self.assertRaisesRegex(ValueError, "another commit"):
                release.template_release("v0.2.0", second)
            self.assertTrue(git("ls-remote", "origin", "stable").startswith(selected))

    @unittest.skipUnless(os.getenv("RUN_IMAGE_RELEASE_TEST"), "requires Docker")
    def test_real_image_delivery(self):
        # Use the production build for deployment acceptance or a tiny fixture for fast delivery checks.
        from uuid import uuid4
        app_name = "delivery-test-" + uuid4().hex[:12]
        registry = os.environ.get("TEST_IMAGE_REGISTRY", "localhost")
        image = f"{registry}/{app_name}:1.0.0"
        full = os.environ.get("RUN_FULL_IMAGE_RELEASE_TEST") == "1"
        if full and not os.environ.get("IMAGE_TEST_POSTGRESQL_URL"):
            self.skipTest("requires an explicitly selected migrated PostgreSQL test database reachable by the image")
        project = Path(__file__).resolve().parents[2]
        shutil.copy2(project / "build.env.example", ".")
        if full:
            shutil.copy2(project / "Dockerfile", ".")
            shutil.copy2(project / ".dockerignore", ".")
            Path("scripts").mkdir()
            shutil.copy2(project / "scripts/package_sources.py", "scripts")
            for folder in ("frontend", "backend"):
                shutil.copytree(project / folder, folder, ignore=shutil.ignore_patterns(
                    ".venv", "node_modules", "__pycache__", "dist", "test-results", "*.tsbuildinfo", ".env*"))
        else:
            Path("Dockerfile").write_text("FROM scratch\nARG PIP_INDEX_URL\nARG NPM_CONFIG_REGISTRY\n"
                                          "LABEL test.pypi=$PIP_INDEX_URL test.npm=$NPM_CONFIG_REGISTRY\n"
                                          "COPY application.json /application.json\n")
            Path(".gitignore").write_text("/build.env\n")
            Path("build.env").write_text("PIP_INDEX_URL=http://packages.lan/simple\n"
                                         "NPM_CONFIG_REGISTRY=http://packages.lan/npm/\n")
        self.declaration("0.1.0")
        base = self.commit("template")
        baseline = {"version": "0.1.0", "commit": base}
        save("application.json", {"name": app_name, "version": "1.0.0", "template": self.source,
                                  "created_from": baseline, "baseline": baseline})
        self.commit("application")
        git("tag", "v1.0.0")
        self.addCleanup(subprocess.run, release.docker("image", "rm", image), capture_output=True)
        args = Namespace(tag="v1.0.0", registry=registry, push="TEST_IMAGE_REGISTRY" in os.environ,
                         output=str(self.directory))
        release.application_release(args)
        if not full:
            labels = json.loads(subprocess.check_output(release.docker(
                "image", "inspect", "--format", "{{json .Config.Labels}}", image)))
            self.assertEqual(labels["test.pypi"], os.getenv("PIP_INDEX_URL") or "http://packages.lan/simple")
            self.assertEqual(labels["test.npm"], os.getenv("NPM_CONFIG_REGISTRY") or "http://packages.lan/npm/")
        def identity():
            return subprocess.check_output(release.docker("image", "inspect", "--format", "{{.Id}}", image))
        built = identity()
        release.application_release(args)
        subprocess.run(release.docker("image", "rm", image), check=True)
        if args.push:
            subprocess.run(release.docker("pull", image), check=True)
            self.assertEqual(identity(), built)
            if full:
                self.check_deployment(project, image, app_name)
            subprocess.run(release.docker("image", "rm", image), check=True)
        with (self.directory / f"{app_name}-1.0.0.tar.gz").open("rb") as archive:
            subprocess.run(release.docker("load"), stdin=archive, check=True)
        self.assertEqual(identity(), built)
        if full:
            self.check_deployment(project, image, app_name)

    def check_deployment(self, project, image, app_name):
        deploy = self.directory / "deploy"
        deploy.mkdir(exist_ok=True)
        shutil.copy2(project / "compose.yaml", deploy)
        (deploy / ".env").write_text(f"AGENT_IMAGE={image}\nPORT=0\nOPENAI_MODEL=test\nOPENAI_API_KEY=test\n"
                                     "OPENAI_BASE_URL=http://127.0.0.1:18743/v1\n"
                                     "POSTGRESQL_DATABASE_URL=${IMAGE_TEST_POSTGRESQL_URL}\n")
        env = os.environ.copy()
        if env.get("AGENT_DOCKER_WSL") == "1":
            env["WSLENV"] = ":".join(filter(None, (env.get("WSLENV"), "IMAGE_TEST_POSTGRESQL_URL")))
        compose = release.docker("compose", "-p", app_name)
        try:
            subprocess.run([*compose, "up", "--wait", "--no-build", "--pull", "never", "-d"], cwd=deploy, env=env, check=True)
            address = subprocess.check_output([*compose, "port", "app", "8000"], cwd=deploy, env=env, text=True).strip()
            probe_host = (["wsl.exe", "--exec", "python3"] if os.environ.get("AGENT_DOCKER_WSL") == "1"
                          else [sys.executable])
            subprocess.run([*probe_host, "-c", "import sys, urllib.request as u; "
                            "assert u.build_opener(u.ProxyHandler({})).open(sys.argv[1], timeout=8).status == 200",
                            f"http://{address}/api/health"], check=True)
            probe = (project / "scripts/tests/image_probe.py").read_bytes()
            command = [*compose, "exec", "-T", "app", ".venv/bin/python", "-"]
            ids = subprocess.check_output(command, cwd=deploy, env=env, input=probe).decode().split()
            self.assertEqual(len(ids), 2)
            subprocess.run([*compose, "restart", "app"], cwd=deploy, env=env, check=True)
            subprocess.run([*compose, "up", "--wait", "--no-build", "--pull", "never", "-d"],
                           cwd=deploy, env=env, check=True)
            subprocess.run([*command, *ids], cwd=deploy, env=env, input=probe, check=True)
        finally:
            subprocess.run([*compose, "down", "--volumes"], cwd=deploy, env=env, check=True)
