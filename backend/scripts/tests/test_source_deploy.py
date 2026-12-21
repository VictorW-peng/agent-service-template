"""Exercise the extracted Linux source CLI without privileged writes or network."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


SOURCE = Path(__file__).resolve().parents[2] / "deploy/source"


@unittest.skipUnless(sys.platform == "linux", "Linux source deployment")
class SourceDeployTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.release = self.base / "example-1.2.3"
        shutil.copytree(SOURCE, self.release)
        self.log = self.base / "calls"
        self.log.touch()
        self.env = dict(os.environ, PATH=f"{self.base}:/usr/bin:/bin", CALLS=str(self.log))
        self.command("uv", """
if [[ "$1" == venv ]]; then mkdir -p .venv/bin; touch .venv/bin/python; fi
if [[ "$1" == export ]]; then echo dependency==1; fi
if [[ "$1" == pip ]]; then grep -q dependency==1; fi
""")

    def command(self, name, body):
        tool = self.base / name
        tool.write_text(f'#!/bin/bash\necho "{name} $*" >> "$CALLS"\n{body}\n')
        tool.chmod(0o755)

    def deploy(self, *args):
        return subprocess.run(["bash", self.release / "deploy.sh", *args], env=self.env,
                              cwd=self.base, text=True, capture_output=True, timeout=10)

    def test_offline_prepare(self):
        wheels = self.base / "target wheels"
        wheels.mkdir()
        result = self.deploy("prepare", "--wheels", wheels.name)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue((self.release / ".venv/bin/python").is_file())
        calls = self.log.read_text().splitlines()
        export = next(line for line in calls if line.startswith("uv export"))
        for flag in ("--no-default-groups", "--no-emit-project", "--locked", "--offline"):
            self.assertIn(flag, export)
        install = next(line for line in calls if line.startswith("uv pip sync"))
        for flag in ("--offline", "--no-index", f"--find-links {wheels}", "--require-hashes"):
            self.assertIn(flag, install)
        # Some locked dependencies publish only source distributions.
        self.assertNotIn("--only-binary", install)
        self.assertNotIn("--no-build", install)
        self.assertTrue(all("--no-python-downloads" in call for call in calls))

    def test_prepare_never_reuses_a_deployed_environment(self):
        first = self.deploy("prepare")
        self.assertEqual(first.returncode, 0, first.stderr)
        self.log.write_text("")
        again = self.deploy("prepare")
        self.assertNotEqual(again.returncode, 0)
        self.assertIn("fresh", again.stderr)
        self.assertEqual(self.log.read_text(), "")

    def new_release(self):
        self.release_info = {"name": "billing", "version": "1.2.3", "commit": "a" * 40,
                             "baseline": {"version": "0.1.0", "commit": "b" * 40}}
        for filename in ("release.json", "application.json"):
            (self.release / filename).write_text(json.dumps(self.release_info))
        self.command("sudo", 'exec "$@"')
        self.command("systemd-run", 'exit 0')
        self.command("systemctl", 'exit 1')
        self.command("install", 'exit 1')

    def staged_release(self):
        self.new_release()
        result = self.deploy("prepare")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.log.write_text("")

    def test_check_uses_service_environment_and_release_identity(self):
        self.staged_release()
        result = self.deploy("check", "--user", "nobody")
        self.assertEqual(result.returncode, 0, result.stderr)
        calls = self.log.read_text()
        self.assertNotIn("systemctl", calls)
        self.assertNotIn("install ", calls)
        for arg in ("systemd-run", "--uid=nobody", f"--working-directory={self.release}",
                    "EnvironmentFile=/etc/billing/production.env", "APP_ENV=production",
                    "AGENT_WORKSPACE_DIR=/var/lib/billing/workspace", "PYTHON_DOTENV_DISABLED=1",
                    f"{self.release}/.venv/bin/python -m app.serve --check",
                    "--expected-name billing --expected-version 1.2.3"):
            self.assertIn(arg, calls)

    def test_rejects_root_and_mismatched_release_before_using_privileges(self):
        self.staged_release()
        result = self.deploy("check", "--user", "root")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("non-root", result.stderr)
        for name, version in (("billing", "9.9.9"), ("../unrelated", "1.2.3")):
            (self.release / "release.json").write_text(json.dumps(
                dict(self.release_info, name=name, version=version)))
            result = self.deploy("check", "--user", "nobody")
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("release.json", result.stderr)
        self.assertEqual(self.log.read_text(), "")

    def test_activate_rechecks_changed_configuration_before_switching(self):
        self.staged_release()
        self.assertEqual(self.deploy("check", "--user", "nobody").returncode, 0)
        self.log.write_text("")
        self.command("systemd-run", 'echo "credential-values" >&2; exit 1')
        result = self.deploy("activate", "--user", "nobody")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("activate failed", result.stderr)
        self.assertIn("preflight", result.stderr)
        self.assertNotIn("credential-values", result.stdout + result.stderr)
        self.assertIn("app.serve --check", self.log.read_text())
        self.assertNotIn("systemctl", self.log.read_text())
        self.assertNotIn("install ", self.log.read_text())

    def test_check_only_reports_sanitized_preflight_diagnostic(self):
        self.staged_release()
        self.command("systemd-run", """
echo 'credential-values'
echo 'systemd: credential-values' >&2
echo 'serve.py: error: invalid POSTGRESQL_DATABASE_URL' >&2
exit 1
""")
        result = self.deploy("check", "--user", "nobody")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("serve.py: error: invalid POSTGRESQL_DATABASE_URL", result.stderr)
        self.assertNotIn("credential-values", result.stdout + result.stderr)

    def manager(self):
        self.env.update(UNIT=str(self.base / "unit"), RELEASE=str(self.release))
        # Capture system writes in the fixture. Never use the host manager or sudo.
        self.command("install", 'cat > "$UNIT"')
        self.command("mv", 'exit 0')
        self.command("systemctl", """
if [[ "$1" == show ]]; then
    echo WorkingDirectory=$RELEASE
    echo ActiveState=active
    echo MainPID=324
fi
""")

    def test_activate_installs_enables_and_verifies_the_running_service(self):
        self.staged_release()
        self.manager()
        result = self.deploy("activate", "--user", "nobody")
        self.assertEqual(result.returncode, 0, result.stderr)
        unit = (self.base / "unit").read_text()
        for directive in ("User=nobody", f"WorkingDirectory={self.release}",
                          "EnvironmentFile=/etc/billing/production.env", "APP_ENV=production",
                          "PYTHON_DOTENV_DISABLED=1", "AGENT_WORKSPACE_DIR=/var/lib/billing/workspace",
                          f"{self.release}/.venv/bin/python -m app.serve", "Restart=on-failure",
                          "WantedBy=multi-user.target"):
            self.assertIn(directive, unit)
        calls = self.log.read_text()
        self.assertIn("/etc/systemd/system/agent-billing.service", calls)
        self.assertIn("systemctl daemon-reload", calls)
        self.assertIn("systemctl enable agent-billing.service", calls)
        self.assertLess(calls.index("systemctl restart agent-billing.service"),
                        calls.index("app.framework.config.health --expected-name billing --expected-version 1.2.3"))

    def test_protects_unmanaged_units(self):
        self.staged_release()
        self.manager()
        self.command("systemctl", 'echo FragmentPath=/usr/lib/systemd/system/agent-billing.service')
        result = self.deploy("activate", "--user", "nobody")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("unmanaged", result.stderr)
        self.assertFalse((self.base / "unit").exists())
        self.assertNotIn("restart", self.log.read_text())

    def test_healthy_endpoint_cannot_hide_failed_or_wrong_service(self):
        self.staged_release()
        self.manager()
        for directory, state in (("$RELEASE", "failed"), ("/opt/unrelated", "active")):
            self.command("systemctl", f"""
if [[ "$1" == show ]]; then
    echo WorkingDirectory={directory}
    echo ActiveState={state}
    echo MainPID=999
fi
""")
            result = self.deploy("activate", "--user", "nobody")
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("journalctl -u agent-billing.service", result.stderr)
            self.assertNotIn("ready", result.stdout)

    def test_failed_install_stays_unprepared_and_redacts_uv_errors(self):
        self.new_release()
        self.command("uv", """
if [[ "$1" == pip ]]; then echo "private-index-token" >&2; exit 1; fi
""")
        result = self.deploy("prepare")
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn("private-index-token", result.stderr + result.stdout)
        self.assertIn("prepare failed", result.stderr)
        self.log.write_text("")
        result = self.deploy("activate", "--user", "nobody")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("prepare", result.stderr)
        self.assertEqual(self.log.read_text(), "")
