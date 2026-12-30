"""Offline, isolated regression tests for standalone template root dev.ps1 / dev.sh."""
from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.request

REPO_ROOT = Path(__file__).resolve().parents[2]
WINDOWS = os.name == "nt"


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def http_get_status(url: str) -> int | None:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(url, timeout=1.5) as resp:
            return int(resp.status)
    except Exception:
        return None


def git(cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
    env = {
        k: v
        for k, v in os.environ.items()
        if k.upper() in {"PATH", "PATHEXT", "SYSTEMROOT", "WINDIR", "HOME", "USERPROFILE", "TEMP", "TMP"}
    }
    env["GIT_CONFIG_GLOBAL"] = os.devnull
    env["GIT_CONFIG_NOSYSTEM"] = "1"
    env["GIT_CONFIG_COUNT"] = "0"
    return subprocess.run(
        ["git", *args],
        cwd=cwd,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    )


FAKE_VITE_JS = r"""
import fs from "node:fs";
import http from "node:http";
import path from "node:path";

const args = process.argv.slice(2);
let host = "127.0.0.1";
let port = Number(process.env.BROWSER_HOST_PORT || "15001");
for (let i = 0; i < args.length; i++) {
  if (args[i] === "--host" && args[i + 1]) host = args[++i];
  if (args[i] === "--port" && args[i + 1]) port = Number(args[++i]);
}
const dumpPath = path.join(process.cwd(), "vite-env-dump.json");
fs.writeFileSync(dumpPath, JSON.stringify({ argv: args, env: process.env, pid: process.pid }), "utf8");
const server = http.createServer((req, res) => {
  res.writeHead(200, { "content-type": "text/plain; charset=utf-8" });
  res.end("ok");
});
server.listen(port, host, () => {
  console.log(`stub vite listening on http://${host}:${port}`);
});
process.on("SIGTERM", () => {
  server.close(() => process.exit(0));
});
""".lstrip()


UNRELATED_SERVER_JS = r"""
import http from "node:http";
const port = Number(process.argv[2]);
const server = http.createServer((req, res) => {
  res.writeHead(200, { "content-type": "text/plain" });
  res.end("unrelated");
});
server.listen(port, "127.0.0.1", () => {
  console.log("ready");
});
""".lstrip()


STUB_BACKEND_PS1 = r"""
param([Parameter(ValueFromRemainingArguments = $true)][string[]]$Rest)
$ErrorActionPreference = 'Stop'
$root = $PSScriptRoot
$calls = Join-Path $root 'backend-calls.log'
$stateFile = Join-Path $root 'backend-running.txt'
$portFile = Join-Path $root 'backend-port.txt'
$port = if (Test-Path -LiteralPath $portFile) { (Get-Content -LiteralPath $portFile -Raw).Trim() } else { '15002' }
$prefixFile = Join-Path $root 'backend-prefix.txt'
$prefix = if (Test-Path -LiteralPath $prefixFile) { (Get-Content -LiteralPath $prefixFile -Raw).Trim() } else { '/api' }
Add-Content -LiteralPath $calls -Value ($Rest -join ' ') -Encoding UTF8
$action = if ($Rest.Count -gt 0) { $Rest[0] } else { '' }
switch ($action) {
    'update' {
        Write-Output 'Backend local configuration and dependencies updated.'
        exit 0
    }
    'start' {
        Set-Content -LiteralPath $stateFile -Value "local`n$port`n$prefix" -Encoding UTF8
        Write-Output "Service ready: PID 99999, local, http://127.0.0.1:$port$prefix/health"
        exit 0
    }
    'restart' {
        Set-Content -LiteralPath $stateFile -Value "local`n$port`n$prefix" -Encoding UTF8
        Write-Output "Service ready: PID 99999, local, http://127.0.0.1:$port$prefix/health"
        exit 0
    }
    'status' {
        if (-not (Test-Path -LiteralPath $stateFile)) {
            Write-Output 'Service is not running.'
            exit 3
        }
        $lines = Get-Content -LiteralPath $stateFile -Encoding UTF8
        Write-Output "Service ready: PID 99999, $($lines[0]), http://127.0.0.1:$($lines[1])$($lines[2])/health"
        exit 0
    }
    'stop' {
        if (Test-Path -LiteralPath $stateFile) { Remove-Item -LiteralPath $stateFile -Force }
        Write-Output 'Windows service stopped; logs retained.'
        exit 0
    }
    default {
        [Console]::Error.WriteLine('Invalid stub backend action')
        exit 2
    }
}
""".lstrip()


STUB_BACKEND_SH = r"""#!/usr/bin/env bash
set -euo pipefail
ROOT="$(cd "$(dirname "$0")" && pwd -P)"
CALLS="$ROOT/backend-calls.log"
STATE="$ROOT/backend-running.txt"
PORT="$( [ -f "$ROOT/backend-port.txt" ] && tr -d '\r\n' < "$ROOT/backend-port.txt" || echo 15002 )"
PREFIX="$( [ -f "$ROOT/backend-prefix.txt" ] && tr -d '\r\n' < "$ROOT/backend-prefix.txt" || echo /api )"
printf '%s\n' "$*" >> "$CALLS"
action="${1:-}"
case "$action" in
  update)
    echo "Backend local configuration and dependencies updated."
    exit 0 ;;
  start|restart)
    printf 'local\n%s\n%s\n' "$PORT" "$PREFIX" > "$STATE"
    echo "Service ready: PID 99999, local, http://127.0.0.1:${PORT}${PREFIX}/health"
    exit 0 ;;
  status)
    if [ ! -f "$STATE" ]; then
      echo "Service is not running."
      exit 3
    fi
    mapfile -t LINES < "$STATE"
    echo "Service ready: PID 99999, ${LINES[0]}, http://127.0.0.1:${LINES[1]}${LINES[2]}/health"
    exit 0 ;;
  stop)
    rm -f "$STATE"
    echo "Agent service and its process group stopped."
    exit 0 ;;
  *)
    echo "Invalid stub backend action" >&2
    exit 2 ;;
esac
""".lstrip()


class TemplateDevHostTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="template-dev-host-")
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name) / "template repo"
        self.root.mkdir()
        git(self.root, "init", "-q")
        shutil.copyfile(REPO_ROOT / ".gitignore", self.root / ".gitignore")
        shutil.copyfile(REPO_ROOT / "dev.ps1", self.root / "dev.ps1")
        shutil.copyfile(REPO_ROOT / "dev.sh", self.root / "dev.sh")
        (self.root / "scripts").mkdir()
        shutil.copyfile(REPO_ROOT / "scripts" / "template_dev.py", self.root / "scripts" / "template_dev.py")

        self.backend = self.root / "backend"
        self.backend.mkdir()
        (self.backend / "template.json").write_text('{"repository":"https://example.invalid/t","version":"0.2.0"}\n', encoding="utf-8")
        (self.backend / "service.ps1").write_text(STUB_BACKEND_PS1, encoding="utf-8")
        (self.backend / "service.sh").write_text(STUB_BACKEND_SH, encoding="utf-8", newline="\n")
        if not WINDOWS:
            os.chmod(self.root / "dev.sh", 0o755)
            os.chmod(self.backend / "service.sh", 0o755)

        self.test_host = self.root / "test-host"
        self.test_host.mkdir()
        shutil.copyfile(REPO_ROOT / "test-host" / ".gitignore", self.test_host / ".gitignore")
        shutil.copyfile(REPO_ROOT / "test-host" / ".env.example", self.test_host / ".env.example")
        (self.test_host / "package.json").write_text('{"name":"stub-host","type":"module"}\n', encoding="utf-8")
        (self.test_host / "package-lock.json").write_text('{"name":"stub-host","lockfileVersion":3}\n', encoding="utf-8")
        (self.test_host / "stub-vite.mjs").write_text(FAKE_VITE_JS, encoding="utf-8", newline="\n")

        self.stub_bin = Path(self.tmp.name) / "stub-bin"
        self.stub_bin.mkdir()
        self._install_stub_npm()

        self.extra_procs: list[subprocess.Popen] = []
        self.addCleanup(self._cleanup_procs)

    def _cleanup_procs(self):
        # Always try stopping managed test-host cleanly before temp dir teardown.
        try:
            self.run_dev("stop")
        except Exception:
            pass
        for proc in self.extra_procs:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=5)
            for stream in (proc.stdout, proc.stderr):
                if stream:
                    stream.close()

    def _install_stub_npm(self):
        python_exe = sys.executable
        installer = self.stub_bin / "fake_npm.py"
        installer.write_text(
            "import json, os, shutil, sys\n"
            "from pathlib import Path\n"
            "cwd = Path.cwd()\n"
            "with (cwd / 'npm-calls.log').open('a', encoding='utf-8') as f:\n"
            "    f.write(' '.join(sys.argv[1:]) + '\\n')\n"
            "(cwd / 'npm-env-dump.json').write_text(json.dumps(dict(os.environ)), encoding='utf-8')\n"
            "if sys.argv[1:] != ['ci']:\n"
            "    sys.exit(2)\n"
            "target = cwd / 'node_modules' / 'vite' / 'bin'\n"
            "target.mkdir(parents=True, exist_ok=True)\n"
            "shutil.copyfile(cwd / 'stub-vite.mjs', target / 'vite.js')\n",
            encoding="utf-8",
            newline="\n",
        )
        if WINDOWS:
            (self.stub_bin / "npm.cmd").write_text(
                f'@echo off\r\n"{python_exe}" -I -B -X utf8 "{installer}" %*\r\n',
                encoding="utf-8",
            )
        else:
            npm_sh = self.stub_bin / "npm"
            npm_sh.write_text(
                f'#!/usr/bin/env bash\nexec "{python_exe}" -I -B -X utf8 "{installer}" "$@"\n',
                encoding="utf-8",
                newline="\n",
            )
            os.chmod(npm_sh, 0o755)

    def _base_env(self, overrides: dict[str, str] | None = None) -> dict[str, str]:
        keep = {
            "PATH", "PATHEXT", "SYSTEMROOT", "WINDIR", "COMSPEC", "OS",
            "USERPROFILE", "HOME", "HOMEDRIVE", "HOMEPATH", "APPDATA", "LOCALAPPDATA",
            "TEMP", "TMP", "TMPDIR", "NUMBER_OF_PROCESSORS", "PROCESSOR_ARCHITECTURE",
        }
        env = {k: v for k, v in os.environ.items() if k.upper() in keep}
        python_dir = str(Path(sys.executable).parent)
        env["PATH"] = os.pathsep.join([str(self.stub_bin), python_dir, env.get("PATH", "")])
        if overrides:
            env.update(overrides)
        return env

    def run_dev(self, *args: str, env_overrides: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
        if WINDOWS:
            cmd = [
                "powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass",
                "-File", str(self.root / "dev.ps1"), *args,
            ]
        else:
            cmd = ["bash", str(self.root / "dev.sh"), *args]
        return subprocess.run(
            cmd,
            cwd=self.root,
            env=self._base_env(env_overrides),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=60,
        )

    def spawn_unrelated_node(self, port: int) -> subprocess.Popen:
        script = Path(self.tmp.name) / "unrelated.mjs"
        script.write_text(UNRELATED_SERVER_JS, encoding="utf-8", newline="\n")
        node = shutil.which("node")
        self.assertIsNotNone(node, "node is required for isolated host stub tests")
        proc = subprocess.Popen(
            [node, str(script), str(port)],
            cwd=self.tmp.name,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            start_new_session=not WINDOWS,
        )
        self.extra_procs.append(proc)
        deadline = time.monotonic() + 10.0
        while time.monotonic() < deadline:
            if http_get_status(f"http://127.0.0.1:{port}/") == 200:
                return proc
            if proc.poll() is not None:
                self.fail(f"Unrelated node server exited early: {proc.stderr.read()}")
            time.sleep(0.1)
        self.fail("Unrelated node server did not become ready")

    def state_file(self) -> Path:
        return self.root / ".runtime" / "dev-host" / ("windows" if WINDOWS else "linux") / "host.json"

    def test_help_and_cli_env_validation_are_read_only(self):
        res = self.run_dev()
        self.assertEqual(res.returncode, 0, res.stderr)
        for token in ("update", "start", "restart", "status", "stop", "test-host/.env.local"):
            self.assertIn(token, res.stdout)
        self.assertFalse((self.root / ".runtime").exists())
        self.assertFalse((self.test_host / ".env.local").exists())

        status = self.run_dev("status")
        self.assertEqual(status.returncode, 3, (status.stdout, status.stderr))
        self.assertFalse((self.root / ".runtime").exists())
        self.assertFalse((self.test_host / ".env.local").exists())

        for bad_args in (
            ("unknown",),
            ("start", "test"),
            ("start", "production"),
            ("start", ""),
            ("start", "local", "--bad"),
            ("restart", "test"),
            ("update", "test"),
            ("update", "--show-model-requests"),
            ("status", "local"),
            ("stop", "local"),
        ):
            r = self.run_dev(*bad_args)
            self.assertEqual(r.returncode, 2, (bad_args, r.stdout, r.stderr))

        for bad_env in (
            {"APP_ENV": "test"},
            {"APP_ENV": "production"},
            {"APP_ENV": ""},
            {"APP_ENV_FILE": "external.env"},
        ):
            r = self.run_dev("start", env_overrides=bad_env)
            self.assertEqual(r.returncode, 2, (bad_env, r.stdout, r.stderr))
            r_upd = self.run_dev("update", env_overrides=bad_env)
            self.assertEqual(r_upd.returncode, 2, (bad_env, r_upd.stdout, r_upd.stderr))

        for key in ("FIRST_ADMIN_FILE", "FIRST_ADMIN_PASSWORD", "DATABASE_MIGRATION_CREDENTIAL_FILE", "AGENT_MIGRATION_INPUT"):
            r = self.run_dev("start", env_overrides={key: "secret-path"})
            self.assertEqual(r.returncode, 1, (key, r.stdout, r.stderr))

        manifest = self.root / "project-manifest.json"
        manifest.write_text("{}\n", encoding="utf-8")
        try:
            r = self.run_dev("status")
            self.assertEqual(r.returncode, 1, (r.stdout, r.stderr))
            self.assertIn("standalone", r.stderr.lower())
        finally:
            manifest.unlink()

    def test_update_syncs_lock_and_env_without_starting_and_strips_secrets(self):
        secrets_env = {
            "OPENAI_API_KEY": "secret-openai-999",
            "DATABASE_PASSWORD": "secret-db-999",
            "AGENT_BRIDGE_TOKEN": "secret-bridge-999",
            "NACOS_PASSWORD": "secret-nacos-999",
            "MCP_SERVICE_AUTH_VALUE": "secret-mcp-999",
            "TOKEN_SECRET": "secret-token-999",
        }
        res = self.run_dev("update", env_overrides=secrets_env)
        self.assertEqual(res.returncode, 0, (res.stdout, res.stderr))
        self.assertEqual((self.backend / "backend-calls.log").read_text(encoding="utf-8-sig").splitlines(), ["update local"])
        self.assertFalse((self.backend / "backend-running.txt").exists())
        self.assertFalse(self.state_file().exists())
        self.assertTrue((self.test_host / ".env.local").is_file())
        env_text = (self.test_host / ".env.local").read_text(encoding="utf-8")
        self.assertIn("BROWSER_HOST_PORT=15001", env_text)
        self.assertIn("BROWSER_PORT=15002", env_text)
        for secret_key, secret_val in secrets_env.items():
            self.assertNotIn(secret_key, env_text)
            self.assertNotIn(secret_val, env_text)
            self.assertNotIn(secret_val, res.stdout)
            self.assertNotIn(secret_val, res.stderr)

        npm_env = json.loads((self.test_host / "npm-env-dump.json").read_text(encoding="utf-8"))
        for secret_key in secrets_env:
            self.assertNotIn(secret_key, npm_env)
        self.assertEqual((self.test_host / "npm-calls.log").read_text(encoding="utf-8").splitlines(), ["ci"])

        # Second update with unchanged lock skips npm ci.
        res2 = self.run_dev("update", "local")
        self.assertEqual(res2.returncode, 0, (res2.stdout, res2.stderr))
        self.assertEqual((self.test_host / "npm-calls.log").read_text(encoding="utf-8").splitlines(), ["ci"])

        # Lock change re-triggers npm ci without starting services.
        (self.test_host / "package-lock.json").write_text('{"name":"stub-host","lockfileVersion":3,"rev":2}\n', encoding="utf-8")
        res3 = self.run_dev("update")
        self.assertEqual(res3.returncode, 0, (res3.stdout, res3.stderr))
        self.assertEqual((self.test_host / "npm-calls.log").read_text(encoding="utf-8").splitlines(), ["ci", "ci"])
        self.assertFalse(self.state_file().exists())

    def test_full_lifecycle_reuse_restart_secret_isolation_and_safe_stop(self):
        host_port = free_port()
        backend_port = free_port()
        while backend_port == host_port:
            backend_port = free_port()
        unrelated_port = free_port()
        while unrelated_port in {host_port, backend_port}:
            unrelated_port = free_port()

        unrelated = self.spawn_unrelated_node(unrelated_port)
        (self.backend / "backend-port.txt").write_text(f"{backend_port}\n", encoding="utf-8")
        # Pre-existing legacy test-host/.env.local must be preserved verbatim.
        legacy_env = f"# legacy comment\nBROWSER_HOST_PORT={host_port}\nBROWSER_PORT={backend_port}\n"
        (self.test_host / ".env.local").write_text(legacy_env, encoding="utf-8", newline="\n")

        secrets_env = {
            "OPENAI_API_KEY": "secret-openai-live",
            "DATABASE_PASSWORD": "secret-db-live",
            "AGENT_BRIDGE_TOKEN": "secret-bridge-live",
            "NACOS_PASSWORD": "secret-nacos-live",
            "MCP_SERVICE_AUTH_VALUE": "secret-mcp-live",
        }
        start1 = self.run_dev("start", "--show-model-requests", env_overrides=secrets_env)
        self.assertEqual(start1.returncode, 0, (start1.stdout, start1.stderr))
        self.assertEqual((self.test_host / ".env.local").read_text(encoding="utf-8"), legacy_env)
        self.assertEqual(http_get_status(f"http://127.0.0.1:{host_port}/"), 200)
        self.assertEqual((self.test_host / "npm-calls.log").read_text(encoding="utf-8").splitlines(), ["ci"])
        self.assertIn("start local --show-model-requests", (self.backend / "backend-calls.log").read_text(encoding="utf-8-sig"))

        # Verify zero backend secrets reached vite or persisted state/logs.
        vite_dump = json.loads((self.test_host / "vite-env-dump.json").read_text(encoding="utf-8"))
        self.assertEqual(vite_dump["env"].get("BROWSER_HOST_PORT"), str(host_port))
        self.assertEqual(vite_dump["env"].get("BROWSER_PORT"), str(backend_port))
        self.assertEqual(vite_dump["env"].get("AGENT_PROXY_PREFIX"), "/api/agent")
        self.assertEqual(vite_dump["env"].get("AGENT_API_PREFIX"), "/api")
        self.assertIn("--host", vite_dump["argv"])
        self.assertIn("127.0.0.1", vite_dump["argv"])
        state_raw = self.state_file().read_text(encoding="utf-8")
        for secret_key, secret_val in secrets_env.items():
            self.assertNotIn(secret_key, vite_dump["env"])
            self.assertNotIn(secret_val, state_raw)
        first_pid = json.loads(state_raw)["processId"]

        # Status returns 0 when both ready.
        st = self.run_dev("status")
        self.assertEqual(st.returncode, 0, (st.stdout, st.stderr))
        self.assertIn(f"http://127.0.0.1:{host_port}", st.stdout)

        # Repeated start reuses managed backend and managed host without running start/npm ci again.
        backend_calls_before = (self.backend / "backend-calls.log").read_text(encoding="utf-8-sig").splitlines()
        start2 = self.run_dev("start", "local")
        self.assertEqual(start2.returncode, 0, (start2.stdout, start2.stderr))
        self.assertEqual(json.loads(self.state_file().read_text(encoding="utf-8"))["processId"], first_pid)
        self.assertEqual((self.test_host / "npm-calls.log").read_text(encoding="utf-8").splitlines(), ["ci"])
        new_backend_calls = (self.backend / "backend-calls.log").read_text(encoding="utf-8-sig").splitlines()[len(backend_calls_before):]
        self.assertNotIn("start local", new_backend_calls)
        self.assertIn("status", new_backend_calls)

        # Update refuses while managed test-host is running.
        upd = self.run_dev("update")
        self.assertEqual(upd.returncode, 1)

        # Config change blocks start and requires restart.
        new_host_port = free_port()
        while new_host_port in {host_port, backend_port, unrelated_port}:
            new_host_port = free_port()
        (self.test_host / ".env.local").write_text(
            f"BROWSER_HOST_PORT={new_host_port}\nBROWSER_PORT={backend_port}\nAGENT_API_PREFIX=/api\n",
            encoding="utf-8",
            newline="\n",
        )
        drift = self.run_dev("start")
        self.assertEqual(drift.returncode, 1)
        self.assertIn("restart", drift.stderr.lower())
        self.assertEqual(http_get_status(f"http://127.0.0.1:{host_port}/"), 200)

        # Restart applies new port and stops old host.
        restarted = self.run_dev("restart")
        self.assertEqual(restarted.returncode, 0, (restarted.stdout, restarted.stderr))
        self.assertEqual(http_get_status(f"http://127.0.0.1:{new_host_port}/"), 200)
        self.assertIsNone(http_get_status(f"http://127.0.0.1:{host_port}/"))

        # Safe stop stops managed host + backend, preserves unrelated node service.
        stopped = self.run_dev("stop")
        self.assertEqual(stopped.returncode, 0, (stopped.stdout, stopped.stderr))
        self.assertFalse(self.state_file().exists())
        self.assertIsNone(http_get_status(f"http://127.0.0.1:{new_host_port}/"))
        self.assertIsNone(unrelated.poll(), "Unrelated node process must not be terminated")
        self.assertEqual(http_get_status(f"http://127.0.0.1:{unrelated_port}/"), 200)

        # Status returns 3 when both stopped, and repeated stop is idempotent.
        st_stopped = self.run_dev("status")
        self.assertEqual(st_stopped.returncode, 3, (st_stopped.stdout, st_stopped.stderr))
        stop_again = self.run_dev("stop")
        self.assertEqual(stop_again.returncode, 0, (stop_again.stdout, stop_again.stderr))

    def test_auto_generate_tracks_observed_backend_port_and_git_guard(self):
        # Tracked test-host/.env.local or unignored rule blocks generation.
        (self.test_host / ".gitignore").write_text("", encoding="utf-8")
        (self.root / ".gitignore").write_text("", encoding="utf-8")
        res = self.run_dev("update")
        self.assertEqual(res.returncode, 1)
        self.assertIn("ignored", res.stderr.lower())
        self.assertFalse((self.test_host / ".env.local").exists())

        # Restore ignore rules and verify start auto-generates using observed backend port/prefix.
        shutil.copyfile(REPO_ROOT / ".gitignore", self.root / ".gitignore")
        shutil.copyfile(REPO_ROOT / "test-host" / ".gitignore", self.test_host / ".gitignore")
        host_port = free_port()
        backend_port = free_port()
        while backend_port == host_port or backend_port == 15001:
            backend_port = free_port()
        (self.backend / "backend-port.txt").write_text(f"{backend_port}\n", encoding="utf-8")
        (self.backend / "backend-prefix.txt").write_text("/api/v2\n", encoding="utf-8")
        # Override BROWSER_HOST_PORT via process env ONLY to avoid touching 15001 during test;
        # process env must NOT be written back into test-host/.env.local.
        res_start = self.run_dev("start", env_overrides={"BROWSER_HOST_PORT": str(host_port)})
        self.assertEqual(res_start.returncode, 0, (res_start.stdout, res_start.stderr))
        generated = (self.test_host / ".env.local").read_text(encoding="utf-8")
        self.assertIn("BROWSER_HOST_PORT=15001", generated)
        self.assertIn(f"BROWSER_PORT={backend_port}", generated)
        self.assertIn("AGENT_API_PREFIX=/api/v2", generated)
        self.assertEqual(http_get_status(f"http://127.0.0.1:{host_port}/"), 200)
        self.assertEqual(self.run_dev("stop").returncode, 0)

    def test_port_occupied_mismatch_stale_and_cross_platform_guards(self):
        occupied_port = free_port()
        unrelated = self.spawn_unrelated_node(occupied_port)
        backend_port = free_port()
        while backend_port == occupied_port:
            backend_port = free_port()
        (self.test_host / ".env.local").write_text(
            f"BROWSER_HOST_PORT={occupied_port}\nBROWSER_PORT={backend_port}\n",
            encoding="utf-8",
            newline="\n",
        )
        # Occupied port blocks start before touching backend or unrelated process.
        blocked = self.run_dev("start")
        self.assertEqual(blocked.returncode, 1)
        self.assertIn("occupied", blocked.stderr.lower())
        self.assertFalse((self.backend / "backend-running.txt").exists())
        self.assertIsNone(unrelated.poll())
        self.assertEqual(http_get_status(f"http://127.0.0.1:{occupied_port}/"), 200)

        # Identity mismatch in host.json must NEVER kill unrelated process or delete record.
        st_path = self.state_file()
        st_path.parent.mkdir(parents=True, exist_ok=True)
        bad_state = {
            "root": str(Path(os.path.abspath(str(self.root)))),
            "token": "a" * 32,
            "processId": unrelated.pid,
            "host": "127.0.0.1",
            "port": occupied_port,
            "backendPort": backend_port,
            "proxyPrefix": "/api/agent",
            "apiPrefix": "/api",
            "url": f"http://127.0.0.1:{occupied_port}",
            "proxyTarget": f"http://127.0.0.1:{backend_port}/api",
            "logPath": str(st_path.with_name("host.log")),
        }
        if WINDOWS:
            bad_state["created"] = "123456789"
            bad_state["executable"] = "C:\\nonexistent\\python.exe"
            bad_state["entrypoint"] = str(self.test_host / "node_modules" / "vite" / "bin" / "vite.js")
        else:
            bad_state["startTime"] = "999999999"
        st_path.write_text(json.dumps(bad_state), encoding="utf-8")

        st_mis = self.run_dev("status")
        self.assertEqual(st_mis.returncode, 1)
        self.assertIn("mismatch", st_mis.stderr.lower())
        self.assertTrue(st_path.exists())
        stop_mis = self.run_dev("stop")
        self.assertEqual(stop_mis.returncode, 1)
        self.assertIn("mismatch", stop_mis.stderr.lower())
        self.assertTrue(st_path.exists())
        self.assertIsNone(unrelated.poll())
        self.assertEqual(http_get_status(f"http://127.0.0.1:{occupied_port}/"), 200)

        # Stale record (definitely exited PID): status reports stale (keeps record), stop cleans it.
        exited = subprocess.Popen([sys.executable, "-c", "pass"])
        exited.wait(timeout=10)
        bad_state["processId"] = exited.pid
        st_path.write_text(json.dumps(bad_state), encoding="utf-8")
        st_stale = self.run_dev("status")
        self.assertEqual(st_stale.returncode, 1)
        self.assertIn("stale", st_stale.stderr.lower())
        self.assertTrue(st_path.exists())
        stop_stale = self.run_dev("stop")
        self.assertEqual(stop_stale.returncode, 0, (stop_stale.stdout, stop_stale.stderr))
        self.assertFalse(st_path.exists())

        # Cross-platform conflict record blocks status/start/stop.
        other = self.root / ".runtime" / "dev-host" / ("linux" if WINDOWS else "windows") / "host.json"
        other.parent.mkdir(parents=True, exist_ok=True)
        other.write_text("{}\n", encoding="utf-8")
        self.assertEqual(self.run_dev("status").returncode, 1)
        self.assertEqual(self.run_dev("stop").returncode, 1)
        self.assertTrue(other.exists())
        other.unlink()

    def test_preexisting_backend_reused_and_preserved_when_host_fails(self):
        occupied_port = free_port()
        unrelated = self.spawn_unrelated_node(occupied_port)
        backend_port = free_port()
        while backend_port == occupied_port:
            backend_port = free_port()
        # Simulate backend already started directly by user via backend/service.* start local.
        (self.backend / "backend-running.txt").write_text(f"local\n{backend_port}\n/api\n", encoding="utf-8")
        (self.test_host / ".env.local").write_text(
            f"BROWSER_HOST_PORT={occupied_port}\nBROWSER_PORT={backend_port}\n",
            encoding="utf-8",
            newline="\n",
        )
        failed = self.run_dev("start")
        self.assertEqual(failed.returncode, 1)
        self.assertTrue((self.backend / "backend-running.txt").exists(), "Pre-existing backend must not be stopped on failure")
        self.assertIsNone(unrelated.poll())

        # Free port succeeds by reusing pre-existing local backend without calling backend start again.
        host_port = free_port()
        while host_port in {occupied_port, backend_port}:
            host_port = free_port()
        (self.test_host / ".env.local").write_text(
            f"BROWSER_HOST_PORT={host_port}\nBROWSER_PORT={backend_port}\n",
            encoding="utf-8",
            newline="\n",
        )
        ok = self.run_dev("start")
        self.assertEqual(ok.returncode, 0, (ok.stdout, ok.stderr))
        calls = (self.backend / "backend-calls.log").read_text(encoding="utf-8-sig").splitlines()
        self.assertNotIn("start local", calls)
        self.assertIn("status", calls)
        self.assertEqual(http_get_status(f"http://127.0.0.1:{host_port}/"), 200)
        self.assertEqual(self.run_dev("stop").returncode, 0)

        # Running non-local backend must block start without stopping it.
        (self.backend / "backend-running.txt").write_text(f"test\n{backend_port}\n/api\n", encoding="utf-8")
        non_local = self.run_dev("start")
        self.assertEqual(non_local.returncode, 1)
        self.assertIn("test", non_local.stderr.lower())
        self.assertTrue((self.backend / "backend-running.txt").exists())

    def test_invalid_env_file_and_hardlink_rejected(self):
        for bad_content in (
            b"BROWSER_HOST_PORT=\n",
            b"BROWSER_HOST_PORT=15001\nBROWSER_PORT=15001\n",
            b"BROWSER_HOST_PORT=15001\nBROWSER_HOST_PORT=15002\n",
            b"AGENT_API_PREFIX=api/\n",
            b"\xef\xbb\xbfBROWSER_HOST_PORT=15001\n",
        ):
            (self.test_host / ".env.local").write_bytes(bad_content)
            r = self.run_dev("start")
            self.assertEqual(r.returncode, 1, (bad_content, r.stdout, r.stderr))
        (self.test_host / ".env.local").unlink()
        os.link(self.test_host / ".env.example", self.test_host / ".env.local")
        r = self.run_dev("start")
        self.assertEqual(r.returncode, 1)


if __name__ == "__main__":
    unittest.main()
