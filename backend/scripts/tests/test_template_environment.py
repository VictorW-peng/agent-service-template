"""Standalone file sync uses a disposable worktree, never the developer's environment."""
import json
import os
from pathlib import Path
import shutil
import subprocess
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
