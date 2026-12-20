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

    def template_command(self, *args):
        subprocess.run([sys.executable, "-B", "scripts/template.py", *args], check=True)

    def create_application(self, *, cli=False):
        self.declaration("0.1.0")
        self.commit("template")
        git("tag", "v0.1.0")
        self.business = self.directory / "business"
        self.new_repo(self.business)
        shutil.copytree(self.template, self.business, dirs_exist_ok=True,
                        ignore=shutil.ignore_patterns(".git"))
        self.commit("generated")
        if cli:
            self.template_command("init", "chat-assistant", "0.1.0")
        else:
            initialize("equipment-agent", "0.1.0")
        self.pending = Path(".git/template-upgrade.json")
        git("switch", "-c", "adopt")

    def test_generated_application_includes_skill_packaging(self):
        project = Path(__file__).resolve().parents[2]
        for path in ("scripts/template.py", "scripts/package_skill.py", "scripts/package_sources.py",
                     "backend/uv.toml", "backend/app/framework/agentscope/skills/package.py",
                     "backend/app/framework/tools/schema.py", "docs/package-skill.md", ".gitignore"):
            Path(path).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(project / path, path)
        self.create_application(cli=True)
        help_text = subprocess.check_output([sys.executable, "-B", "scripts/package_skill.py", "--help"], text=True)
        self.assertIn("--wheelhouse", help_text)
        guide = Path("docs/package-skill.md").read_text(encoding="utf-8")
        self.assertIn("python scripts/package_skill.py", guide)
        self.assertIn("AGENT_SKILLS_DIR", guide)
        self.assertIn("docker compose -f docker-compose.yaml config --quiet", guide)
        for path in ("skills/enabled.json", "skills/metrology/r1/vendor/meter.py"):
            self.assertEqual(git("check-ignore", path), path)

    def test_upgrade_keeps_business_trees_across_releases(self):
        roots = ("backend/app/business", "frontend/src/business", "frontend/public/business",
                 "backend/tests/business", "frontend/tests/business")
        for root in roots:
            Path(root).mkdir(parents=True)
            Path(root, "old").write_bytes(b"original")
        Path("move-in").write_text("shared")
        Path(".gitignore").write_text("ignored\n")
        Path("scripts").mkdir()
        shutil.copy2(Path(__file__).resolve().parents[1] / "template.py", "scripts")
        self.create_application(cli=True)
        for folder in (".", "backend", "frontend"):
            self.assertFalse(Path(folder, "examples").exists())
        Path(roots[3], "test_custom.py").write_text("from app.extensions import Run\n")
        Path(roots[4], "custom.spec.ts").write_text('import "../../src/chat";\n')
        Path(roots[1], "old").unlink()
        Path(roots[2], "ignored").write_bytes(b"private")
        migration = Path(roots[0], "db/versions/local.py")
        migration.parent.mkdir(parents=True)
        migration.write_text("local")
        self.commit("customize")
        migration.chmod(0o755)
        git("update-index", "--chmod=+x", migration.as_posix())
        git("commit", "-m", "mode")
        expected = git("ls-files", "-s", "--", *roots)
        for number in ("0.2.0", "0.3.0"):
            os.chdir(self.template)
            self.declaration(number)
            if number == "0.2.0":
                Path(roots[0], "old").rename("move-out")
                Path("move-in").rename(Path(roots[1], "new"))
                Path(roots[2], "old").rename(Path(roots[2], "renamed"))
                Path(roots[2], "ignored").write_text("sample")
                git("add", "-f", roots[2] + "/ignored")
                migration.parent.mkdir(parents=True)
            migration.write_text(number)
            for root in roots[1:]:
                Path(root, "old").write_text(number)
            Path("backend/app/business_extra").write_text(number)
            target = self.commit(number)
            git("tag", "v" + number)
            os.chdir(self.business)
            before = read("application.json")
            self.template_command("upgrade", "v" + number)
            self.assertEqual(git("ls-files", "-s", "--", *roots), expected)
            self.assertEqual(git("diff", "HEAD", "--", *roots), "")
            self.assertEqual(Path(roots[2], "ignored").read_bytes(), b"private")
            self.assertTrue(Path("move-out").exists())
            self.assertFalse(Path("move-in").exists())
            self.assertEqual(Path("backend/app/business_extra").read_text(), number)
            self.assertEqual(read("application.json"), before)
            self.template_command("finish")
            self.assertEqual(read("application.json"), dict(before, baseline={"version": number, "commit": target}))
            self.commit("adopt " + number)

    def test_upgrade_rejects_unsafe_paths_before_merge(self):
        Path(".gitignore").write_text("cache\n")
        self.create_application()
        self.commit("init")
        Path("cache").write_text("private")
        for i, path in enumerate(("backend/app/Business/file", "frontend/src", "cache/file",
                                  "backend/tests/business"), 2):
            with self.subTest(path=path):
                os.chdir(self.template)
                number = f"0.{i}.0"
                self.declaration(number)
                Path("shared").write_text(number)
                Path(path).parent.mkdir(parents=True, exist_ok=True)
                Path(path).write_text("upstream")
                git("add", "-f", path)
                self.commit(number)
                git("tag", "v" + number)
                Path(path).unlink()
                os.chdir(self.business)
                with self.assertRaisesRegex(ValueError, "path"):
                    upgrade("v" + number, self.pending)
                self.assertFalse(self.pending.exists())
                self.assertFalse(Path("shared").exists())
                self.assertEqual(Path("cache").read_text(), "private")
                self.assertEqual(git("status", "--porcelain"), "")

    def test_upgrade_from_legacy_template_reports_missing_entry(self):
        self.create_application()
        before = read("application.json")
        os.chdir(self.template)
        script = Path("scripts/template.py")
        script.parent.mkdir()
        shutil.copyfile(Path(__file__).resolve().parents[1] / "template.py", script)
        self.declaration("0.2.0")
        entry = Path("backend/app/business/__init__.py")
        entry.parent.mkdir(parents=True)
        entry.write_text("example")
        self.commit("new extension")
        git("tag", "v0.2.0")
        os.chdir(self.business)
        git("fetch", "--no-tags", self.source, "refs/tags/v0.2.0")
        git("restore", "--source=FETCH_HEAD", "--", script.as_posix())
        self.commit("adopt script only")
        self.assertEqual(read("application.json"), before)
        report = subprocess.check_output([sys.executable, script, "upgrade", "v0.2.0"], text=True)
        self.assertIn(entry.as_posix(), report)
        self.assertIn("docs/releases/notes/v0.2.0.md", report)
        self.assertFalse(entry.exists())
        entry.parent.mkdir(parents=True)
        entry.write_text("customized")
        git("add", entry.as_posix())
        save("application.json", dict(before, baseline=dict(before["baseline"], version="0.0.0")))
        with self.assertRaises(ValueError):
            finish(self.pending)
        save("application.json", before)
        subprocess.run([sys.executable, script, "finish"], check=True)
        self.assertEqual(entry.read_text(), "customized")

    def test_upgrade_rejects_ignored_business_alias(self):
        Path(".gitignore").write_text("backend/\n")
        self.create_application()
        self.commit("init")
        alias = Path("backend/app/Business")
        alias.mkdir(parents=True)
        os.chdir(self.template)
        self.declaration("0.2.0")
        self.commit("upgrade")
        git("tag", "v0.2.0")
        os.chdir(self.business)
        with self.assertRaisesRegex(ValueError, "path"):
            upgrade("v0.2.0", self.pending)
        self.assertFalse(self.pending.exists())
        self.assertEqual(read("template.json")["version"], "0.1.0")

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

    def test_release_validates_both_images_and_resumes_partial_push(self):
        self.create_application()
        self.commit("application")
        git("tag", "v0.1.0")
        args = Namespace(tag="v0.1.0", registry="local", push=True, output="delivery")
        web = "local/equipment-agent-frontend:0.1.0"
        api = "local/equipment-agent-backend:0.1.0"
        published = {}

        def push(*command):
            image = command[-1]
            if image == api and push_mock.call_count == 2:
                raise OSError("interrupted")
            published[image] = {"config": image}

        with patch.object(release, "inspect_remote", side_effect=published.get), \
                patch.object(release, "prepare_image") as prepare, \
                patch.object(release, "run", side_effect=push) as push_mock, \
                patch.object(release, "export_images") as export:
            prepare.side_effect = [{"Id": web}, ValueError("conflict")]
            with self.assertRaisesRegex(ValueError, "conflict"):
                release.application_release(args)
            push_mock.assert_not_called()
            prepare.side_effect = lambda image, *rest: {"Id": image}
            with self.assertRaisesRegex(OSError, "interrupted"):
                release.application_release(args)
            export.assert_not_called()
            release.application_release(args)
            self.assertEqual([call.args[-1] for call in push_mock.call_args_list], [web, api, api])
            self.assertEqual(list(export.call_args.args[0]), [web, api])

    @unittest.skipUnless(os.getenv("RUN_IMAGE_RELEASE_TEST"), "requires Docker")
    def test_real_image_delivery(self):
        # Use the production build for deployment acceptance or a tiny fixture for fast delivery checks.
        from uuid import uuid4
        app_name = "delivery-test-" + uuid4().hex[:12]
        registry = os.environ.get("TEST_IMAGE_REGISTRY", "localhost")
        images = [f"{registry}/{app_name}-{role}:1.0.0" for role in ("frontend", "backend")]
        mode = os.environ.get("RUN_FULL_IMAGE_RELEASE_TEST")
        full = mode in ("1", "sqlite")
        database = "${IMAGE_TEST_POSTGRESQL_URL}" if mode == "1" else ""
        if database and not os.environ.get("IMAGE_TEST_POSTGRESQL_URL"):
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
                    ".venv", ".agent-workspace", "node_modules", "__pycache__", "dist", "test-results",
                    "*.tsbuildinfo", ".env*"))
        else:
            Path("Dockerfile").write_text("FROM scratch AS common\nARG PIP_INDEX_URL\nARG NPM_CONFIG_REGISTRY\n"
                                          "LABEL test.pypi=$PIP_INDEX_URL test.npm=$NPM_CONFIG_REGISTRY\n"
                                          "COPY application.json /application.json\n"
                                          "FROM common AS frontend\nFROM common AS backend\n")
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
        self.addCleanup(subprocess.run, release.docker("image", "rm", *images), capture_output=True)
        args = Namespace(tag="v1.0.0", registry=registry, push="TEST_IMAGE_REGISTRY" in os.environ,
                         output=str(self.directory))
        release.application_release(args)
        for role, image in zip(("frontend", "backend"), images):
            labels = json.loads(subprocess.check_output(release.docker(
                "image", "inspect", "--format", "{{json .Config.Labels}}", image)))
            self.assertEqual(labels["io.agentos.image.role"], role)
            self.assertEqual(labels["org.opencontainers.image.version"], "1.0.0")
            if not full:
                self.assertEqual(labels["test.pypi"], os.getenv("PIP_INDEX_URL") or "http://packages.lan/simple")
                self.assertEqual(labels["test.npm"], os.getenv("NPM_CONFIG_REGISTRY") or "http://packages.lan/npm/")

        def identity():
            return subprocess.check_output(release.docker("image", "inspect", "--format", "{{.Id}}", *images))

        built = identity()
        release.application_release(args)
        subprocess.run(release.docker("image", "rm", *images), check=True)
        if args.push:
            for image in images:
                subprocess.run(release.docker("pull", image), check=True)
            self.assertEqual(identity(), built)
            if full:
                self.check_deployment(project, images, app_name, database)
            subprocess.run(release.docker("image", "rm", *images), check=True)
        with (self.directory / f"{app_name}-1.0.0.tar.gz").open("rb") as archive:
            subprocess.run(release.docker("load"), stdin=archive, check=True)
        self.assertEqual(identity(), built)
        if full:
            self.check_deployment(project, images, app_name, database)

    def check_deployment(self, project, images, app_name, database):
        deploy = self.directory / "deploy"
        deploy.mkdir(exist_ok=True)
        shutil.copy2(project / "compose.yaml", deploy)
        (deploy / ".env").write_text(f"FRONTEND_IMAGE={images[0]}\nBACKEND_IMAGE={images[1]}\n"
                                     "AGENT_AUTH_MODE=development\n"
                                     "FRONTEND_PORT=0\nBACKEND_PORT=0\nOPENAI_MODEL=test\nOPENAI_API_KEY=test\n"
                                     "OPENAI_BASE_URL=http://127.0.0.1:18743/v1\n"
                                     f"POSTGRESQL_DATABASE_URL={database}\n")
        env = os.environ.copy()
        for key in ("FRONTEND_IMAGE", "BACKEND_IMAGE", "FRONTEND_PORT", "BACKEND_PORT", "BIND_ADDRESS"):
            env.pop(key, None)
        if env.get("AGENT_DOCKER_WSL") == "1":
            env["WSLENV"] = ":".join(filter(None, (env.get("WSLENV"), "IMAGE_TEST_POSTGRESQL_URL")))
        compose = release.docker("compose", "-p", app_name)
        try:
            subprocess.run([*compose, "up", "--wait", "--no-build", "--pull", "never", "-d"], cwd=deploy, env=env, check=True)
            probe_host = (["wsl.exe", "--exec", "python3"] if os.environ.get("AGENT_DOCKER_WSL") == "1"
                          else [sys.executable])
            for service, port in (("app", "8000"), ("web", "80")):
                address = subprocess.check_output([*compose, "port", service, port],
                                                  cwd=deploy, env=env, text=True).strip()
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
