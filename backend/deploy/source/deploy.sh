#!/usr/bin/env bash
set -eu
exec python3 -I -S - "$0" "$@" <<'PY'
"""Deploy an extracted, trusted Linux source release."""
import argparse
import json
import os
import pwd
import re
import subprocess
import sys
import time
from pathlib import Path

root = Path(sys.argv[1]).resolve().parent
python = root / ".venv/bin/python"
prepared = root / ".venv/.prepared"


def prepare(wheels):
    venv = root / ".venv"
    if venv.exists() or venv.is_symlink():
        raise ValueError("extract to a fresh version directory, refusing to modify .venv")
    options = ["--no-python-downloads", "--config-file", "uv.toml"]
    offline = []
    if wheels is not None:
        if not wheels.is_dir():
            raise ValueError("supply an existing wheels directory")
        offline = ["--offline", "--no-index", "--only-binary", ":all:", "--find-links", wheels.resolve()]
    requirements = subprocess.check_output(
        ["uv", "export", *options, "--offline", "--locked", "--no-default-groups", "--no-emit-project"],
        cwd=root, stderr=subprocess.DEVNULL)
    venv.mkdir()
    subprocess.run(["uv", "venv", *options, "--offline", "--python", "3.13", ".venv"],
                   cwd=root, check=True, capture_output=True)
    subprocess.run(["uv", "pip", "sync", *options, "--python", python, *offline, "--require-hashes", "-"],
                   cwd=root, check=True, input=requirements, capture_output=True)
    prepared.touch()


def system(*command, **kwargs):
    prefix = [] if os.geteuid() == 0 else ["sudo"]
    return subprocess.run([*prefix, *command], capture_output=True, text=True, **kwargs)


class Service:
    def __init__(self, user):
        if not prepared.is_file() or not python.is_file():
            raise ValueError("run prepare successfully in a fresh version directory first")
        try:
            valid_user = re.fullmatch(r"[a-zA-Z_][a-zA-Z0-9_-]*", user) and pwd.getpwnam(user).pw_uid != 0
        except KeyError:
            valid_user = False
        if not valid_user:
            raise ValueError("--user must name an existing non-root service account")
        if not re.fullmatch(r"[/a-zA-Z0-9_.-]+", str(root)):
            raise ValueError("use an absolute release path containing only letters, digits, /, _, . and -")
        try:
            release = json.loads((root / "release.json").read_text())
            application = json.loads((root / "application.json").read_text())
            valid = (re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", release["name"])
                     and re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", release["version"])
                     and all(re.fullmatch(r"[0-9a-f]{40}(?:[0-9a-f]{24})?", item["commit"])
                             for item in (release, release["baseline"]))
                     and all(release[key] == application[key] for key in ("name", "version", "baseline")))
        except (KeyError, ValueError, TypeError):
            valid = False
        if not valid:
            raise ValueError("check release.json and application.json for invalid or mismatched release")
        self.name = release["name"]
        self.version = release["version"]
        self.user = user
        self.unit = f"agent-{self.name}.service"
        self.config = f"/etc/{self.name}/production.env"
        self.command = ["/usr/bin/env", "APP_ENV=production", "PYTHON_DOTENV_DISABLED=1",
                        f"AGENT_WORKSPACE_DIR=/var/lib/{self.name}/workspace", str(python), "-m"]
        self.identity = ["--expected-name", self.name, "--expected-version", self.version]

    def probe(self, *module):
        # EnvironmentFile takes precedence over Environment= in systemd. Both
        # probes and the unit set deployment-owned keys last via /usr/bin/env.
        return system("systemd-run", "--wait", "--pipe", "--quiet", "--collect",
                      f"--uid={self.user}", f"--working-directory={root}",
                      f"--property=EnvironmentFile={self.config}", *self.command,
                      *module, *self.identity)

    def check(self):
        result = self.probe("app.serve", "--check")
        if result.returncode:
            for line in result.stderr.splitlines():
                if line.startswith("serve.py: error: "):
                    print(line, file=sys.stderr)
            raise ValueError(f"preflight failed: check systemd permissions, {self.config}, access policy, "
                             "PostgreSQL, model and workspace")

    def status(self):
        result = system("systemctl", "show", "-p", "FragmentPath,DropInPaths,WorkingDirectory,ActiveState,MainPID",
                        self.unit, check=True)
        return dict(line.split("=", 1) for line in result.stdout.splitlines() if "=" in line)

    def activate(self):
        template = (root / "agent.service.in").read_text()
        unit = template.format(name=self.name, user=self.user, root=root, config=self.config,
                               start=" ".join([*self.command, "app.serve"]))
        target = Path("/etc/systemd/system") / self.unit
        current = self.status()
        marker = f"# Managed by deploy.sh for {self.name}\n"
        if (current.get("DropInPaths") or current.get("FragmentPath") not in ("", None, str(target))
                or target.is_symlink() or (target.exists() and not target.read_text().startswith(marker))):
            raise ValueError(f"refusing to replace unmanaged {self.unit} or its overrides")
        if target.exists():
            print(f"Previous release: {current.get('WorkingDirectory')}", flush=True)
        incoming = f"{target}.new"
        system("install", "-T", "-m", "0644", "/dev/stdin", incoming, input=unit, check=True)
        system("mv", "-T", incoming, target, check=True)
        system("systemctl", "daemon-reload", check=True)
        system("systemctl", "enable", self.unit, check=True)
        system("systemctl", "restart", self.unit, check=True)
        self.wait_ready()

    def wait_ready(self):
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline:
            healthy = self.probe("app.framework.config.health").returncode == 0
            state = self.status()
            if (state.get("WorkingDirectory") != str(root)
                    or state.get("ActiveState") in {"failed", "inactive"}):
                break
            if healthy and state.get("ActiveState") == "active" and int(state.get("MainPID", 0)) > 0:
                print(f"{self.unit} {self.version} ready")
                return
            time.sleep(1)
        raise ValueError(f"health check failed: journalctl -u {self.unit}")


parser = argparse.ArgumentParser(prog="bash deploy.sh", description=__doc__)
actions = parser.add_subparsers(dest="action", required=True)
actions.add_parser("prepare", help="Create a fresh .venv with locked runtime dependencies").add_argument(
    "--wheels", type=Path, help="Use an offline directory of target-platform wheels")
for action in ("check", "activate"):
    actions.add_parser(action).add_argument("--user", default="agent", help="Service account (default: agent)")
args = parser.parse_args(sys.argv[2:])
try:
    if args.action == "prepare":
        prepare(args.wheels)
    else:
        service = Service(args.user)
        service.check()
        if args.action == "activate":
            service.activate()
except subprocess.CalledProcessError:
    if args.action == "activate":
        sys.exit(f"activate failed: check permissions, systemctl status {service.unit} and journalctl -u {service.unit}")
    sys.exit("prepare failed: check Python 3.13, uv.lock and availability of locked dependencies")
except (OSError, ValueError) as error:
    sys.exit(f"{args.action} failed: {error}")
PY
