"""Root-owned, stdlib-only Linux supervisor. Never import application code as root."""
import json
import os
from pathlib import Path
import secrets
import signal
import socket
import stat
import struct
import subprocess
import sys
import tempfile
import time
from uuid import UUID


def require(condition):
    if not condition:
        raise ValueError("Production startup refused")


def match(message, phase, challenge, expected):
    require(type(message) is dict and set(message) == {"phase", "challenge", "scope"})
    require(message["phase"] == phase and message["challenge"] == challenge)
    scope = message["scope"]
    require(type(scope) is dict and set(scope) == {
        "service", "environment", "project", "version", "name", "template", "database",
        "instance", "database_id", "heads",
    })
    require(scope["service"] == "agent" and scope["environment"] == "production")
    require(isinstance(scope["heads"], dict) and bool(scope["heads"]))
    if phase != "check" or scope["database_id"] is not None:
        require(isinstance(scope["database_id"], str) and str(UUID(scope["database_id"])) == scope["database_id"])
    if expected:
        if phase == "db-migrate" and expected["database_id"] is None:
            expected = dict(expected, database_id=scope["database_id"])
        require(scope == expected)
    return scope


def receipt(listener, child, phase, expected, uid, pid):
    deadline = time.monotonic() + 180
    listener.settimeout(0.5)
    while child.poll() is None and time.monotonic() < deadline:
        try:
            channel, _ = listener.accept()
        except TimeoutError:
            continue
        listener.close()
        with channel:
            channel.settimeout(10)
            peer, user, _ = struct.unpack("3i", channel.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
            require(peer == pid() and user == uid)
            challenge = secrets.token_hex(32)
            channel.sendall(challenge.encode() + b"\n")
            with channel.makefile("rb") as stream:
                scope = match(json.loads(stream.readline(16384)), phase, challenge, expected)
                channel.sendall(b"accepted\n")
                return scope
    raise ValueError("Isolated child failed or timed out")


def supervise(adapter):
    expected = None
    for phase in ("check", "db-migrate", "start"):
        uid, gid = adapter.identity(phase)
        with tempfile.TemporaryDirectory(dir="/run", prefix="agent-") as directory:
            path = Path(directory) / "control"
            os.chown(directory, 0, gid)
            os.chmod(directory, 0o710)
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as listener:
                listener.bind(str(path))
                os.chown(path, 0, gid)
                os.chmod(path, 0o620)
                listener.listen(1)
                child = adapter.start(phase, path)
                try:
                    expected = receipt(listener, child, phase, expected, uid, lambda: adapter.pid(child))
                    if phase != "start":
                        require(child.wait(timeout=20) == 0)
                except BaseException:
                    adapter.abort(child)
                    raise
    # Do not keep a control endpoint or migration process for Web restarts.
    return adapter.monitor(child)


def credential(path, uid):
    path = Path(path)
    require(path.is_absolute() and path.resolve(strict=True) == path)
    info = path.stat()
    require(stat.S_ISREG(info.st_mode) and info.st_uid == uid and info.st_nlink == 1)
    require(stat.S_IMODE(info.st_mode) in {0o400, 0o600})
    return path


class Source:
    def __init__(self):
        import pwd
        self.runtime = pwd.getpwnam(os.environ["AGENT_RUNTIME_USER"])
        self.migration = pwd.getpwnam(os.environ["AGENT_MIGRATION_USER"])
        require(self.runtime.pw_uid != self.migration.pw_uid and self.runtime.pw_uid and self.migration.pw_uid)
        self.file = credential(os.environ.pop("AGENT_MIGRATION_INPUT"), self.migration.pw_uid)
        self.root = Path(__file__).resolve().parents[2]
        self.python = self.root / ".venv/bin/python"

    def identity(self, phase):
        account = self.migration if phase == "db-migrate" else self.runtime
        return account.pw_uid, account.pw_gid

    def start(self, phase, path):
        uid, gid = self.identity(phase)
        env = {"PATH": "/usr/bin:/bin", "APP_ENV": "production", "AGENT_STARTUP_SOCKET": str(path)}
        args = ["app.serve"]
        if phase == "check":
            data = json.loads((self.root / "application.json").read_bytes())
            args.extend(["--check", "--expected-name", data["name"], "--expected-version", data["version"]])
        if phase == "db-migrate":
            args = ["app.startup", phase, "production"]
            env["DATABASE_MIGRATION_CREDENTIAL_FILE"] = str(self.file)
            self.file = None
        return subprocess.Popen([self.python, "-E", "-B", "-X", "utf8", "-m", *args],
                                user=uid, group=gid, extra_groups=[], cwd=self.root, env=env,
                                stdin=subprocess.DEVNULL, umask=0o077,
                                stdout=None if phase == "start" else subprocess.DEVNULL)

    def pid(self, child):
        return child.pid

    def abort(self, child):
        if child.poll() is None:
            child.kill()
        child.wait(timeout=10)

    def monitor(self, child):
        signal.signal(signal.SIGTERM, lambda *_: child.terminate())
        return child.wait()


def main():
    try:
        require(sys.platform == "linux" and os.geteuid() == 0 and sys.flags.isolated)
        require(not {"FIRST_ADMIN_FILE", "DATABASE_MIGRATION_CREDENTIAL_FILE"} & os.environ.keys())
        return supervise(Source())
    except Exception:
        print("Isolated production launch failed. Check roles, target, administrator and deployment inputs.",
              file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
