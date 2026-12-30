"""Standalone file sync uses a disposable worktree, never the developer's environment."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from unittest.mock import patch

import pytest

from scripts import setup_local as setup


@pytest.fixture
def source(tmp_path, monkeypatch):
    src = Path(setup.__file__).resolve().parents[1]
    for name in (".gitignore", "startup.json"):
        shutil.copyfile(src / name, tmp_path / name)
    for item in json.loads((src / "startup.json").read_text("utf8"))["inputs"]:
        monkeypatch.delenv(item["key"], raising=False)
    monkeypatch.setattr("sys.stdin.isatty", lambda: False)
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    return tmp_path


def test_standalone_update_and_reentry(source, capsys):
    files = [source / f".env.{name}" for name in setup.ENVIRONMENTS]
    local = b"# keep\r\nDATABASE_TYPE=sqlite\r\nSERVER_PORT=23456\r\nOLD_VALUE=private-sentinel\r\n"
    files[0].write_bytes(local)
    with patch.dict(os.environ, OPENAI_API_KEY="process-only"):
        _, ready = setup.sync_environment(source, "update")
    assert not ready
    assert files[0].read_bytes().startswith(local)
    assert (source / setup.PENDING).exists()
    (source / setup.PENDING).unlink()
    first = [file.read_bytes() for file in files]
    assert [setup.parse(data)["DATABASE_TYPE"] for data in first] == ["sqlite", "postgresql", "postgresql"]
    assert all(b"process-only" not in data for data in first)
    assert all(b"private-sentinel" not in data for data in first[1:])
    files[0].write_bytes(first[0].replace(b"AGENT_AUTH_MODE=development", b""))
    _, ready = setup.sync_environment(source, "launch")
    assert ready and not (source / setup.PENDING).exists()
    assert setup.parse(files[0].read_bytes())["DATABASE_TYPE"] == "sqlite"
    assert setup.parse(files[0].read_bytes())["AGENT_AUTH_MODE"] == "development"
    final = [file.read_bytes() for file in files]
    setup.sync_environment(source, "update")
    assert final == [file.read_bytes() for file in files]
    output = capsys.readouterr().out
    assert "OLD_VALUE" in output and "private-sentinel" not in output and "process-only" not in output


def test_standalone_rejects_legacy_url_and_defaults_to_postgres(source):
    local = source / ".env.local"
    raw = b"POSTGRESQL_DATABASE_URL=private-sentinel"
    local.write_bytes(raw)
    with pytest.raises(ValueError, match="POSTGRESQL_DATABASE_URL") as error:
        setup.sync_environment(source, "launch")
    assert "private-sentinel" not in str(error.value)
    assert local.read_bytes() == raw
    local.unlink()
    with pytest.raises(ValueError, match="DATABASE_PASSWORD"):
        setup.sync_environment(source, "update")
    assert setup.parse(local.read_bytes())["DATABASE_TYPE"] == "postgresql"


def test_update_skips_current_install_and_stops_before_changes(source, monkeypatch):
    monkeypatch.setattr(setup, "__file__", str(source / "scripts/setup_local.py"))
    monkeypatch.setattr(sys, "argv", ["setup_local.py", "update"])
    (source / ".env.local").write_text("DATABASE_TYPE=sqlite\n")
    with patch.object(setup, "dependencies_current", return_value=False), \
            patch.object(setup, "service", side_effect=ValueError("running")) as service:
        with pytest.raises(ValueError, match="running"):
            setup.main()
        service.assert_called_once_with(source, "status")
        assert not (source / ".env.test").exists()
    with patch.object(setup, "dependencies_current", return_value=True), \
            patch.object(setup, "service") as service:
        assert setup.main() == 0
        service.assert_not_called()
        assert (source / setup.PENDING).read_bytes() == b"installed\n"
        monkeypatch.setattr(sys, "argv", ["setup_local.py", "launch"])
        assert setup.main() == 0
        service.assert_called_once_with(source, "prepare", "local")
        assert not (source / setup.PENDING).exists()


def test_renamed_secret_and_explicit_blank_are_not_replaced(source, capsys):
    path = source / "startup.json"
    schema = json.loads(path.read_text("utf8"))
    key = next(i for i in schema["inputs"] if i["key"] == "OPENAI_API_KEY")
    key["renamed_from"] = "OLD_KEY"
    path.write_text(json.dumps(schema), encoding="utf8")
    local = source / ".env.local"
    local.write_bytes(b"DATABASE_TYPE=sqlite\nOLD_KEY=unprinted\n")
    setup.sync_environment(source, "launch")
    out = capsys.readouterr().out
    assert "OLD_KEY" in out and "unprinted" not in out
    saved = local.read_bytes()
    for extra in (b"OPENAI_API_KEY=second\n", b"DATABASE_TYPE=\n"):
        data = saved + extra if extra.startswith(b"OPENAI") else saved.replace(b"DATABASE_TYPE=sqlite\n", extra)
        local.write_bytes(data)
        with pytest.raises(ValueError):
            setup.sync_environment(source, "launch")
        assert data == local.read_bytes()
