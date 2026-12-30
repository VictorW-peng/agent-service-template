"""Linux, local rootful Docker only. Invoked from the verified release by deploy.sh."""
import json
import os
from pathlib import Path
import runpy
import secrets
import signal
import subprocess
import sys

ROOT = Path(__file__).resolve().parent
LAUNCH = runpy.run_path(str(ROOT / "launch.py"))
require = LAUNCH["require"]
DOCKER = ["/usr/bin/docker", "--host", "unix:///var/run/docker.sock"]


def output(*args):
    return subprocess.check_output([*DOCKER, *args], stdin=subprocess.DEVNULL,
                                   stderr=subprocess.DEVNULL, timeout=10).decode().strip()


class Compose:
    def __init__(self):
        self.runtime = int(os.environ["AGENT_RUNTIME_UID"])
        self.migration = int(os.environ["AGENT_MIGRATION_UID"])
        require(0 < self.runtime < 2**31 and 0 < self.migration < 2**31 and self.runtime != self.migration)
        self.file = LAUNCH["credential"](os.environ.pop("AGENT_MIGRATION_INPUT"), self.migration)
        self.target = Path(os.environ["AGENT_TARGET_DIR"])
        require(self.target.resolve(strict=True) == self.target and self.target.is_dir())
        require(not self.file.is_relative_to(self.target))
        private = Path(os.environ["AGENT_ENV_FILE"])
        require(private.resolve(strict=True) == private and not private.samefile(self.file))
        require(not any(":" in str(p) for p in (self.target, self.file, private)))
        self.image = output("image", "inspect", "--format", "{{.Id}}", os.environ["RELEASE_IMAGE"])
        self.job = None

    def identity(self, phase):
        uid = self.migration if phase == "db-migrate" else self.runtime
        return uid, uid

    def start(self, phase, path):
        uid, gid = self.identity(phase)
        self.name = "agent-launch-" + secrets.token_hex(16)
        self.job = None
        args = [*DOCKER, "compose", "-p", os.environ["RELEASE_NAME"], "--env-file", "/dev/null",
                "-f", str(ROOT / "compose.yaml")]
        if phase == "db-migrate":
            args.extend(["-f", str(ROOT / "compose.prepare.yaml")])
        args += ["run", "--rm", "--no-deps", "-T", "--pull", "never",
                "--name", self.name, "--user", f"{uid}:{gid}", "--label", f"io.agentos.launch={self.name}",
                "--volume", f"{path.parent}:/run/agent-control:ro",
                "--env", "AGENT_STARTUP_SOCKET=/run/agent-control/control"]
        command = ["app.serve", "--host", "0.0.0.0", "--port", "8000"]
        if phase == "check":
            command += ["--check", "--expected-name", os.environ["RELEASE_NAME"],
                        "--expected-version", os.environ["RELEASE_VERSION"]]
        elif phase == "db-migrate":
            args += ["--volume", f"{self.file}:/run/migration.json:ro",
                     "--env", "DATABASE_MIGRATION_CREDENTIAL_FILE=/run/migration.json"]
            command = ["app.startup", "db-migrate", "production"]
            self.file = None
        else:
            args += ["--service-ports"]
        env = {k: os.environ[k] for k in ("AGENT_ENV_FILE", "AGENT_TARGET_DIR", "RELEASE_IMAGE",
                                          "RELEASE_NAME", "RELEASE_VERSION", "BIND_ADDRESS", "BACKEND_PORT")
               if k in os.environ}
        env["RELEASE_IMAGE"] = self.image
        return subprocess.Popen([*args, "app", ".venv/bin/python", "-E", "-B", "-m", *command],
                                env=dict(env, PATH="/usr/bin:/bin"), stdin=subprocess.DEVNULL,
                                stdout=None if phase == "start" else subprocess.DEVNULL)

    def pid(self, child):
        # Select only the live container of this invocation, never a previous service or completed job.
        data = json.loads(output("inspect", "--type", "container", self.name))[0]
        require(data["Config"]["Labels"]["io.agentos.launch"] == self.name)
        self.job = data["Id"]
        require(data["Image"] == self.image and data["State"]["Running"]
                and data["HostConfig"]["RestartPolicy"]["Name"] in ("", "no"))
        return data["State"]["Pid"]

    def abort(self, child):
        if child.poll() is None:
            if self.job:
                subprocess.run([*DOCKER, "stop", "--time", "5", self.job],
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=15)
            child.terminate()
            child.wait(timeout=15)

    def monitor(self, child):
        def shutdown(*_):
            subprocess.run([*DOCKER, "stop", "--time", "60", self.job], timeout=75,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        signal.signal(signal.SIGTERM, shutdown)
        return child.wait()


def main():
    try:
        require(sys.platform == "linux" and os.geteuid() == 0 and sys.flags.isolated)
        require(not {"FIRST_ADMIN_FILE", "DATABASE_MIGRATION_CREDENTIAL_FILE"} & os.environ.keys())
        return LAUNCH["supervise"](Compose())
    except Exception:
        print("Isolated container deployment failed. Verify the release and task permissions.", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
