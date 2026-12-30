"""Targeted Linux process-group ownership & residual stop tests for scripts/template_dev.py.

Runs real Linux /proc + process-group tests on Linux/WSL, and isolated simulated /proc tests on Windows/Linux.
"""
from __future__ import annotations

from importlib.util import module_from_spec, spec_from_file_location
import json
import os
from pathlib import Path
import secrets
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPT_PATH = REPO_ROOT / "scripts" / "template_dev.py"


def load_module():
    spec = spec_from_file_location("template_dev_under_test", SCRIPT_PATH)
    mod = module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def make_stat(pid: int, state: str, pgrp: int, session: int, start_time: str) -> str:
    # Fields: pid (comm) state ppid pgrp session tty_nr tpgid flags minflt cminflt majflt cmajflt
    #         utime stime cutime cstime priority nice num_threads itrealvalue starttime
    rest = [state, "1", str(pgrp), str(session)] + ["0"] * 15 + [str(start_time)]
    return f"{pid} (node) " + " ".join(rest) + "\n"


def write_fake_proc(proc_root: Path, pid: int, *, state: str, pgrp: int, session: int, start_time: str, env: dict[str, str] | None):
    d = proc_root / str(pid)
    d.mkdir(parents=True, exist_ok=True)
    (d / "stat").write_text(make_stat(pid, state, pgrp, session, start_time), encoding="utf-8")
    if env is not None:
        raw = b"\0".join(f"{k}={v}".encode("utf-8") for k, v in env.items()) + b"\0"
        (d / "environ").write_bytes(raw)


class SimulatedLinuxGroupStopTests(unittest.TestCase):
    """Deterministic cross-platform tests exercising Linux group verification and SIGTERM->SIGKILL residual cleanup."""

    def setUp(self):
        self.mod = load_module()
        self.tmp = tempfile.TemporaryDirectory(prefix="sim-linux-stop-")
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name) / "repo"
        self.rt = self.root / ".runtime" / "dev-host" / "linux"
        self.other_rt = self.root / ".runtime" / "dev-host" / "windows"
        self.proc_root = Path(self.tmp.name) / "fake_proc"
        self.rt.mkdir(parents=True)
        self.proc_root.mkdir(parents=True)
        self.token = secrets.token_hex(16)
        self.leader_pid = 4100
        self.child_pid = 4101
        self.start_time = "5000"
        self.owned_env = {
            "AGENT_TEMPLATE_DEV_HOST_ROOT": str(Path(os.path.abspath(str(self.root)))),
            "AGENT_TEMPLATE_DEV_HOST_TOKEN": self.token,
        }
        self.state_file = self.rt / "host.json"
        self.state = {
            "root": str(Path(os.path.abspath(str(self.root)))),
            "token": self.token,
            "processId": self.leader_pid,
            "startTime": self.start_time,
            "host": "127.0.0.1",
            "port": 15001,
            "backendPort": 15002,
            "proxyPrefix": "/api/agent",
            "apiPrefix": "/api",
            "url": "http://127.0.0.1:15001",
            "proxyTarget": "http://127.0.0.1:15002/api",
            "logPath": str(self.rt / "host.log"),
        }
        self.state_file.write_text(json.dumps(self.state), encoding="utf-8")

        self.patches = [
            patch.object(self.mod, "REPO", self.root),
            patch.object(self.mod, "RT", self.rt),
            patch.object(self.mod, "OTHER_RT", self.other_rt),
            patch.object(self.mod, "PROC_ROOT", self.proc_root),
            patch.object(self.mod, "LINUX_STOP_WAIT_SECONDS", 0.05),
            patch.object(self.mod, "IS_WINDOWS", False),
            patch.object(self.mod.signal, "SIGKILL", 9, create=True),
        ]
        for p in self.patches:
            p.start()
            self.addCleanup(p.stop)

    def _remove_proc(self, pid: int):
        d = self.proc_root / str(pid)
        if d.exists():
            for f in d.iterdir():
                f.unlink()
            d.rmdir()

    def test_leader_exits_on_sigterm_residual_child_killed_on_sigkill(self):
        write_fake_proc(self.proc_root, self.leader_pid, state="S", pgrp=self.leader_pid, session=self.leader_pid, start_time=self.start_time, env=self.owned_env)
        write_fake_proc(self.proc_root, self.child_pid, state="S", pgrp=self.leader_pid, session=self.leader_pid, start_time="5010", env=self.owned_env)
        signals_sent: list[tuple[int, int]] = []

        def fake_killpg(pgid, sig):
            signals_sent.append((pgid, sig))
            if sig == signal.SIGTERM:
                # Leader exits on SIGTERM, child ignores SIGTERM and stays alive in same PGID.
                self._remove_proc(self.leader_pid)
            elif sig == self.mod.signal.SIGKILL:
                self._remove_proc(self.child_pid)

        def fake_kill(target, sig):
            assert target == -self.leader_pid and sig == 0
            if (self.proc_root / str(self.leader_pid)).exists() or (self.proc_root / str(self.child_pid)).exists():
                return
            raise ProcessLookupError()

        with patch.object(self.mod.os, "killpg", side_effect=fake_killpg, create=True), \
             patch.object(self.mod.os, "kill", side_effect=fake_kill):
            self.mod.stop_host()

        self.assertEqual(signals_sent, [(self.leader_pid, signal.SIGTERM), (self.leader_pid, self.mod.signal.SIGKILL)])
        self.assertFalse(self.state_file.exists())

    def test_preexisting_dead_leader_with_owned_residual_child_is_stopped(self):
        write_fake_proc(self.proc_root, self.child_pid, state="S", pgrp=self.leader_pid, session=self.leader_pid, start_time="5020", env=self.owned_env)
        signals_sent: list[tuple[int, int]] = []

        def fake_killpg(pgid, sig):
            signals_sent.append((pgid, sig))
            if sig == self.mod.signal.SIGKILL:
                self._remove_proc(self.child_pid)

        def fake_kill(target, sig):
            if (self.proc_root / str(self.child_pid)).exists():
                return
            raise ProcessLookupError()

        with patch.object(self.mod.os, "killpg", side_effect=fake_killpg, create=True), \
             patch.object(self.mod.os, "kill", side_effect=fake_kill):
            self.assertEqual(self.mod.check_process(self.state), "residual")
            self.mod.stop_host()

        self.assertEqual(signals_sent, [(self.leader_pid, signal.SIGTERM), (self.leader_pid, self.mod.signal.SIGKILL)])
        self.assertFalse(self.state_file.exists())

    def test_replaced_leader_pid_refuses_signal_and_retains_record(self):
        # Unrelated process reused leader_pid (wrong startTime and missing token).
        write_fake_proc(self.proc_root, self.leader_pid, state="S", pgrp=self.leader_pid, session=self.leader_pid, start_time="9999", env={"USER": "other"})
        signals_sent: list[tuple[int, int]] = []

        with patch.object(self.mod.os, "killpg", side_effect=lambda *a: signals_sent.append(a), create=True), \
             patch.object(self.mod.os, "kill", return_value=None):
            with self.assertRaisesRegex(self.mod.DevError, "mismatch"):
                self.mod.stop_host()

        self.assertEqual(signals_sent, [])
        self.assertTrue(self.state_file.exists())

    def test_unverified_residual_member_blocks_sigkill_and_retains_record(self):
        write_fake_proc(self.proc_root, self.leader_pid, state="S", pgrp=self.leader_pid, session=self.leader_pid, start_time=self.start_time, env=self.owned_env)
        write_fake_proc(self.proc_root, self.child_pid, state="S", pgrp=self.leader_pid, session=self.leader_pid, start_time="5010", env=self.owned_env)
        signals_sent: list[tuple[int, int]] = []

        def fake_killpg(pgid, sig):
            signals_sent.append((pgid, sig))
            if sig == signal.SIGTERM:
                # Leader exits; residual member has wrong/unverified token.
                self._remove_proc(self.leader_pid)
                write_fake_proc(self.proc_root, self.child_pid, state="S", pgrp=self.leader_pid, session=self.leader_pid, start_time="5010", env={"AGENT_TEMPLATE_DEV_HOST_TOKEN": "wrong"})

        with patch.object(self.mod.os, "killpg", side_effect=fake_killpg, create=True), \
             patch.object(self.mod.os, "kill", return_value=None):
            with self.assertRaisesRegex(self.mod.DevError, "mismatch"):
                self.mod.stop_host()

        self.assertEqual(signals_sent, [(self.leader_pid, signal.SIGTERM)])
        self.assertTrue(self.state_file.exists())

    def test_hidden_group_member_when_kill0_succeeds_refuses_and_retains_record(self):
        # /proc shows nothing for PGID, yet os.kill(-pgid, 0) reports group exists.
        signals_sent: list[tuple[int, int]] = []

        with patch.object(self.mod.os, "killpg", side_effect=lambda *a: signals_sent.append(a), create=True), \
             patch.object(self.mod.os, "kill", return_value=None):
            with self.assertRaisesRegex(self.mod.DevError, "Unable to confirm"):
                self.mod.stop_host()

        self.assertEqual(signals_sent, [])
        self.assertTrue(self.state_file.exists())

    def test_surviving_child_after_sigkill_times_out_and_retains_record(self):
        write_fake_proc(self.proc_root, self.leader_pid, state="S", pgrp=self.leader_pid, session=self.leader_pid, start_time=self.start_time, env=self.owned_env)
        write_fake_proc(self.proc_root, self.child_pid, state="S", pgrp=self.leader_pid, session=self.leader_pid, start_time="5010", env=self.owned_env)
        signals_sent: list[tuple[int, int]] = []

        def fake_killpg(pgid, sig):
            signals_sent.append((pgid, sig))
            if sig == signal.SIGTERM:
                self._remove_proc(self.leader_pid)
            # Child stays alive even after SIGKILL (e.g. uninterruptible sleep).

        with patch.object(self.mod.os, "killpg", side_effect=fake_killpg, create=True), \
             patch.object(self.mod.os, "kill", return_value=None):
            with self.assertRaisesRegex(self.mod.DevError, "still exists"):
                self.mod.stop_host()

        self.assertEqual(signals_sent, [(self.leader_pid, signal.SIGTERM), (self.leader_pid, self.mod.signal.SIGKILL)])
        self.assertTrue(self.state_file.exists())

    def test_residual_member_blocks_start_reuse(self):
        write_fake_proc(self.proc_root, self.child_pid, state="S", pgrp=self.leader_pid, session=self.leader_pid, start_time="5015", env=self.owned_env)
        cfg = {"port": 15001, "backendPort": 15002, "proxyPrefix": "/api/agent", "apiPrefix": "/api", "url": "http://127.0.0.1:15001", "proxyTarget": "http://127.0.0.1:15002/api"}
        with patch.object(self.mod.os, "kill", return_value=None):
            with self.assertRaisesRegex(self.mod.DevError, "residual"):
                self.mod.start_or_reuse_host(cfg, {"state": "ready"})
        self.assertTrue(self.state_file.exists())


@unittest.skipUnless(sys.platform == "linux", "Real Linux /proc and process-group tests require Linux/WSL")
class RealLinuxGroupStopTests(unittest.TestCase):
    """Real Linux process-group tests (leader dies on SIGTERM, child ignores SIGTERM, unrelated sibling untouched)."""

    def setUp(self):
        self.mod = load_module()
        self.tmp = tempfile.TemporaryDirectory(prefix="real-linux-stop-")
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name) / "repo"
        self.rt = self.root / ".runtime" / "dev-host" / "linux"
        self.other_rt = self.root / ".runtime" / "dev-host" / "windows"
        self.rt.mkdir(parents=True)
        self.token = secrets.token_hex(16)
        self.procs: list[subprocess.Popen] = []
        self.addCleanup(self._cleanup_procs)

        self.patches = [
            patch.object(self.mod, "REPO", self.root),
            patch.object(self.mod, "RT", self.rt),
            patch.object(self.mod, "OTHER_RT", self.other_rt),
            patch.object(self.mod, "LINUX_STOP_WAIT_SECONDS", 0.5),
        ]
        for p in self.patches:
            p.start()
            self.addCleanup(p.stop)

    def _cleanup_procs(self):
        for p in self.procs:
            try:
                if p.poll() is None:
                    os.killpg(p.pid, signal.SIGKILL)
            except OSError:
                pass
            try:
                p.wait(timeout=3)
            except Exception:
                pass

    def _write_state(self, pid: int, start_time: str, token: str | None = None) -> Path:
        sf = self.rt / "host.json"
        rec = {
            "root": str(Path(os.path.abspath(str(self.root)))),
            "token": token or self.token,
            "processId": pid,
            "startTime": start_time,
            "host": "127.0.0.1",
            "port": 15001,
            "backendPort": 15002,
            "proxyPrefix": "/api/agent",
            "apiPrefix": "/api",
            "url": "http://127.0.0.1:15001",
            "proxyTarget": "http://127.0.0.1:15002/api",
            "logPath": str(self.rt / "host.log"),
        }
        sf.write_text(json.dumps(rec), encoding="utf-8")
        return sf

    def test_real_leader_exits_on_sigterm_while_stubborn_child_is_sigkilled(self):
        child_pid_file = Path(self.tmp.name) / "child.pid"
        leader_code = (
            "import os, signal, subprocess, sys, time\n"
            "child = subprocess.Popen([sys.executable, '-c', 'import signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); time.sleep(60)'])\n"
            "open(sys.argv[1], 'w').write(str(child.pid))\n"
            "signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))\n"
            "while True: time.sleep(1)\n"
        )
        env = dict(
            os.environ,
            AGENT_TEMPLATE_DEV_HOST_ROOT=str(Path(os.path.abspath(str(self.root)))),
            AGENT_TEMPLATE_DEV_HOST_TOKEN=self.token,
        )
        unrelated = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"], start_new_session=True)
        self.procs.append(unrelated)
        leader = subprocess.Popen([sys.executable, "-c", leader_code, str(child_pid_file)], env=env, start_new_session=True)
        self.procs.append(leader)

        deadline = time.monotonic() + 5.0
        while not child_pid_file.exists() and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertTrue(child_pid_file.exists(), "Child PID file not created")
        child_pid = int(child_pid_file.read_text(encoding="utf-8").strip())
        # Let child install SIG_IGN for SIGTERM.
        time.sleep(0.2)

        li = self.mod._linux_stat(leader.pid)
        self.assertIsNotNone(li)
        sf = self._write_state(leader.pid, li[3])

        self.mod.stop_host()
        leader.wait(timeout=3)

        self.assertFalse(sf.exists())
        # Residual child must be terminated (no longer live in /proc).
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline:
            ci = self.mod._linux_stat(child_pid)
            if ci is None or ci[0] == "Z":
                break
            time.sleep(0.05)
        ci = self.mod._linux_stat(child_pid)
        self.assertTrue(ci is None or ci[0] == "Z", f"Residual child {child_pid} still alive: {ci}")
        # Unrelated process must remain alive.
        self.assertIsNone(unrelated.poll())

    def test_real_unrelated_process_refused_and_record_retained(self):
        unrelated = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"], start_new_session=True)
        self.procs.append(unrelated)
        time.sleep(0.1)
        ui = self.mod._linux_stat(unrelated.pid)
        self.assertIsNotNone(ui)
        sf = self._write_state(unrelated.pid, ui[3])

        with self.assertRaisesRegex(self.mod.DevError, "mismatch"):
            self.mod.stop_host()

        self.assertTrue(sf.exists())
        self.assertIsNone(unrelated.poll())

    def test_real_preexisting_dead_leader_residual_child_stopped_and_cleaned(self):
        child_pid_file = Path(self.tmp.name) / "orphan_child.pid"
        leader_code = (
            "import subprocess, sys\n"
            "child = subprocess.Popen([sys.executable, '-c', 'import signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); time.sleep(60)'])\n"
            "open(sys.argv[1], 'w').write(str(child.pid))\n"
            "sys.exit(0)\n"
        )
        env = dict(
            os.environ,
            AGENT_TEMPLATE_DEV_HOST_ROOT=str(Path(os.path.abspath(str(self.root)))),
            AGENT_TEMPLATE_DEV_HOST_TOKEN=self.token,
        )
        leader = subprocess.Popen([sys.executable, "-c", leader_code, str(child_pid_file)], env=env, start_new_session=True)
        self.procs.append(leader)
        li = self.mod._linux_stat(leader.pid)
        self.assertIsNotNone(li)
        start_time = li[3]
        # Wait for leader to exit and be reaped so only residual child remains in PGID.
        leader.wait(timeout=5)
        self.assertTrue(child_pid_file.exists())
        child_pid = int(child_pid_file.read_text(encoding="utf-8").strip())
        time.sleep(0.2)

        sf = self._write_state(leader.pid, start_time)
        st = self.mod.read_state()
        self.assertEqual(self.mod.check_process(st), "residual")
        self.mod.stop_host()
        self.assertFalse(sf.exists())
        ci = self.mod._linux_stat(child_pid)
        self.assertTrue(ci is None or ci[0] == "Z", f"Residual child {child_pid} still alive: {ci}")

    def test_real_unverified_child_in_same_group_refused_and_record_retained(self):
        child_pid_file = Path(self.tmp.name) / "unverified_child.pid"
        leader_code = (
            "import os, subprocess, sys, time\n"
            "stripped = {k: v for k, v in os.environ.items() if not k.startswith('AGENT_TEMPLATE_DEV_HOST_')}\n"
            "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'], env=stripped)\n"
            "open(sys.argv[1], 'w').write(str(child.pid))\n"
            "while True: time.sleep(1)\n"
        )
        env = dict(
            os.environ,
            AGENT_TEMPLATE_DEV_HOST_ROOT=str(Path(os.path.abspath(str(self.root)))),
            AGENT_TEMPLATE_DEV_HOST_TOKEN=self.token,
        )
        leader = subprocess.Popen([sys.executable, "-c", leader_code, str(child_pid_file)], env=env, start_new_session=True)
        self.procs.append(leader)
        deadline = time.monotonic() + 5.0
        while not child_pid_file.exists() and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertTrue(child_pid_file.exists())
        child_pid = int(child_pid_file.read_text(encoding="utf-8").strip())
        time.sleep(0.1)

        li = self.mod._linux_stat(leader.pid)
        self.assertIsNotNone(li)
        sf = self._write_state(leader.pid, li[3])

        with self.assertRaisesRegex(self.mod.DevError, "mismatch"):
            self.mod.stop_host()

        self.assertTrue(sf.exists())
        self.assertIsNone(leader.poll())
        ci = self.mod._linux_stat(child_pid)
        self.assertIsNotNone(ci)
        self.assertNotEqual(ci[0], "Z")


if __name__ == "__main__":
    unittest.main()
