"""Standalone template root dev entrypoint for backend and test-host (Python 3.13 stdlib)."""
from __future__ import annotations

from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import signal
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from urllib.parse import urlsplit

if os.name == "nt":
    import msvcrt
else:
    import fcntl

REPO = Path(__file__).resolve().parents[1]
BACKEND, TEST_HOST, RT_ROOT = REPO / "backend", REPO / "test-host", REPO / ".runtime" / "dev-host"
RT = RT_ROOT / ("windows" if os.name == "nt" else "linux")
OTHER_RT = RT_ROOT / ("linux" if os.name == "nt" else "windows")
HOST = "127.0.0.1"
IS_WINDOWS = os.name == "nt"
PROC_ROOT = Path("/proc")
LINUX_STOP_WAIT_SECONDS = 5.0
PREFIX_RE = re.compile(r"^/[A-Za-z0-9_-]+(?:/[A-Za-z0-9_-]+)*$")
KEY_RE = re.compile(r"^[A-Z][A-Z0-9_]*$")
TOKEN_RE = re.compile(r"^[a-f0-9]{32}$")
READY_RE = re.compile(r"Service ready:\s+PID\s+([1-9][0-9]*),\s+([a-z]+),\s+(http://[^\s/?#@]+:[0-9]+(?:/[A-Za-z0-9_-]+)+/health)")
TASK_KEYS = ("FIRST_ADMIN_FILE", "FIRST_ADMIN_PASSWORD", "DATABASE_MIGRATION_CREDENTIAL_FILE", "AGENT_MIGRATION_INPUT")
BASE_ENV = {
    "SYSTEMROOT", "WINDIR", "COMSPEC", "OS", "PATH", "PATHEXT", "TEMP", "TMP", "TMPDIR", "USERPROFILE", "HOME",
    "HOMEDRIVE", "HOMEPATH", "APPDATA", "LOCALAPPDATA", "PROGRAMDATA", "PROGRAMFILES", "PROGRAMFILES(X86)",
    "COMMONPROGRAMFILES", "COMMONPROGRAMFILES(X86)", "SYSTEMDRIVE", "NUMBER_OF_PROCESSORS", "PROCESSOR_ARCHITECTURE",
    "PROCESSOR_IDENTIFIER", "USER", "LOGNAME", "SHELL", "LANG", "LC_ALL", "LC_CTYPE", "TERM",
    "XDG_CACHE_HOME", "XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_RUNTIME_DIR", "NODE_EXTRA_CA_CERTS", "SSL_CERT_FILE", "SSL_CERT_DIR",
}
NPM_ENV = {"HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY", "ALL_PROXY", "NPM_CONFIG_CACHE", "NPM_CONFIG_REGISTRY", "NPM_CONFIG_OFFLINE", "NPM_CONFIG_PREFER_OFFLINE"}
WIN_PROC_PS = (
    "$p=Get-CimInstance Win32_Process -Filter 'ProcessId={pid}' -ErrorAction SilentlyContinue; if(-not $p){{'null'; exit 0}}; "
    "if(-not $p.CreationDate -or -not $p.CommandLine){{ if(-not(Get-Process -Id {pid} -ErrorAction SilentlyContinue)){{'null'; exit 0}}; 'unavail'; exit 0 }}; "
    "@{{created=[string]$p.CreationDate.ToUniversalTime().Ticks; exe=$p.ExecutablePath; cmd=$p.CommandLine}} | ConvertTo-Json -Compress"
)


class DevError(Exception):
    def __init__(self, msg: str, code: int = 1) -> None:
        super().__init__(msg)
        self.code = code


def is_link(p: Path) -> bool:
    return p.is_symlink() or (hasattr(p, "is_junction") and p.is_junction())


def safe_path(path: Path, *, regular: bool = False) -> Path:
    root, target = Path(os.path.abspath(str(REPO))), Path(os.path.abspath(str(path)))
    if target != root and not target.is_relative_to(root):
        raise DevError("Path must remain inside the template repository.")
    cur = target
    while True:
        if is_link(cur):
            raise DevError(f"Refusing symbolic link or junction: {cur}")
        if cur == root or cur.parent == cur:
            break
        cur = cur.parent
    if regular and target.exists() and (not target.is_file() or target.stat().st_nlink != 1):
        raise DevError(f"Expected a regular non-linked file: {target}")
    return target


def parse_env(raw: bytes) -> dict[str, str]:
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise DevError("Invalid UTF-8 in test-host/.env.local.") from exc
    if text.startswith("\ufeff") or "\0" in text or "\r" in text.replace("\r\n", "\n"):
        raise DevError("Check encoding, BOM, NUL, or line endings in test-host/.env.local.")
    values: dict[str, str] = {}
    for idx, line in enumerate(text.replace("\r\n", "\n").split("\n"), 1):
        line = line.strip(" \t")
        if not line or line.startswith("#"):
            continue
        k, sep, v = line.partition("=")
        k, v = k.strip(" \t"), v.strip(" \t")
        if not sep or not KEY_RE.fullmatch(k) or k in values:
            raise DevError(f"Invalid or duplicate key in test-host/.env.local line {idx}.")
        if v.startswith(("'", '"')):
            if len(v) < 2 or v[-1] != v[0]:
                raise DevError(f"Unclosed quote in test-host/.env.local line {idx}.")
            v = v[1:-1]
        values[k] = v
    return values


def resolve_cfg(stored: dict[str, str] | None) -> dict:
    data = stored or {}
    defaults = (("BROWSER_HOST_PORT", "15001"), ("BROWSER_PORT", "15002"), ("AGENT_PROXY_PREFIX", "/api/agent"), ("AGENT_API_PREFIX", "/api"))
    vals = {k: (os.environ[k] if k in os.environ else data.get(k, d)).strip(" \t") for k, d in defaults}
    for k in ("BROWSER_HOST_PORT", "BROWSER_PORT"):
        if not re.fullmatch(r"[1-9][0-9]*", vals[k]) or not (1 <= int(vals[k]) <= 65535):
            raise DevError(f"{k} must be an integer between 1 and 65535.")
    hp, bp = int(vals["BROWSER_HOST_PORT"]), int(vals["BROWSER_PORT"])
    if hp == bp:
        raise DevError(f"BROWSER_HOST_PORT and BROWSER_PORT cannot both be {hp}.")
    for k in ("AGENT_PROXY_PREFIX", "AGENT_API_PREFIX"):
        if not PREFIX_RE.fullmatch(vals[k]):
            raise DevError(f"{k} must start with '/' without a trailing slash.")
    proxy, api = vals["AGENT_PROXY_PREFIX"], vals["AGENT_API_PREFIX"]
    return {"port": hp, "backendPort": bp, "proxyPrefix": proxy, "apiPrefix": api, "url": f"http://{HOST}:{hp}", "proxyTarget": f"http://{HOST}:{bp}{api}"}


def read_host_env() -> dict[str, str] | None:
    p = safe_path(TEST_HOST / ".env.local")
    return parse_env(safe_path(p, regular=True).read_bytes()) if (p.exists() or is_link(p)) else None


def ensure_host_env(backend: dict | None = None) -> dict:
    p = safe_path(TEST_HOST / ".env.local")
    if p.exists() or is_link(p):
        return resolve_cfg(read_host_env())
    rel = "test-host/.env.local"
    try:
        top = subprocess.run(["git", "rev-parse", "--show-toplevel"], cwd=REPO, capture_output=True, check=False)
        tr = subprocess.run(["git", "ls-files", "-z", "--", rel], cwd=REPO, capture_output=True, check=False)
        ig = subprocess.run(["git", "check-ignore", "--", rel], cwd=REPO, capture_output=True, check=False)
    except OSError as exc:
        raise DevError("git is unavailable; check Git installation before generating test-host/.env.local.") from exc
    if top.returncode != 0:
        raise DevError("Run inside the template Git repository before generating test-host/.env.local.")
    if tr.returncode != 0 or tr.stdout:
        raise DevError("test-host/.env.local is tracked by Git; untrack it before continuing.")
    if ig.returncode not in (0, 1) or rel not in {s.strip().replace("\\", "/") for s in ig.stdout.decode("utf-8", "replace").splitlines()}:
        raise DevError("test-host/.env.local is not ignored by Git; check .gitignore rules.")
    bp = backend["port"] if (backend and backend["state"] == "ready" and backend.get("host") in {HOST, "localhost"} and backend.get("port") not in (None, 15001)) else 15002
    api = backend["apiPrefix"] if (backend and backend["state"] == "ready" and backend.get("apiPrefix") and PREFIX_RE.fullmatch(backend["apiPrefix"])) else "/api"
    data = f"# 测试宿主本机联调配置（缺省自动生成，保留手工修改；后端凭据留在 backend/.env.local）。\nBROWSER_HOST_PORT=15001\nBROWSER_PORT={bp}\nAGENT_PROXY_PREFIX=/api/agent\nAGENT_API_PREFIX={api}\n".encode("utf-8")
    try:
        with os.fdopen(os.open(str(p), os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600), "wb") as f:
            f.write(data)
    except FileExistsError:
        return resolve_cfg(read_host_env())
    print(f"Generated test-host/.env.local (127.0.0.1:15001 -> 127.0.0.1:{bp}{api}).")
    return resolve_cfg(parse_env(data))


def safe_env(*, for_npm: bool, cfg: dict | None = None, extra: dict[str, str] | None = None) -> dict[str, str]:
    allowed = BASE_ENV | (NPM_ENV if for_npm else set())
    env = {k: v for k, v in os.environ.items() if k.upper() in allowed}
    if not for_npm:
        env["NO_PROXY"] = env["no_proxy"] = "127.0.0.1,localhost"
    if cfg:
        env.update(BROWSER_HOST_PORT=str(cfg["port"]), BROWSER_PORT=str(cfg["backendPort"]), AGENT_PROXY_PREFIX=cfg["proxyPrefix"], AGENT_API_PREFIX=cfg["apiPrefix"])
    if extra:
        env.update(extra)
    return env


def tool(name: str, env: dict[str, str] | None = None) -> str:
    found = shutil.which(name, path=env.get("PATH") if env else os.environ.get("PATH"))
    if not found:
        raise DevError(f"Required tool is missing: {name}.")
    return found


def run_backend(args: list[str], *, capture: bool = False) -> subprocess.CompletedProcess[str]:
    script = safe_path(BACKEND / ("service.ps1" if os.name == "nt" else "service.sh"))
    if not script.is_file():
        raise DevError(f"Missing backend entrypoint: {script}")
    if os.name == "nt":
        ps = shutil.which("powershell.exe") or shutil.which("pwsh.exe") or tool("powershell.exe")
        cmd = [ps, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script), *args]
    else:
        cmd = [tool("bash"), str(script), *args]
    env = os.environ.copy()
    if os.name == "nt":
        env.pop("PSModulePath", None)
    return subprocess.run(cmd, cwd=BACKEND, env=env, capture_output=capture, text=True, encoding="utf-8", errors="replace", check=False)


def backend_status() -> dict:
    res = run_backend(["status"], capture=True)
    text = "\n".join(s.strip() for s in (res.stdout, res.stderr) if s and s.strip())
    summary = text.splitlines()[-1] if text else f"exit {res.returncode}"
    if res.returncode == 3:
        return {"state": "stopped", "summary": summary}
    if res.returncode == 0:
        m = READY_RE.search(text)
        if m:
            u = urlsplit(m.group(3))
            return {"state": "ready", "summary": m.group(0), "env": m.group(2), "host": u.hostname, "port": u.port, "apiPrefix": u.path.removesuffix("/health")}
        return {"state": "ready", "summary": summary}
    return {"state": "error", "summary": summary}


def atomic_write(path: Path, text: str) -> None:
    target = safe_path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = safe_path(target.with_name(f".{target.name}.{secrets.token_hex(6)}.tmp"))
    try:
        with os.fdopen(os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600), "wb") as f:
            f.write(text.encode("utf-8"))
        os.replace(tmp, target)
    finally:
        tmp.unlink(missing_ok=True)


def ensure_deps(*, strict_stamp: bool) -> bool:
    lock = safe_path(TEST_HOST / "package-lock.json", regular=True)
    if not lock.is_file():
        raise DevError("Missing test-host/package-lock.json.")
    digest = hashlib.sha256(lock.read_bytes()).hexdigest()
    stamp = safe_path(RT_ROOT / "npm-lock.sha256", regular=True)
    recorded = stamp.read_text(encoding="utf-8").strip() if stamp.exists() else None
    nm, vite = safe_path(TEST_HOST / "node_modules"), TEST_HOST / "node_modules" / "vite" / "bin" / "vite.js"
    if nm.is_dir() and not is_link(vite) and vite.is_file() and (recorded == digest or (not strict_stamp and recorded is None)):
        return False
    env = safe_env(for_npm=True)
    print("Installing test-host dependencies with npm ci...")
    res = subprocess.run([tool("npm", env), "ci"], cwd=TEST_HOST, env=env, check=False)
    if res.returncode != 0 or not safe_path(vite).is_file():
        raise DevError(f"test-host npm ci failed (exit {res.returncode}).")
    atomic_write(stamp, digest + "\n")
    return True


def check_port_free(port: int) -> None:
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE if os.name == "nt" else socket.SO_REUSEADDR, 1)
            s.bind((HOST, port))
            s.listen(1)
    except OSError as exc:
        raise DevError(f"Configured test-host port {HOST}:{port} is occupied; no process was changed. ({exc})") from None


def http_ready(url: str) -> bool:
    class NoRedir(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *args):
            return None
    try:
        with urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedir()).open(urllib.request.Request(url), timeout=1.5) as r:
            return r.status == 200
    except (urllib.error.URLError, OSError, TimeoutError):
        return False


@contextmanager
def control_lock():
    safe_path(RT).mkdir(parents=True, exist_ok=True)
    fd = os.open(str(safe_path(RT / "control.lock", regular=True)), os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0), 0o600)
    try:
        try:
            if os.name == "nt":
                os.lseek(fd, 0, os.SEEK_SET)
                msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            else:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise DevError("Another template dev operation is in progress.") from None
        yield
    finally:
        if os.name == "nt":
            try:
                os.lseek(fd, 0, os.SEEK_SET)
                msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
            except OSError:
                pass
        os.close(fd)


def read_state() -> dict | None:
    if OTHER_RT.exists() and any((OTHER_RT / n).exists() or is_link(OTHER_RT / n) for n in ("host.json", "host.next.json")):
        safe_path(OTHER_RT)
        raise DevError("Another platform test-host record exists; stop it using its original entrypoint first.")
    p = safe_path(RT / "host.json")
    if not p.exists() and not is_link(p):
        return None
    try:
        d = json.loads(safe_path(p, regular=True).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise DevError("Invalid test-host identity record; no process was changed.") from exc
    ok = (
        isinstance(d, dict) and d.get("root") == str(Path(os.path.abspath(str(REPO))))
        and isinstance(d.get("token"), str) and bool(TOKEN_RE.fullmatch(d["token"]))
        and type(d.get("processId")) is int and d["processId"] > 0 and d.get("host") == HOST
        and type(d.get("port")) is int and 1 <= d["port"] <= 65535 and type(d.get("backendPort")) is int and 1 <= d["backendPort"] <= 65535
        and isinstance(d.get("proxyPrefix"), str) and isinstance(d.get("apiPrefix"), str)
        and ((isinstance(d.get("created"), str) and bool(re.fullmatch(r"[0-9]+", d["created"])) and isinstance(d.get("executable"), str) and isinstance(d.get("entrypoint"), str))
             if IS_WINDOWS else (isinstance(d.get("startTime"), str) and bool(re.fullmatch(r"[0-9]+", d["startTime"]))))
    )
    if not ok:
        raise DevError("Invalid test-host identity record; no process was changed.")
    return d


def _win_proc(pid: int) -> dict | None:
    ps = shutil.which("powershell.exe") or shutil.which("pwsh.exe") or tool("powershell.exe")
    res = subprocess.run([ps, "-NoProfile", "-Command", WIN_PROC_PS.format(pid=pid)], capture_output=True, text=True, encoding="utf-8", errors="replace", check=False)
    raw = res.stdout.strip()
    if res.returncode != 0 or raw == "unavail":
        raise DevError("Unable to verify Windows process identity; no process was changed.")
    return None if not raw or raw == "null" else json.loads(raw)


def _linux_stat(pid: int) -> tuple[str, int, int, str] | None:
    try:
        t = (PROC_ROOT / str(pid) / "stat").read_text(encoding="utf-8", errors="replace")
    except (FileNotFoundError, ProcessLookupError):
        return None
    except OSError as exc:
        raise DevError("Unable to inspect process state; no process was changed.") from exc
    rparen = t.rfind(")")
    if rparen < 0:
        raise DevError("Invalid /proc stat format; no process was changed.")
    f = t[rparen + 2 :].split()
    if len(f) <= 19:
        raise DevError("Invalid /proc stat fields; no process was changed.")
    try:
        return (f[0], int(f[2]), int(f[3]), f[19])
    except ValueError as exc:
        raise DevError("Invalid /proc stat fields; no process was changed.") from exc


def _linux_member_owned(pid: int, info: tuple[str, int, int, str], st: dict, *, is_leader: bool) -> bool | None:
    _, pgrp, session, start_str = info
    pgid = st["processId"]
    if pgrp != pgid or session != pgid:
        return False
    expected_start = int(st["startTime"])
    actual_start = int(start_str)
    if (actual_start != expected_start) if is_leader else (actual_start < expected_start):
        return False
    try:
        entries = set((PROC_ROOT / str(pid) / "environ").read_bytes().split(b"\0"))
    except (FileNotFoundError, ProcessLookupError):
        return None if not (PROC_ROOT / str(pid) / "stat").exists() else False
    except OSError:
        return False
    return (
        f"AGENT_TEMPLATE_DEV_HOST_ROOT={st['root']}".encode() in entries
        and f"AGENT_TEMPLATE_DEV_HOST_TOKEN={st['token']}".encode() in entries
    )


def _linux_scan_group(st: dict) -> tuple[bool, list[int], list[int]]:
    pgid = st["processId"]
    expected_start = int(st["startTime"])
    leader_alive = False
    live_members: list[int] = []
    verified_zombies: list[int] = []

    leader = _linux_stat(pgid)
    if leader is not None:
        if leader[0] == "Z":
            if leader[1] != pgid or leader[2] != pgid or int(leader[3]) != expected_start:
                raise DevError("Process identity mismatch; no process was changed.")
            verified_zombies.append(pgid)
        else:
            owned = _linux_member_owned(pgid, leader, st, is_leader=True)
            if owned is False:
                raise DevError("Process identity mismatch; no process was changed.")
            if owned is True:
                leader_alive = True
                live_members.append(pgid)

    try:
        proc_entries = list(PROC_ROOT.iterdir())
    except OSError as exc:
        raise DevError("Unable to scan /proc for process group verification; record retained.") from exc

    for entry in proc_entries:
        if not entry.name.isdigit():
            continue
        mpid = int(entry.name)
        if mpid == pgid:
            continue
        try:
            raw_stat = (entry / "stat").read_text(encoding="utf-8", errors="replace")
        except (FileNotFoundError, ProcessLookupError, PermissionError, OSError):
            continue
        rparen = raw_stat.rfind(")")
        if rparen < 0:
            continue
        f = raw_stat[rparen + 2 :].split()
        if len(f) <= 19:
            continue
        try:
            info = (f[0], int(f[2]), int(f[3]), f[19])
        except ValueError:
            continue
        if info[1] != pgid:
            continue
        if info[0] == "Z":
            if info[2] != pgid or int(info[3]) < expected_start:
                raise DevError("Process identity mismatch in process group; record retained and no process was changed.")
            verified_zombies.append(mpid)
            continue
        owned = _linux_member_owned(mpid, info, st, is_leader=False)
        if owned is False:
            raise DevError("Process identity mismatch in process group; record retained and no process was changed.")
        if owned is True:
            live_members.append(mpid)

    return leader_alive, live_members, verified_zombies


def _linux_group_state(st: dict) -> tuple[str, list[int]]:
    pgid = st["processId"]
    leader_alive, live_members, verified_zombies = _linux_scan_group(st)
    if live_members:
        return ("alive" if leader_alive else "residual"), live_members
    try:
        os.kill(-pgid, 0)
    except ProcessLookupError:
        return "dead", []
    except PermissionError as exc:
        raise DevError("Process identity mismatch; no process was changed.") from exc
    if verified_zombies:
        return "dead", []
    leader_alive, live_members, verified_zombies = _linux_scan_group(st)
    if live_members:
        return ("alive" if leader_alive else "residual"), live_members
    try:
        os.kill(-pgid, 0)
    except ProcessLookupError:
        return "dead", []
    except PermissionError as exc:
        raise DevError("Process identity mismatch; no process was changed.") from exc
    if verified_zombies:
        return "dead", []
    raise DevError("Unable to confirm residual process group ownership; record retained and no process was changed.")


def check_process(st: dict) -> str:
    if IS_WINDOWS:
        info = _win_proc(st["processId"])
        if info is None:
            return "dead"
        exe_ok = os.path.normcase(os.path.normpath(info.get("exe") or "")) == os.path.normcase(os.path.normpath(st["executable"]))
        cmd = info.get("cmd") or ""
        if str(info.get("created")) != st["created"] or not exe_ok or st["entrypoint"].lower() not in cmd.lower() or not re.search(rf"(?:^|\s)--port\s+{st['port']}(?:\s|$)", cmd):
            raise DevError("Process identity mismatch; no process was changed.")
        return "alive"
    return _linux_group_state(st)[0]


def stop_host() -> None:
    st = read_state()
    if st is None:
        print("test-host: stopped.")
        return
    status, pid = check_process(st), st["processId"]
    if IS_WINDOWS:
        if status == "alive":
            tk = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "taskkill.exe"
            subprocess.run([str(tk) if tk.is_file() else "taskkill.exe", "/PID", str(pid), "/T", "/F"], capture_output=True, check=False)
            end = time.monotonic() + 10.0
            while check_process(st) == "alive" and time.monotonic() < end:
                time.sleep(0.15)
            if check_process(st) == "alive":
                raise DevError("test-host stop timed out; identity record and logs retained.")
    elif status in {"alive", "residual"}:
        for sig in (signal.SIGTERM, signal.SIGKILL):
            state_now, _ = _linux_group_state(st)
            if state_now == "dead":
                break
            try:
                os.killpg(pid, sig)
            except ProcessLookupError:
                break
            except PermissionError as exc:
                raise DevError("Process identity mismatch; no process was changed.") from exc
            end = time.monotonic() + LINUX_STOP_WAIT_SECONDS
            while time.monotonic() < end:
                if _linux_group_state(st)[0] == "dead":
                    break
                time.sleep(0.1)
        if _linux_group_state(st)[0] != "dead":
            raise DevError("test-host process group still exists after stop timeout; record retained.")
    safe_path(RT / "host.json").unlink(missing_ok=True)
    print("test-host: removed stale process record; logs retained." if status == "dead" else "test-host: stopped; logs retained.")


def start_or_reuse_host(cfg: dict, backend: dict) -> None:
    st = read_state()
    if st is not None:
        if check_process(st) != "alive":
            raise DevError("Stale or residual test-host process record exists. Run stop first.")
        if any(st[k] != cfg[k] for k in ("port", "backendPort", "proxyPrefix", "apiPrefix")):
            raise DevError("test-host configuration changed. Use restart to apply new port or proxy prefix.")
        if not http_ready(st["url"] + "/"):
            raise DevError(f"test-host is running (PID {st['processId']}) but not ready at {st['url']}.")
        print(f"test-host ready (reused): PID {st['processId']}, {st['url']} -> {st['proxyTarget']}")
    else:
        ensure_deps(strict_stamp=False)
        vite_js, env = safe_path(TEST_HOST / "node_modules" / "vite" / "bin" / "vite.js"), safe_env(for_npm=False, cfg=cfg)
        node_exe = tool("node", env)
        check_port_free(cfg["port"])
        safe_path(RT).mkdir(parents=True, exist_ok=True)
        host_log = safe_path(RT / "host.log", regular=True)
        offset = host_log.stat().st_size if host_log.exists() else 0
        token, root_str = secrets.token_hex(16), str(Path(os.path.abspath(str(REPO))))
        if os.name != "nt":
            env.update(AGENT_TEMPLATE_DEV_HOST_ROOT=root_str, AGENT_TEMPLATE_DEV_HOST_TOKEN=token)
        kw = dict(cwd=str(TEST_HOST), stdin=subprocess.DEVNULL, stderr=subprocess.STDOUT, close_fds=True, env=env)
        kw["creationflags" if os.name == "nt" else "start_new_session"] = (0x08000000 | 0x00000200) if os.name == "nt" else True
        with host_log.open("ab") as s:
            proc = subprocess.Popen([node_exe, str(vite_js), "--host", HOST, "--port", str(cfg["port"]), "--strictPort"], stdout=s, **kw)
        if os.name == "nt":
            info = _win_proc(proc.pid)
            if info is None:
                raise DevError(f"test-host exited during startup. Inspect {host_log}.")
            os_fields = {"created": info["created"], "executable": info["exe"], "entrypoint": str(vite_js)}
        else:
            li = _linux_stat(proc.pid)
            if li is None or li[0] == "Z":
                proc.poll()
                raise DevError(f"test-host exited during startup. Inspect {host_log}.")
            os_fields = {"startTime": li[3]}
        rec = {"root": root_str, "token": token, "processId": proc.pid, "host": HOST, **cfg, "logPath": str(host_log), **os_fields}
        sf = safe_path(RT / "host.json")
        atomic_write(sf, json.dumps(rec, indent=2) + "\n")
        end = time.monotonic() + 60.0
        while time.monotonic() < end:
            if proc.poll() is not None:
                sf.unlink(missing_ok=True)
                with host_log.open("rb") as f:
                    f.seek(offset)
                    delta = f.read().decode("utf-8", "replace").strip()
                if delta:
                    print(delta, file=sys.stderr)
                raise DevError(f"test-host exited during startup. Inspect {host_log}.")
            if http_ready(cfg["url"] + "/"):
                print(f"test-host ready: PID {proc.pid}, {cfg['url']} -> {cfg['proxyTarget']}\ntest-host log: {host_log}")
                break
            time.sleep(0.2)
        else:
            raise DevError(f"test-host readiness timed out at {cfg['url']}. Run stop to clean up. Log: {host_log}")
    for key, b_key, label in (("backendPort", "port", "BROWSER_PORT"), ("apiPrefix", "apiPrefix", "AGENT_API_PREFIX")):
        if backend["state"] == "ready" and backend.get(b_key) not in (None, cfg[key]):
            print(f"Warning: test-host {label}={cfg[key]} differs from backend {b_key} {backend[b_key]}.", file=sys.stderr)


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if not args:
        print(f"Usage: {r'.\dev.ps1' if os.name == 'nt' else 'bash dev.sh'} <update|start|restart|status|stop> [local] [--show-model-requests]")
        return 0
    action, rest, show_model = args[0], args[1:], False
    if (action in {"status", "stop"} and rest) or (action == "update" and rest not in ([], ["local"])) or action not in {"status", "stop", "update", "start", "restart"}:
        raise DevError("Invalid arguments.", 2)
    if action in {"start", "restart"}:
        if rest and rest[0] == "local":
            rest = rest[1:]
        show_model = rest == ["--show-model-requests"]
        if rest and not show_model:
            raise DevError("Invalid arguments.", 2)
    if sys.version_info[:2] != (3, 13) or (os.name != "nt" and sys.platform != "linux"):
        raise DevError("Template dev entrypoint requires Python 3.13.x on Windows or Linux.")
    if any((p / "project-manifest.json").exists() for p in (REPO, REPO.parent)) or not (safe_path(BACKEND / "template.json").is_file() and safe_path(TEST_HOST / "package.json").is_file()):
        raise DevError("Only the standalone agent-service-template repository root supports this entrypoint.")
    if action in {"update", "start", "restart"}:
        if any(k in os.environ for k in TASK_KEYS):
            raise DevError("Remove task inputs before local update or startup.", 1)
        if "APP_ENV_FILE" in os.environ or ("APP_ENV" in os.environ and os.environ["APP_ENV"] != "local"):
            raise DevError("Only local development without APP_ENV_FILE is supported.", 2)
    if action == "status":
        backend = backend_status()
        print(f"backend: {backend['summary']}")
        kind, msg = "stopped", "not running"
        try:
            st = read_state()
            if st is not None:
                proc_state = check_process(st)
                if proc_state == "dead":
                    kind, msg = "error", "stale process record; run stop"
                elif proc_state == "residual":
                    kind, msg = "error", "residual child process in group; run stop"
                elif http_ready(st["url"] + "/"):
                    kind, msg = "ready", f"ready: PID {st['processId']}, {st['url']} -> {st['proxyTarget']}"
                else:
                    kind, msg = "error", f"running (PID {st['processId']}) but not ready at {st['url']}"
        except DevError as exc:
            kind, msg = "error", str(exc)
        print(f"test-host: {msg}", file=sys.stderr if kind == "error" else sys.stdout)
        return 0 if (backend["state"] == "ready" and kind == "ready") else (3 if backend["state"] == "stopped" and kind == "stopped" else 1)

    with control_lock():
        if action == "stop":
            err = None
            try:
                stop_host()
            except DevError as exc:
                err = str(exc)
                print(f"test-host: {err}", file=sys.stderr)
            res = run_backend(["stop"])
            return 1 if err else res.returncode
        if action == "update":
            if read_state() is not None:
                raise DevError("test-host is running or stale. Run stop before update.")
            ensure_host_env()
            res = run_backend(["update", "local"])
            if res.returncode != 0:
                return res.returncode
            if not ensure_deps(strict_stamp=True):
                print("test-host dependencies already match package-lock.json.")
            print("Local template environment and dependencies updated. Services were not started.")
            return 0
        st, pre_env = read_state(), read_host_env()
        pre_cfg = resolve_cfg(pre_env)
        if action == "start":
            if st is not None:
                if check_process(st) != "alive":
                    raise DevError("Stale or residual test-host process record exists. Run stop first.")
                if any(st[k] != pre_cfg[k] for k in ("port", "backendPort", "proxyPrefix", "apiPrefix")):
                    raise DevError("test-host configuration changed. Use restart to apply new port or proxy prefix.")
            else:
                check_port_free(pre_cfg["port"])
            backend = backend_status()
            if backend["state"] == "ready":
                if backend.get("env") not in (None, "local"):
                    raise DevError(f"Backend is running in '{backend['env']}' environment; stop or restart it first.")
                print(f"backend ready (reused): {backend['summary']}")
            elif backend["state"] == "error":
                raise DevError(f"Backend is not healthy: {backend['summary']}")
            else:
                res = run_backend(["start", "local"] + (["--show-model-requests"] if show_model else []))
                if res.returncode != 0:
                    return res.returncode
                backend = backend_status()
            start_or_reuse_host(ensure_host_env(backend), backend)
            return 0
        if st is not None:
            check_process(st)
        if pre_env is not None and (st is None or pre_cfg["port"] != st["port"]):
            check_port_free(pre_cfg["port"])
        res = run_backend(["restart", "local"] + (["--show-model-requests"] if show_model else []))
        if res.returncode != 0:
            return res.returncode
        backend = backend_status()
        cfg = ensure_host_env(backend)
        if st is not None:
            stop_host()
        start_or_reuse_host(cfg, backend)
        return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except DevError as error:
        print(str(error), file=sys.stderr)
        sys.exit(error.code)
    except KeyboardInterrupt:
        print("Interrupted.", file=sys.stderr)
        sys.exit(130)
