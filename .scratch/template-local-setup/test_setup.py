"""Use only public inputs in fresh, disposable Git repositories."""
from contextlib import redirect_stderr, redirect_stdout
from importlib.util import module_from_spec, spec_from_file_location
from io import StringIO
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
SOURCES = [ROOT / "backend"] if (ROOT / "backend").is_dir() else sorted(ROOT.glob("*-template"))


def git(directory, *args):
    return subprocess.run(["git", *args], cwd=directory, check=True, capture_output=True)


class SetupTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.env = {k: os.environ[k] for k in ("PATH", "SystemRoot", "SYSTEMROOT", "HOME", "TEMP", "TMP")
                    if k in os.environ}
        self.env.update(DATABASE_TYPE="postgresql", DATABASE_PASSWORD="private-from-process", DATABASE_USERNAME="private-user")
        guard = patch.dict(os.environ, self.env, clear=True)
        guard.start()
        self.addCleanup(guard.stop)

    def fixture(self, src):
        directory = self.root / src.name
        directory.mkdir()
        git(self.root, "init", "-q")
        for name in (".gitignore", "startup.json", ".env.example"):
            shutil.copyfile(src / name, directory / name)
        spec = spec_from_file_location("setup_local", src / "scripts/setup_local.py")
        setup = module_from_spec(spec)
        spec.loader.exec_module(setup)
        return setup, directory

    def test_independent_templates(self):
        self.assertTrue(SOURCES)
        self.assertEqual(1, len({(s / "scripts/setup_local.py").read_bytes() for s in SOURCES}))
        for src in SOURCES:
            with self.subTest(template=src.name):
                setup, root = self.fixture(src)
                with patch("sys.stdin.isatty", return_value=False):
                    setup.configure(root)
                files = [root / f".env.{name}" for name in ("local", "test", "production")]
                before = [p.read_bytes() for p in files]
                for path, data in zip(files, before):
                    git(root, "check-ignore", "-q", path.name)
                    self.assertNotIn(b"private-", data)
                    self.assertNotIn(b"\nAPP_ENV=", data)
                local = setup.parse(before[0])
                for data in before[1:]:
                    values = setup.parse(data)
                    self.assertNotIn("TOKEN_SECRET", values)
                    self.assertNotIn("DATABASE_PASSWORD", values)
                    self.assertNotIn("DATABASE_HOST", values)
                    if "DATABASE_MIGRATION_MODE" in local:
                        self.assertEqual("validate", values["DATABASE_MIGRATION_MODE"])
                if src.name == "java-backend-template":
                    self.assertGreaterEqual(len(local["TOKEN_SECRET"]), 48)
                files[0].write_bytes(before[0] + b"# hand edited\nCUSTOM_TEST=' a#b$ '\n")
                before[0] = files[0].read_bytes()
                setup.configure(root)
                self.assertEqual(before, [p.read_bytes() for p in files])

    def test_git_guard_before_first_write(self):
        setup, root = self.fixture(SOURCES[0])
        path = root / ".env.production"
        path.write_bytes(b"KEEP=yes\n")
        git(root, "add", "-f", "--", path.name)
        with self.assertRaisesRegex(ValueError, "tracked_private"):
            setup.configure(root)
        self.assertFalse((root / ".env.local").exists())
        self.assertEqual(b"KEEP=yes\n", path.read_bytes())
        git(root, "rm", "--cached", "--", path.name)
        (root / ".gitignore").write_text("!.env.production\n", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "not_ignored"):
            setup.configure(root)
        with patch.dict(os.environ, {"PATH": ""}):
            with self.assertRaisesRegex(ValueError, "git_unavailable"):
                setup.configure(root)
        self.assertFalse((root / ".env.local").exists())

    def test_missing_and_interactive_retry(self):
        setup, root = self.fixture(SOURCES[0])
        del os.environ["DATABASE_PASSWORD"]
        del os.environ["DATABASE_USERNAME"]
        out = StringIO()
        with redirect_stderr(out), redirect_stdout(out):
            with patch("sys.stdin.isatty", return_value=False):
                with self.assertRaisesRegex(ValueError, "DATABASE_PASSWORD"):
                    setup.configure(root)
            path = root / ".env.local"
            initial = setup.parse(path.read_bytes())
            def answer(prompt):
                if "DATABASE_USERNAME" in prompt:
                    return "local_user"
                return ""
            with patch("sys.stdin.isatty", return_value=True), patch("builtins.input", side_effect=answer), \
                    patch("getpass.getpass", return_value=" my $ # utf8 密码 ") as ask:
                setup.configure(root)
                setup.configure(root)
                ask.assert_called_once()
            values = setup.parse(path.read_bytes())
            self.assertEqual(" my $ # utf8 密码 ", values["DATABASE_PASSWORD"])
            self.assertEqual(initial.get("TOKEN_SECRET"), values.get("TOKEN_SECRET"))
            self.assertNotIn("密码 ".encode(), (root / ".env.test").read_bytes())
        self.assertNotIn("my $", out.getvalue())

    def test_blank_duplicate_and_link(self):
        setup, root = self.fixture(SOURCES[0])
        local = root / ".env.local"
        del os.environ["DATABASE_PASSWORD"]
        for content in (b"DATABASE_PASSWORD=\n", b"NAME=1\nNAME=2\n", b"APP_ENV=test\n"):
            local.write_bytes(content)
            with self.assertRaises(ValueError):
                setup.configure(root)
            self.assertEqual(content, local.read_bytes())
        local.unlink()
        os.link(root / ".env.example", local)
        with self.assertRaises(ValueError):
            setup.configure(root)


if __name__ == "__main__":
    unittest.main()
