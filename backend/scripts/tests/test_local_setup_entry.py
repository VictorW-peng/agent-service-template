"""Run the installed launcher against a stand-in setup script, stopping at its lock."""
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[2]
WINDOWS = os.name == "nt"


class LocalSetupEntry(unittest.TestCase):
    def setUp(self):
        workspace = tempfile.TemporaryDirectory()
        self.addCleanup(workspace.cleanup)
        self.root = Path(workspace.name) / "project" / "agent service"
        self.root.mkdir(parents=True)
        self.git = self.root.parent / ".git"
        self.git.mkdir()
        if WINDOWS:
            self.command = ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File"]
            entry, helper, project = "service.ps1", "scripts/windows/common.ps1", "scripts/windows/project.ps1"
            stop = "function Enter-ControlLock { exit 33 }"
        else:
            self.command = ["bash"]
            entry, helper, project = "service.sh", "scripts/linux/service.sh", "scripts/linux/project.sh"
            stop = "lock_runtime() { exit 33; }"
        self.command.append(str(self.root / entry))
        (self.root / helper).parent.mkdir(parents=True)
        for name in (entry, helper, project):
            shutil.copyfile(ROOT / name, self.root / name)
        with (self.root / helper).open("a", encoding="utf-8", newline="\n") as script:
            script.write(f"\n{stop}\n")
        self.engine = self.root / "scripts/setup_local.py"
        self.engine.write_text("""
import os, sys
from pathlib import Path
assert sys.flags.isolated and sys.flags.dont_write_bytecode and sys.flags.utf8_mode
assert Path.cwd() == Path(__file__).resolve().parents[1]
assert len(sys.argv) == 2
with Path("calls").open("a") as calls:
    print(sys.argv[1], file=calls)
sys.exit(int(os.environ.get("SETUP_EXIT", "0")))
""", encoding="utf-8")

    def check(self, args, code, expected=None, **overrides):
        env = {k: v for k, v in os.environ.items() if k.upper() in {
            "PATH", "PATHEXT", "SYSTEMROOT", "WINDIR", "OS", "USERPROFILE", "HOME", "TEMP", "TMP",
        }}
        result = subprocess.run([*self.command, *args], cwd=self.root.parent, env=env | overrides,
                                capture_output=True, timeout=30)
        self.assertEqual(result.returncode, code, (args, result.stdout, result.stderr))
        calls = self.root / "calls"
        self.assertEqual(calls.read_text().splitlines() if calls.exists() else [], [expected] if expected else [])
        calls.unlink(missing_ok=True)
        self.assertFalse((self.root / ".runtime").exists())

    def test_explicit_setup_and_validation(self):
        self.check(["setup"], 0, "setup")
        self.check(["setup", "local"], 17, "setup", APP_ENV="local", SETUP_EXIT="17")
        for args in (["setup", "test"], ["setup", "production"], ["setup", ""], ["setup", "local", "x"],
                     ["start", "local", "x"], ["run", "test", "--show-model-requests"]):
            self.check(args, 2)
        for value in ("", "test", "production"):
            self.check(["setup"], 2, APP_ENV=value)
            self.check(["run", "local"], 2, APP_ENV=value)
        for value in ("", "external.env"):
            self.check(["setup"], 2, APP_ENV_FILE=value)
            self.check(["run"], 33, APP_ENV_FILE=value)
        for key in ("FIRST_ADMIN_FILE", "DATABASE_MIGRATION_CREDENTIAL_FILE", "AGENT_MIGRATION_INPUT",
                    "FIRST_ADMIN_PASSWORD"):
            self.check(["setup"], 1, **{key: ""})
            self.check(["start"], 1, **{key: "task-only"})

    def test_update_only_for_standalone_local(self):
        self.check(["update"], 0, "update")
        self.check(["update", "local"], 17, "update", SETUP_EXIT="17")
        self.check(["update", "production"], 2)
        self.check(["update", "test"], 2)
        self.check(["update"], 2, APP_ENV_FILE="external.env")
        self.check(["update"], 1, FIRST_ADMIN_FILE="private")

    def test_launch_before_lock_and_resume(self):
        self.check(["run", "--show-model-requests"], 17, "launch", SETUP_EXIT="17")
        self.check(["start", "local"], 33, "launch")
        for name in ("local", "test", "production"):
            (self.root / f".env.{name}").touch()
        self.check(["start"], 33, "launch")
        for name in ("local", "test", "production"):
            path = self.root / f".env.{name}"
            path.unlink()
            self.check(["start"], 33, "launch")
            path.touch()
        self.check(["setup"], 0, "setup")
        (self.root / ".startup").mkdir()
        (self.root / ".startup/setup-local.pending").touch()
        self.check(["run"], 33, "launch")

    def test_other_launch_paths(self):
        self.check(["start", "test"], 33)
        self.check(["run"], 33, APP_ENV="test")
        self.check(["restart"], 33)
        self.check(["status"], 3)
        self.check(["check", "local"], 1)
        self.check(["prepare", "local"], 1)
        if not WINDOWS:
            self.check(["run", "production"], 33)
        for folder in (self.root, self.root.parent, self.root.parent.parent):
            manifest = folder / "project-manifest.json"
            manifest.touch()
            self.check(["run"], 33)
            manifest.unlink()
        self.git.rmdir()
        self.check(["run"], 33)
        (self.root / ".git").touch()
        self.check(["run"], 33, "launch")
        self.engine.unlink()
        self.check(["run"], 33)


if __name__ == "__main__":
    unittest.main()
