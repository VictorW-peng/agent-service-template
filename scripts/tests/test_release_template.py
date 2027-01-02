import json
import os
import runpy
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch

import pytest


CLI = Path(__file__).resolve().parents[1] / "release_template.py"


def git(*args):
    return subprocess.check_output(["git", *args]).decode().strip()


@pytest.fixture(autouse=True)
def isolated_git_config(monkeypatch):
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setenv("GIT_CONFIG_COUNT", "0")


def test_template_checkout_has_separate_delivery_roots():
    files = set(git("-C", str(CLI.parents[1]), "ls-files", "-z").split("\0"))
    assert {
        "dev.ps1", "dev.sh", "scripts/template_dev.py",
        "backend/template.json", "backend/.env.example", "backend/tests/business/__init__.py",
        "frontend-module/dependencies.json", "frontend-module/index.ts", "frontend-module/renderers/index.ts",
        "test-host/package.json", "test-host/vite.config.ts", "test-host/.env.example",
    } <= files
    assert any(path.startswith("backend/app/business/db/versions/") for path in files)
    assert not any(path.startswith("frontend/") for path in files)
    assert {path for path in files if path.startswith("backend/.env")} == {"backend/.env.example"}
    assert {path for path in files if path.startswith("test-host/.env")} == {"test-host/.env.example"}
    assert files.isdisjoint({
        ".env", ".env.example", "template.json", "scripts/dev.py",
        "backend/app/framework/api/site.py", "test-host/.env.local",
    })


@pytest.fixture
def origin(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    git("init", "-b", "main")
    git("config", "user.name", "Test")
    git("config", "user.email", "test@example.invalid")
    remote = tmp_path / "origin.git"
    git("init", "--bare", str(remote))
    source = "https://github.com/example/template"
    git("config", f"url.{remote.as_posix()}.insteadOf", source)
    git("remote", "add", "origin", source)
    Path("backend").mkdir()
    Path("docs/releases/notes").mkdir(parents=True)
    Path("docs/feature-catalog.md").write_text("catalog")
    Path("docs/releases/notes/v0.1.0.md").write_text("features")
    Path("backend/template.json").write_text(json.dumps({"repository": source, "version": "0.1.0"}))
    real_run = subprocess.run

    def local_git_only(args, **kwargs):
        assert args[0] == "git", args
        return real_run(args, **kwargs)

    monkeypatch.setattr(subprocess, "run", local_git_only)
    return source


def commit(*paths):
    git("add", *(paths or ("backend", "docs")))
    git("commit", "-m", "release")
    git("push", "origin", "main")
    return git("rev-parse", "HEAD")


def publish(tag, revision):
    with patch.object(sys, "argv", [str(CLI), tag, "--commit", revision]):
        runpy.run_path(str(CLI), run_name="__main__")


def test_release_resumes_after_tag_and_preserves_stable(origin):
    selected = commit()
    Path("backend/template.json").write_text(json.dumps({"repository": origin, "version": "0.2.0"}))
    Path("docs/releases/notes/v0.1.0.md").write_text("later edit")
    commit()
    real_run = subprocess.run
    notes = {}

    def fake_gh(args, **kwargs):
        if args[0] != "gh":
            return real_run(args, **kwargs)
        command = tuple(args[1:3])
        if command == ("release", "view"):
            return subprocess.CompletedProcess(args, 0 if notes else 1, json.dumps(notes), "release not found")
        if command == ("release", "create"):
            notes.update(body=kwargs["input"].decode(), isDraft=False, isPrerelease=False)
            raise subprocess.CalledProcessError(1, args)
        return subprocess.CompletedProcess(args, 0, "main\n", "")

    with patch("subprocess.run", side_effect=fake_gh):
        with pytest.raises(SystemExit):
            publish("v0.1.0", selected)
        assert not git("ls-remote", "--heads", "origin", "stable")
        publish("v0.1.0", selected)
        publish("v0.1.0", selected)
        assert git("ls-remote", "origin", "stable").startswith(selected)
        assert git("ls-remote", "origin", "v0.1.0").startswith(selected)
        assert notes["body"].splitlines()[0] == "features"
        assert "blob/v0.1.0/docs/feature-catalog.md" in notes["body"]
        Path("docs/releases/notes/v0.2.0.md").write_text("update")
        second = commit()
        git("push", "origin", "main", f"{selected}:refs/tags/v0.2.0")
        with pytest.raises(SystemExit, match="another commit"):
            publish("v0.2.0", second)
        assert git("ls-remote", "origin", "stable").startswith(selected)


@pytest.mark.parametrize("tag,empty", [
    ("agent/v0.1.0", None),
    ("v0.2.0", None),
    ("v0.1.0", "docs/releases/notes/v0.1.0.md"),
    ("v0.1.0", "docs/feature-catalog.md"),
])
def test_invalid_release_is_rejected_before_tagging(origin, tag, empty):
    if empty:
        Path(empty).write_text(" ")
    selected = commit()
    with pytest.raises(SystemExit):
        publish(tag, selected)
    assert not git("ls-remote", "--tags", "origin")
    assert not git("ls-remote", "--heads", "origin", "stable")


def test_release_version_must_advance_stable(origin):
    selected = commit()
    git("push", "origin", f"{selected}:refs/heads/stable")
    Path("docs/feature-catalog.md").write_text("unversioned change")
    changed = commit()
    with pytest.raises(SystemExit, match="advance stable"):
        publish("v0.1.0", changed)
    assert not git("ls-remote", "--tags", "origin")
    assert git("ls-remote", "origin", "stable").startswith(selected)


@pytest.mark.parametrize("name", [
    "backend/.env.local",
    "backend/app/.ENV.test",
    "backend/.startup/targets/local.json",
    "backend/app/test.key",
    "test-host/.env.local",
])
def test_refuse_private_tag_before_publication(origin, name):
    path = Path(name)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("private-test-marker")
    revision = commit("backend", "docs", path.parts[0])
    with pytest.raises(ValueError, match="Private configuration"):
        runpy.run_path(str(CLI))["template_release"]("v0.1.0", revision)
    assert not git("ls-remote", "--tags", "origin")


def test_allow_public_test_host_env_example_in_release(origin):
    Path("test-host").mkdir(exist_ok=True)
    Path("test-host/.env.example").write_text("BROWSER_HOST_PORT=15001\nBROWSER_PORT=15002\n")
    selected = commit("backend", "docs", "test-host")
    real_run = subprocess.run

    def fake_gh(args, **kwargs):
        if args[0] != "gh":
            return real_run(args, **kwargs)
        command = tuple(args[1:3])
        if command == ("release", "view"):
            return subprocess.CompletedProcess(args, 1, "", "release not found")
        if command == ("release", "create"):
            return subprocess.CompletedProcess(args, 0, "", "")
        return subprocess.CompletedProcess(args, 0, "stable\n", "")

    with patch("subprocess.run", side_effect=fake_gh):
        publish("v0.1.0", selected)
    assert git("ls-remote", "origin", "v0.1.0").startswith(selected)
