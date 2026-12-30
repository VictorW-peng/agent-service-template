"""Run only in a disposable Linux Python image with /run and /tmp on tmpfs."""
import json
import os
from pathlib import Path
import pwd
import shutil
import subprocess
import sys

# Keep the supervisor, connection and peer verification real. The child service
# supplies synthetic head/target results, never a database or application URL.
CHILD = '''
import os, sys
from pathlib import Path
from types import SimpleNamespace as Item

from app.framework.db.handoff import exchange

phase = "db-migrate" if "db-migrate" in sys.argv else "check" if "--check" in sys.argv else "start"
control = os.environ["AGENT_STARTUP_SOCKET"]
assert "FIRST_ADMIN_FILE" not in os.environ
assert ("DATABASE_MIGRATION_CREDENTIAL_FILE" in os.environ) == (phase == "db-migrate")
assert os.access("fixture", os.R_OK) == (phase == "db-migrate")
selection = {"agent_app": Item(head="new")}
result = Item(current={"agent_app": "new"}, state="validated", database_id="11111111-2222-3333-4444-555555555555")
if phase == "start" and Path("scenario").read_text() == "mismatch":
    selection["agent_app"].head = result.current["agent_app"] = "old"
exchange(phase, selection, result)
assert "AGENT_STARTUP_SOCKET" not in os.environ
os.environ["AGENT_STARTUP_SOCKET"] = control
try:
    exchange(phase, selection, result)
except Exception:
    pass
else:
    raise AssertionError("replay")
if phase == "db-migrate" and Path("scenario").read_text() == "task-failure":
    sys.exit(1)
if phase == "start":
    Path("output/ready").touch()
'''


def main():
    assert os.getuid() == 0 and Path("/.dockerenv").exists()
    root = Path("/tmp/probe")
    root.mkdir()
    os.chdir(root)
    for folder in ("deploy/source", ".venv/bin", "app/framework/db", "app/framework/config", "output"):
        Path(folder).mkdir(parents=True)
    for path in ("deploy/source/launch.py", "app/framework/db/handoff.py"):
        shutil.copyfile(Path("/input") / path, path)
    os.symlink(sys.executable, ".venv/bin/python")
    Path("application.json").write_text(json.dumps({"name": "sample", "version": "1.0.0"}))
    Path("app/framework/config/settings.py").write_text('PROJECT=dict(name="sample",version="1.0.0")\nTEMPLATE_VERSION="1"')
    Path("app/framework/config/startup.py").write_text('Blocked=ValueError\ndef database_mode(): return "auto"')
    Path("app/framework/db/target.py").write_text(
        'def read_target(names): return dict(project_id="sample", database_name="fake", instance_id="sample", '
        'database_id="11111111-2222-3333-4444-555555555555")')
    for name in ("serve", "startup"):
        Path(f"app/{name}.py").write_text(CHILD)
    Path("fixture").write_text("fixture only")
    Path("fixture").chmod(0o400)
    os.chown("fixture", pwd.getpwnam("daemon").pw_uid, -1)
    os.chown("output", pwd.getpwnam("nobody").pw_uid, -1)
    env = dict(AGENT_RUNTIME_USER="nobody", AGENT_MIGRATION_USER="daemon",
               AGENT_MIGRATION_INPUT=str(root / "fixture"))
    # Replacing the approved target must preserve the runtime group's read access.
    from types import SimpleNamespace
    sys.path.insert(0, str(root))
    sys.modules["sqlalchemy"] = SimpleNamespace(text=None)
    sys.modules["app.framework.config.paths"] = SimpleNamespace(ROOT=root)
    import runpy
    module = runpy.run_path("/input/app/framework/db/target.py", run_name="app.framework.db.fixture")
    os.environ["DATABASE_TARGET_FILE"] = "approval.json"
    Path("approval.json").write_text("{}")
    Path("approval.json").chmod(0o640)
    module["save_binding"]({}, "approved")
    assert Path("approval.json").stat().st_mode & 0o777 == 0o640
    for scenario in ("ok", "task-failure", "mismatch", "same-user", "ok"):
        Path("scenario").write_text(scenario)
        selected = dict(env, AGENT_RUNTIME_USER="daemon") if scenario == "same-user" else env
        outcome = subprocess.run([sys.executable, "-I", "-B", "deploy/source/launch.py"],
                                 env=selected, capture_output=True, timeout=20)
        ready = Path("output/ready")
        assert (outcome.returncode == 0) == ready.exists() == (scenario == "ok"), scenario
        assert not list(Path("/run").glob("agent-*"))
        ready.unlink(missing_ok=True)
    print("5 isolated supervisor cases passed")


if __name__ == "__main__":
    main()
