"""Exercise the delivered CLI against independent local Git histories."""
import json
import os
import subprocess
import sys
import tempfile
from contextlib import chdir
from pathlib import Path

import pytest

from scripts import template

SCRIPT = Path(__file__).resolve().parents[1] / "template.py"
FRONT = "frontend/src/modules/agent"
UPSTREAM = "https://example.invalid/template.git"


def git(root, *args):
    return subprocess.check_output(["git", *args], cwd=root).decode().strip()


def put(path, content):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content.encode())


def commit(root):
    git(root, "add", "-f", ".")
    git(root, "commit", "-qm", "revision")
    return git(root, "rev-parse", "HEAD")


def release(source, version, repository=None):
    declaration = {"repository": repository or source.as_posix(), "version": version}
    put(source / "backend/template.json", json.dumps(declaration))
    revision = commit(source)
    git(source, "tag", "v" + version)
    return {"commit": revision, "version": version}


def cli(root, script, *args, error=None):
    result = subprocess.run([sys.executable, "-B", script, *args], cwd=root, capture_output=True,
                            encoding="utf-8", errors="replace")
    if error:
        assert result.returncode and error in result.stderr, result
    else:
        assert not result.returncode, result.stderr
    return result.stdout


def initialize(root, source, *args, tag="v0.2.0", repository=None, **kwargs):
    return cli(root, SCRIPT, "init", "delivery-agent", "1.0.0", "--from", repository or source.as_posix(),
               "--tag", tag, *args, **kwargs)


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


@pytest.fixture
def untagged_repos(monkeypatch):
    for key, value in {"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1",
                       "GIT_CONFIG_COUNT": "0", "GIT_AUTHOR_NAME": "Test", "GIT_COMMITTER_NAME": "Test",
                       "GIT_AUTHOR_EMAIL": "test@example.invalid", "GIT_COMMITTER_EMAIL": "test@example.invalid",
                       "GIT_ALLOW_PROTOCOL": "file", "PYTHONUTF8": "1"}.items():
        monkeypatch.setenv(key, value)
    with tempfile.TemporaryDirectory() as tmp:
        source, root = Path(tmp, "template"), Path(tmp, "application")
        for repo in (source, root):
            repo.mkdir()
            git(repo, "init", "-b", "adopt")
        put(source / "backend/scripts/template.py", SCRIPT.read_text(encoding="utf-8"))
        put(source / "backend/scripts/service_identity.py", SCRIPT.with_name("service_identity.py").read_text(encoding="utf-8"))
        put(source / "backend/app/framework/api.py", "original\n")
        put(source / "frontend-module/components/Chat.tsx", "chat\n")
        for other in ("test-host", "examples", ".scratch", "skills/sample"):
            put(source / other / "excluded", "development only")
        yield root, source


@pytest.fixture
def repos(untagged_repos):
    root, source = untagged_repos
    return root, source, release(source, "0.2.0")


@pytest.fixture
def mirrored_repos(untagged_repos):
    root, source = untagged_repos
    return root, source, release(source, "0.2.0", UPSTREAM)


def test_init_fetches_locally_but_checks_and_records_upstream(mirrored_repos):
    root, source, baseline = mirrored_repos
    args = ("--frontend-dir", FRONT, "--fetch-from", source)
    initialize(root, source, *args, repository="https://example.invalid/wrong.git",
               error="declaration and requested release disagree")
    assert not (root / "agent").exists() and not (root / "frontend").exists()
    initialize(root, source, *args, repository=UPSTREAM)
    app = read(root / "agent/application.json")
    assert app["template"] == UPSTREAM and app["baseline"] == baseline
    assert (root / "agent/app/framework/api.py").read_bytes() == b"original\n"
    assert (root / FRONT / "components/Chat.tsx").read_bytes() == b"chat\n"


@pytest.mark.parametrize("mirror", ["https://mirror.invalid/team/template.git", "git@mirror.invalid:team/template.git"])
def test_init_passes_mirror_address_unchanged_to_git(mirrored_repos, mirror):
    root, source, baseline = mirrored_repos
    git(root, "config", f"url.{source.as_uri()}.insteadOf", mirror)
    initialize(root, source, "--fetch-from", mirror, repository=UPSTREAM)
    assert read(root / "agent/application.json")["baseline"] == baseline


@pytest.mark.parametrize("blank", ["", " \t "])
def test_blank_fetch_source_is_rejected_before_fetch_or_checkout(repos, blank):
    root, source, _ = repos
    error = "--fetch-from: source must not be blank"
    initialize(root, source, "--fetch-from", blank, error=error)
    assert not (root / ".git/FETCH_HEAD").exists()
    assert not (root / "agent").exists()
    initialize(root, source)
    commit(root)
    release(source, "0.3.0")
    script = "agent/scripts/template.py"
    for args in (("add-frontend", "--frontend-dir", FRONT), ("upgrade", "v0.3.0")):
        cli(root, script, *args, "--fetch-from", blank, error=error)
        assert not git(root, "status", "--porcelain")
        assert not (root / ".git/template-upgrade.json").exists()
        assert not (root / "frontend").exists()


def test_init_mounts_only_requested_subtrees(repos):
    root, source, baseline = repos
    put(root / "backend/service", "local")
    put(root / "frontend/src/app.ts", "local")
    commit(root)
    initialize(root, source, "--frontend-dir", FRONT)
    assert read(root / "agent/application.json") == {
        "name": "delivery-agent", "version": "1.0.0", "template": source.as_posix(),
        "created_from": baseline, "baseline": baseline, "backend_dir": "agent", "frontend_dir": FRONT,
    }
    assert (root / "agent/app/framework/api.py").read_bytes() == b"original\n"
    assert (root / FRONT / "components/Chat.tsx").read_bytes() == b"chat\n"
    assert not list(root.rglob("excluded"))
    assert not git(root, "diff", "HEAD")
    assert cli(root, "agent/scripts/service_identity.py").strip() == "delivery-agent"


def test_init_checks_both_directories_before_checkout(repos):
    root, source, baseline = repos
    put(root / "frontend/other", "local")
    for unsafe in ("../outside", "/absolute", "C:/repo", ".git/refs", "AGENT/web", "frontend", "Frontend/app"):
        initialize(root, source, "--frontend-dir", unsafe, error="path")
        assert not (root / "agent").exists()
    initialize(root, source, "--dir", ".", error="path")
    assert (root / "frontend/other").read_bytes() == b"local"
    assert not (root / "template.json").exists()
    assert not (root.parent / "outside").exists()


@pytest.mark.parametrize("drive_relative", [False, True] if os.name == "nt" else [False])
def test_add_frontend_fetches_baseline_relative_to_service_directory(mirrored_repos, drive_relative):
    root, source, baseline = mirrored_repos
    initialize(root, source, "--fetch-from", source, repository=UPSTREAM)
    commit(root)
    put(source / "frontend-module/components/Chat.tsx", "new upstream")
    release(source, "0.3.0", UPSTREAM)
    relative = source.drive + r"..\..\template" if drive_relative else "../../template"
    cli(root / "agent", "scripts/template.py", "add-frontend", "--frontend-dir", FRONT,
        "--fetch-from", relative)
    assert (root / FRONT / "components/Chat.tsx").read_bytes() == b"chat\n"
    app = read(root / "agent/application.json")
    assert app["template"] == UPSTREAM and app["baseline"] == baseline
    assert app["frontend_dir"] == FRONT


def test_add_frontend_preserves_frontend_dir_abbreviation(repos):
    root, source, _ = repos
    initialize(root, source)
    commit(root)
    cli(root, "agent/scripts/template.py", "add-frontend", "--f", "web")
    assert read(root / "agent/application.json")["frontend_dir"] == "web"
    assert (root / "web/components/Chat.tsx").read_bytes() == b"chat\n"


def test_add_frontend_uses_recorded_baseline_once(repos):
    root, source, baseline = repos
    service = root / "services/assistant"
    initialize(root, source, "--dir", "services/assistant")
    commit(root)
    manifest = service / "application.json"
    before = read(manifest)
    assert before["frontend_dir"] is None and not (root / "frontend").exists()
    put(source / "frontend-module/components/Chat.tsx", "new upstream")
    release(source, "0.3.0")
    script = service / "scripts/template.py"
    put(root / "other", "dirty")
    cli(root, script, "add-frontend", "--frontend-dir", FRONT, error="clean")
    commit(root)
    cli(root, script, "add-frontend", "--frontend-dir", "services", error="overlap")
    cli(root, script, "add-frontend", "--frontend-dir", "other", error="empty")
    cli(service, script, "add-frontend", "--frontend-dir", FRONT)
    assert (root / FRONT / "components/Chat.tsx").read_bytes() == b"chat\n"
    assert read(manifest) == dict(before, frontend_dir=FRONT)
    commit(root)
    cli(root, script, "add-frontend", "--frontend-dir", "web", error="already")


@pytest.mark.parametrize("mirrored", [False, True])
def test_dual_track_upgrade_preserves_local_edits_and_neighbors(repos, mirrored):
    root, source, _ = repos
    repository = UPSTREAM if mirrored else source.as_posix()
    fetch = ("--fetch-from", source) if mirrored else ()
    shared = {
        "backend/app/framework/api.py": "agent/app/framework/api.py",
        "backend/.env.example": "agent/.env.example",
        "frontend-module/components/Chat.tsx": f"{FRONT}/components/Chat.tsx",
    }
    for path in shared:
        put(source / path, "first\nmiddle\nlast\n")
    put(source / "backend/.gitignore", (SCRIPT.parents[1] / ".gitignore").read_text(encoding="utf-8"))
    samples = {
        "backend/app/business/entry.py": "agent/app/business/entry.py",
        "backend/tests/business/test_app.py": "agent/tests/business/test_app.py",
        "frontend-module/renderers/Chart.ts": f"{FRONT}/renderers/Chart.ts",
    }
    for path in samples:
        put(source / path, "sample")
    release(source, "0.2.1", repository)
    cli(root, SCRIPT, "init", "chat", "1.0.0", "--from", repository, "--tag", "v0.2.1",
        "--frontend-dir", FRONT, *fetch)
    for path in shared.values():
        put(root / path, "local\nmiddle\nlast\n")
    neighbors = ["backend/app.py", "algorithm/data", "frontend/src/app.ts", "agent-old/file"]
    for path in neighbors:
        put(root / path, "other service")
    for source_path, local_path in samples.items():
        put(source / source_path, "new sample")
        put(root / local_path, "business")
    start = commit(root)
    private = [f"agent/.env.{suffix}" for suffix in ("local", "test", "production", "test.local", "private")]
    for path in private:
        put(root / path, "private")
    assert not git(root, "status", "--porcelain")
    protected = [*samples.values(), "agent/application.json", *private]
    snapshot = {path: (root / path).read_bytes() for path in protected}
    index = git(root, "ls-files", "-s", "--", *protected)
    before = read(root / "agent/application.json")
    assert before["template"] == repository
    for path in shared:
        put(source / path, "first\nmiddle\nupstream\n")
    target = release(source, "0.3.0", repository)
    script = "agent/scripts/template.py"
    cli(root, script, "upgrade", "v0.3.0", *fetch)
    for path in shared.values():
        assert (root / path).read_bytes() == b"local\nmiddle\nupstream\n"
    assert not git(root, "diff", "--raw", start, "--", *neighbors)
    assert not git(root, "diff", "--cached", "--raw", start, "--", *neighbors)
    assert {path: (root / path).read_bytes() for path in protected} == snapshot
    assert git(root, "ls-files", "-s", "--", *protected) == index
    pending = root / ".git/template-upgrade.json"
    assert read(pending) == {"branch": "adopt", "start": start, "backend_dir": "agent",
                             "frontend_dir": FRONT, "from": before["baseline"], "target": target}
    cli(root, script, "finish")
    assert read(root / "agent/application.json") == dict(before, baseline=target)
    assert not pending.exists() and not git(root, "diff")
    assert git(root, "rev-parse", "HEAD") == start


def test_upgrade_protects_business_renderers_and_private_files(repos):
    root, source, _ = repos
    initialize(root, source, "--frontend-dir", FRONT)
    paths = ["agent/app/business/entry.py", "agent/tests/business/test_app.py",
             f"{FRONT}/renderers/Chart.ts", "agent/.env.private"]
    for path in paths:
        put(root / path, "custom")
    put(root / ".gitignore", "ignored\n.env.*.local\n")
    commit(root)
    protected = [*paths, "agent/application.json", "agent/.env.local.local",
                 "agent/app/business/ignored", f"{FRONT}/renderers/ignored"]
    for path in protected[-3:]:
        put(root / path, "local")
    snapshot = {path: (root / path).read_bytes() for path in protected}
    index = git(root, "ls-files", "-s", "--", *protected)
    for path in ("backend/app/business/entry.py", "backend/tests/business/test_app.py",
                 "frontend-module/renderers/Chart.ts", "frontend-module/renderers/ignored",
                 "backend/app/business/new.py", "backend/app/business_extra.py"):
        put(source / path, "upstream")
    release(source, "0.3.0")
    output = cli(root, "agent/scripts/template.py", "upgrade", "v0.3.0")
    assert git(root, "ls-files", "-s", "--", *protected) == index
    for path, content in snapshot.items():
        assert (root / path).read_bytes() == content
    assert "agent/app/business/new.py" in output and "renderers/Chart.ts" in output
    assert not (root / "agent/app/business/new.py").exists()
    assert (root / "agent/app/business_extra.py").read_bytes() == b"upstream"


def test_protected_snapshot_limits_git_scan_to_business_and_root_files(repos, monkeypatch):
    root, _, _ = repos
    service = "services/assistant"
    selected = template.mounts(service, FRONT)
    tracked = [f"{service}/application.json", f"{service}/app/business/entry.py"]
    for path in tracked:
        put(root / path, "tracked")
    put(root / ".gitignore", ".env*\n.venv/\nnode_modules/\nignored\n")
    commit(root)
    ignored = [f"{service}/.env", f"{service}/.ENV.TEST", f"{service}/tests/business/ignored",
               f"{FRONT}/.env.private", f"{FRONT}/renderers/ignored"]
    untracked = f"{service}/app/business/new.py"
    for path in [*ignored, untracked, f"{service}/.env.example", f"{service}/.venv/pkg/.env.local",
                 f"{service}/.venv/pkg/library.py", f"{FRONT}/node_modules/pkg/.env.private"]:
        put(root / path, "local")

    run = template.run

    def check_scan(*args, **kwargs):
        result = run(*args, **kwargs)
        if "ls-files" in args:
            assert b"/.venv" not in result.stdout and b"/node_modules/" not in result.stdout
        return result

    monkeypatch.setattr(template, "run", check_scan)
    with chdir(root):
        snapshot = template.protected_snapshot(selected)
        assert set(snapshot) == {*tracked, *ignored, untracked}
        put(root / service / ".ENV.TEST", "changed")
        assert template.protected_snapshot(selected) != snapshot


def test_standalone_conflict_requires_staged_resolution_on_original_branch(repos):
    root, source, _ = repos
    initialize(root, source, "--dir", ".")
    assert read(root / "application.json")["backend_dir"] == "."
    assert not (root / "frontend-module").exists()
    put(root / "app/framework/api.py", "local\n")
    start = commit(root)
    put(source / "backend/app/framework/api.py", "upstream\n")
    target = release(source, "0.3.0")
    script = "scripts/template.py"
    cli(root, script, "upgrade", "v0.3.0", error="Resolve conflicts")
    assert git(root, "ls-files", "-u")
    cli(root, script, "finish", error="resolve conflicts")
    put(root / "app/framework/api.py", "reviewed")
    git(root, "add", "app/framework/api.py")
    git(root, "branch", "-m", "another")
    cli(root, script, "finish", error="original")
    git(root, "branch", "-m", "adopt")
    git(root, "commit", "-qm", "too early")
    cli(root, script, "finish", error="original")
    git(root, "reset", "--soft", start)
    put(root / "template.json", "{}")
    cli(root, script, "finish", error="declaration")
    git(root, "restore", "template.json")
    assert read(root / "application.json")["baseline"]["version"] == "0.2.0"
    cli(root, script, "finish")
    assert read(root / "application.json")["baseline"] == target
    assert (root / "app/framework/api.py").read_bytes() == b"reviewed"


def test_upgrade_rejects_legacy_or_unrelated_history_and_unsafe_branch(repos):
    root, source, _ = repos
    initialize(root, source)
    start = commit(root)
    script = "agent/scripts/template.py"
    git(root, "branch", "-m", "main")
    cli(root, script, "upgrade", "v0.3.0", error="branch")
    git(root, "switch", "--detach")
    cli(root, script, "upgrade", "v0.3.0", error="branch")
    git(root, "switch", "-c", "feature")
    cli(root, script, "upgrade", "v0.2.0", error="newer")
    git(source, "checkout", "--orphan", "other")
    release(source, "0.3.0")
    cli(root, script, "upgrade", "v0.3.0", error="ancestor")
    assert git(root, "rev-parse", "HEAD") == start
    assert not git(root, "status", "--porcelain")
    manifest = root / "agent/application.json"
    legacy = read(manifest)
    del legacy["backend_dir"], legacy["frontend_dir"]
    put(manifest, json.dumps(legacy))
    commit(root)
    cli(root, script, "upgrade", "v0.3.0", error="v0.1.x")
    put(root / "application.json", json.dumps(legacy))
    cli(root, SCRIPT, "upgrade", "v0.3.0", error="v0.1.x")
    assert not (root / ".git/template-upgrade.json").exists()


def test_unsafe_tag_is_rejected_before_init_or_add_frontend(repos):
    root, source, _ = repos
    put(source / "backend/template.json", "{}")
    commit(source)
    git(source, "tag", "v0.2.1")
    initialize(root, source, tag="v0.2.1", error="declaration")
    put(source / "frontend-module/Renderers/file", "alias")
    release(source, "0.2.2")
    initialize(root, source, "--frontend-dir", FRONT, tag="v0.2.2", error="path")
    assert not (root / "agent").exists()
    initialize(root, source, tag="v0.2.2")
    commit(root)
    cli(root, "agent/scripts/template.py", "add-frontend", "--frontend-dir", FRONT, error="path")
    assert not (root / "frontend").exists()
    assert not git(root, "status", "--porcelain")


def test_upgrade_refuses_private_paths_and_ignored_obstructions_before_writing(repos):
    root, source, _ = repos
    initialize(root, source, "--frontend-dir", FRONT)
    put(root / ".gitignore", "cache\nblocked\n")
    commit(root)
    put(root / "agent/cache", "private")
    put(root / FRONT / "blocked", "private")
    put(source / "backend/other", "never installed")
    for patch, path in enumerate(("backend/application.json", "backend/.env", "backend/.env.private",
                                  "backend/.env.local", "backend/.env.test", "backend/.env.production",
                                  "backend/.env.production.local", "backend/nested/.ENV.TEST",
                                  "backend/first-admin.json", "backend/app/site.pem", "backend/app/test.key",
                                  "frontend-module/.env.private", "frontend-module/blocked",
                                  "backend/cache/nested", "backend/APP/Business/alias"), 1):
        entry = source / path
        put(entry, "upstream")
        release(source, f"0.3.{patch}")
        cli(root, "agent/scripts/template.py", "upgrade", f"v0.3.{patch}", error="path")
        assert not (root / ".git/template-upgrade.json").exists()
        assert not (root / "agent/other").exists()
        assert not git(root, "status", "--porcelain")
        assert (root / "agent/cache").read_bytes() == b"private"
        assert (root / FRONT / "blocked").read_bytes() == b"private"
        entry.unlink()


def test_private_environment_in_tag_or_old_baseline_requires_manual_migration(repos):
    root, source, _ = repos
    put(source / "backend/.env.local", "legacy template")
    legacy = release(source, "0.2.1")
    initialize(root, source, tag="v0.2.1", error="Manual migration")
    assert not (root / "agent").exists()

    # Reconstruct an application that adopted the old, tracked environment templates.
    initialize(root, source)
    manifest = root / "agent/application.json"
    put(manifest, json.dumps(dict(read(manifest), created_from=legacy, baseline=legacy)))
    put(root / "agent/.env.local", "legacy template")
    commit(root)
    (source / "backend/.env.local").unlink()
    put(source / "backend/.env.example", "new template")
    release(source, "0.3.0")
    cli(root, "agent/scripts/template.py", "upgrade", "v0.3.0", error="Manual migration")
    assert (root / "agent/.env.local").read_bytes() == b"legacy template"
    assert not (root / "agent/.env.example").exists()
    assert not (root / ".git/template-upgrade.json").exists()
    assert not git(root, "status", "--porcelain")


def test_mount_cannot_cross_directory_link_or_nested_repository(repos):
    root, source, _ = repos
    outside = root.parent / "external"
    outside.mkdir()
    link = root / "linked"
    if os.name == "nt":
        subprocess.run(["cmd", "/c", "mklink", "/J", link, outside], check=True)
    else:
        link.symlink_to(outside, target_is_directory=True)
    initialize(root, source, "--dir", "linked/agent", error="path")
    assert not list(outside.iterdir())
    git(root, "init", "nested")
    initialize(root, source, "--dir", "nested/agent", error="path")
    assert not (root / "nested/agent").exists()


def test_symlink_in_release_is_rejected_even_on_windows(repos):
    root, source, _ = repos
    put(source / "backend/template.json", json.dumps({"repository": source.as_posix(), "version": "0.2.1"}))
    git(source, "add", "backend/template.json")
    blob = git(source, "rev-parse", "HEAD:backend/app/framework/api.py")
    git(source, "update-index", "--add", "--cacheinfo", f"120000,{blob},backend/link")
    git(source, "commit", "-qm", "link")
    git(source, "tag", "v0.2.1")
    initialize(root, source, tag="v0.2.1", error="regular template path")
    assert not (root / "agent").exists()


def test_init_and_upgrade_include_integrations_and_exclude_equipment_example(untagged_repos):
    root, source = untagged_repos
    integrations_dir = SCRIPT.parents[1] / "app/framework/integrations"
    integration_files = sorted(path.name for path in integrations_dir.glob("*.py"))
    assert integration_files, "expected app/framework/integrations modules"
    for name in integration_files:
        put(source / "backend/app/framework/integrations" / name, f"# v1 {name}\n")
    for rel in ("application.py", "verify.py", "integrations/gateway.py", "tools/equipment_tools.py"):
        put(source / "examples/equipment-integration" / rel, "# example only\n")
    release(source, "0.2.0")

    initialize(root, source, "--frontend-dir", FRONT)
    for name in integration_files:
        assert (root / "agent/app/framework/integrations" / name).read_bytes() == f"# v1 {name}\n".encode()
    assert not list(root.rglob("*equipment-integration*"))
    assert not (root / "examples").exists() and not (root / "agent/examples").exists()

    # Business integrations/ and tools/ under app/business/ are protected across template upgrades.
    put(root / "agent/app/business/integrations/mes.py", "business mes\n")
    put(root / "agent/app/business/tools/mes_tools.py", "business tools\n")
    commit(root)

    put(source / "backend/app/framework/integrations/http.py", "# v2 http.py\n")
    put(source / "examples/equipment-integration/README.md", "# updated example\n")
    release(source, "0.3.0")

    cli(root, "agent/scripts/template.py", "upgrade", "v0.3.0")
    cli(root, "agent/scripts/template.py", "finish")
    assert (root / "agent/app/framework/integrations/http.py").read_bytes() == b"# v2 http.py\n"
    assert (root / "agent/app/business/integrations/mes.py").read_bytes() == b"business mes\n"
    assert (root / "agent/app/business/tools/mes_tools.py").read_bytes() == b"business tools\n"
    assert not list(root.rglob("*equipment-integration*"))
    assert not (root / "examples").exists() and not (root / "agent/examples").exists()


def test_init_and_upgrade_include_mcp_service_and_migration_and_exclude_example(untagged_repos):
    root, source = untagged_repos
    mcp_service_dir = SCRIPT.parents[1] / "app/framework/mcp_service"
    mcp_service_files = sorted(path.name for path in mcp_service_dir.glob("*.py"))
    assert mcp_service_files, "expected app/framework/mcp_service modules"
    migration_rel = "app/framework/db/alembic/versions/0010_embedded_mcp_service.py"
    assert (SCRIPT.parents[1] / migration_rel).is_file()

    for name in mcp_service_files:
        put(source / "backend/app/framework/mcp_service" / name, f"# v1 {name}\n")
    put(source / "backend" / migration_rel, "# v1 migration\n")
    for rel in ("application.py", "verify.py", "tools/equipment_tools.py"):
        put(source / "examples/equipment-integration" / rel, "# example only\n")
    release(source, "0.2.0")

    initialize(root, source, "--frontend-dir", FRONT)
    for name in mcp_service_files:
        assert (root / "agent/app/framework/mcp_service" / name).read_bytes() == f"# v1 {name}\n".encode()
    assert (root / "agent" / migration_rel).read_bytes() == b"# v1 migration\n"
    assert not list(root.rglob("*equipment-integration*"))
    assert not (root / "examples").exists() and not (root / "agent/examples").exists()

    put(root / "agent/app/business/agent.py", "business agent\n")
    commit(root)

    put(source / "backend/app/framework/mcp_service/server.py", "# v2 server.py\n")
    put(source / "examples/equipment-integration/README.md", "# updated example\n")
    release(source, "0.3.0")

    cli(root, "agent/scripts/template.py", "upgrade", "v0.3.0")
    cli(root, "agent/scripts/template.py", "finish")
    assert (root / "agent/app/framework/mcp_service/server.py").read_bytes() == b"# v2 server.py\n"
    assert (root / "agent/app/business/agent.py").read_bytes() == b"business agent\n"
    assert not list(root.rglob("*equipment-integration*"))
    assert not (root / "examples").exists() and not (root / "agent/examples").exists()


@pytest.mark.parametrize("mount", [".", "services/agent"])
def test_light_release_update_and_finish(untagged_repos, mount):
    root, source = untagged_repos
    parent = source / "backend"
    settings = read(SCRIPT.parents[1] / "startup.json")
    light = settings["upgrade"]["light_managed"]
    assert len(light) == 19
    for relative in light:
        put(parent / relative, "released")
    private = "app/business/light/ledger.py"
    put(parent / private, "local sample")
    put(parent / "startup.json", json.dumps(settings))
    release(source, "0.2.0")
    initialize(root, source, "--dir", mount)
    service = root / mount
    put(service / private, "business copy")
    business = dict(settings["inputs"][0], key="FACTORY_CODE", defaults={})
    business.pop("derive", None)
    put(service / "startup.json", json.dumps(dict(settings, business_inputs=[business])))
    commit(root)
    put(service / ".gitignore", ".env.*\n")
    commit(root)
    put(service / ".env.local", "private")
    put(parent / private, "another sample")
    added = "app/business/light/db/versions/0004_next.py"
    light.append(added)
    put(parent / added, "next migration")
    put(parent / "startup.json", json.dumps(settings))
    put(parent / light[1], "new identity")
    release(source, "0.3.0")
    script = service / "scripts/template.py"
    cli(root, script, "upgrade", "v0.3.0")
    assert (service / added).read_text() == "next migration"
    assert (service / light[1]).read_text() == "new identity"
    assert (service / private).read_text() == "business copy"
    assert read(service / "startup.json")["business_inputs"] == [business]
    assert (service / ".env.local").read_text() == "private"
    put(service / light[1], "modified during upgrade")
    cli(root, script, "finish", error="identity")
    assert read(service / "application.json")["baseline"]["version"] == "0.2.0"
    put(service / light[1], "new identity")
    cli(root, script, "finish")
    assert read(service / "application.json")["baseline"]["version"] == "0.3.0"


@pytest.mark.parametrize("case", ["custom", "removed", "occupied", "missing", "withdrawn",
                                  "revision", "frozen", "unapproved", "outside", "added"])
def test_light_upgrade_conflicts(untagged_repos, case):
    root, source = untagged_repos
    parent = source / "backend"
    settings = read(SCRIPT.parents[1] / "startup.json")
    light = settings["upgrade"]["light_managed"]
    path = "app/business/light/" + {"frozen": "db/v1.py", "revision": "db/versions/0001_light.py",
                                     "unapproved": "ledger.py"}.get(case, "api.py")
    if case == "outside":
        path = "app/business/agent.py"
    light[:] = ["app/business/light/service.py"]
    if case not in {"occupied", "added", "unapproved", "outside"}:
        light.append(path)
        put(parent / path, "original")
    put(parent / light[0], "service")
    if case != "missing":
        put(parent / "startup.json", json.dumps(settings))
    release(source, "0.2.0")
    initialize(root, source)
    local = root / "agent" / path
    if case in {"custom", "occupied"}:
        put(local, "custom")
    if case == "removed":
        local.unlink()
    commit(root)
    if case == "withdrawn":
        light.remove(path)
    elif path not in light:
        light.append(path)
    put(parent / "startup.json", json.dumps(settings))
    put(parent / path, "new")
    release(source, "0.3.0")
    script = "agent/scripts/template.py"
    if case == "added":
        cli(root, script, "upgrade", "v0.3.0")
        assert local.read_text() == "new"
        cli(root, script, "finish")
        return
    cli(root, script, "upgrade", "v0.3.0", error="identity")
    assert not git(root, "status", "--porcelain")
    assert not (root / ".git/template-upgrade.json").exists()
    assert read(root / "agent/application.json")["baseline"]["version"] == "0.2.0"
