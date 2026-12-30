"""Linux deployment CLI tests with a disposable Docker substitute."""
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from scripts.tests.compose_env import isolated_compose_env

ROOT = Path(__file__).resolve().parents[2]
IMAGE = "registry.local:5000/team/equipment-agent:1.0.0"
COMMIT = "a" * 40
BASE = "b" * 40


@unittest.skipUnless(sys.platform == "linux", "Linux deployment script")
class ComposeDeployment(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        deploy = self.root / "version 1"
        shutil.copytree(ROOT / "deploy/compose", deploy)
        self.cli = deploy / "deploy.sh"
        (deploy / "release.env").write_text(
            f"RELEASE_IMAGE={IMAGE}\nRELEASE_NAME=equipment-agent\nRELEASE_VERSION=1.0.0\n"
            f"RELEASE_COMMIT={COMMIT}\nBASELINE_VERSION=0.2.0\nBASELINE_COMMIT={BASE}\n")
        self.env = dict(isolated_compose_env(), PATH=f"{self.root}:{os.environ['PATH']}",
                        TRACE=str(self.root / "actions"), IMAGE=IMAGE, CHECK="pass",
                        LABELS=f"backend equipment-agent 1.0.0 {COMMIT} 0.2.0 {BASE}")
        self.env.pop("APP_ENV_FILE", None)
        self.env.update(RELEASE_IMAGE="wrong", RELEASE_NAME="wrong", COMPOSE_PROJECT_NAME="wrong")
        (deploy / ".env").write_text("RELEASE_IMAGE=wrong\nAPP_ENV=test\n")
        (self.root / ".startup/targets").mkdir(parents=True)
        self.private = self.root / ".env.production"
        self.private.write_text("OPENAI_API_KEY=secret\nBACKEND_PORT=6666\n")
        docker = self.root / "docker"
        docker.write_text("""#!/bin/bash
echo "$*" >> "$TRACE"
case "$1 $2" in
    "image inspect")
        if [[ -e $TRACE.changed ]]; then echo other; else echo "$LABELS"; fi;;
    "pull "*) exit 0;;
    "load "*) echo "Loaded image: $LOADED";;
    "compose "*)
        [[ $RELEASE_IMAGE == "$IMAGE" && $RELEASE_NAME == equipment-agent ]] || exit 1
        case " $* " in
            *" config --quiet "*) exit 0;;
            *" run "*)
                [[ "$*" == *" --pull never "* && "$*" == *" app.serve --check "* &&
                   "$*" != *" --service-ports "* ]] || exit 1
                if [[ $CHECK == read ]]; then cat >/dev/null; fi
                if [[ $CHECK == fail ]]; then
                    echo secret >&2
                    echo 'serve.py: error: invalid DATABASE_PASSWORD' >&2
                    exit 1
                fi
                if [[ $CHECK == retag ]]; then touch "$TRACE.changed"; fi;;
            *" up "*)
                [[ "$*" == *" --no-build"* && "$*" == *" --pull never "* &&
                   "$*" == *" --wait"* && "$*" == *" --force-recreate"* ]] || exit 1
                touch "$TRACE.active";;
            *) exit 1;;
        esac;;
    *) exit 1;;
esac
""")
        docker.chmod(0o755)

    def deploy(self, *args, ok=True):
        result = subprocess.run(["bash", self.cli, *args], cwd=self.root, env=self.env,
                                capture_output=True, text=True)
        self.assertEqual(result.returncode == 0, ok, result.stderr)
        return result.stdout + result.stderr

    def test_prepare_requires_explicit_source_and_checks_loaded_reference_and_metadata(self):
        self.deploy("prepare", ok=False)
        self.deploy("prepare", "--pull", "--load", "archive", ok=False)
        self.assertFalse(Path(self.env["TRACE"]).exists())
        self.deploy("prepare", "--pull")
        self.assertIn(f"pull {IMAGE}", Path(self.env["TRACE"]).read_text())
        Path(self.env["TRACE"]).write_text("")
        (self.root / "archive").touch()
        self.env["LOADED"] = "another/" + IMAGE
        self.deploy("prepare", "--load", "archive", ok=False)
        self.env["LOADED"] = IMAGE
        self.deploy("prepare", "--load", "archive")
        self.env["LABELS"] = self.env["LABELS"].replace(COMMIT, "c" * 40)
        self.deploy("prepare", "--load", "archive", ok=False)
        self.assertNotIn("pull", Path(self.env["TRACE"]).read_text())

    def test_retagging_during_preflight_does_not_activate_another_image(self):
        self.env["CHECK"] = "retag"
        self.deploy("activate", ok=False)
        self.assertFalse(Path(self.env["TRACE"] + ".active").exists())

    def test_check_preserves_remaining_commands_in_piped_script(self):
        self.env["CHECK"] = "read"
        result = subprocess.run(["bash", "-se", "--", self.cli], cwd=self.root, env=self.env,
                                input='bash "$1" check\necho continued\n', text=True, capture_output=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("continued", result.stdout)

    def test_activate_rechecks_target_and_configuration_before_replacing_service(self):
        active = Path(self.env["TRACE"] + ".active")
        self.deploy("check")
        self.assertFalse(active.exists())
        self.env["CHECK"] = "fail"
        diagnostic = self.deploy("activate", ok=False)
        self.assertIn("activate", diagnostic)
        self.assertIn("serve.py: error: invalid DATABASE_PASSWORD", diagnostic)
        self.assertNotIn("secret", diagnostic)
        self.assertFalse(active.exists())
        self.env["CHECK"] = "pass"
        self.env["APP_ENV_FILE"] = str(self.root / "missing")
        self.deploy("activate", ok=False)
        self.assertFalse(active.exists())
        self.env["APP_ENV_FILE"] = str(self.private)
        self.deploy("activate")
        self.assertTrue(active.exists())
        self.env["LABELS"] = self.env["LABELS"].replace("backend", "other")
        self.deploy("activate", ok=False)
