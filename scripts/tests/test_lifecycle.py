import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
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
