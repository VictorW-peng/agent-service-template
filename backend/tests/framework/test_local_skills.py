"""Exercise the SDK Skill tools through the public HTTP API and a scripted model endpoint."""
import json

from support.runs import model_stream, with_model
from .test_context_window import ask


def package(root, name, *, release="", body=None):
    folder = root / name / release
    folder.mkdir(parents=True)
    (folder / "SKILL.md").write_text(
        f"---\nname: {name}\ndescription: use-{name}\n---\n{body or 'body-' + name}", encoding="utf-8")
    return folder


def enable(root, *entries):
    skills = [{"name": entry} if isinstance(entry, str) else entry for entry in entries]
    (root / "enabled.json").write_text(json.dumps({"skills": skills}), encoding="utf-8")


def names(body):
    return {tool["function"]["name"] for tool in body.get("tools", ())}


def test_index_only_lists_valid_explicit_packages(tmp_path, caplog):
    requests = []

    def respond(request):
        requests.append(json.loads(request.content))
        return model_stream({"content": "ok"}, "stop")

    with with_model(respond) as client:
        assert ask(client, "without a root")["status"] == "completed"
    with with_model(respond, AGENT_SKILLS_DIR=str(tmp_path)) as client:
        assert ask(client, "without a list")["status"] == "completed"
        package(tmp_path, "active", release="r2")
        for item in ("disabled", "broken", "duplicate", "invalid"):
            package(tmp_path, item)
        (tmp_path / "broken" / "SKILL.md").write_text("wrong declaration", encoding="utf-8")
        enable(tmp_path, "broken", "absent", "duplicate", "DUPLICATE", {"name": "invalid", "allow_scripts": 1},
               {"name": "active", "release": "r2"})
        assert ask(client, "mixed list")["status"] == "completed"
        (tmp_path / "enabled.json").write_text('{"skills":[], "skills":[{"name":"disabled"}]}', encoding="utf-8")
        assert ask(client, "ambiguous list")["status"] == "completed"
    assert [names(r) for r in requests] == [set(), set(), {"Skill"}, set()]
    assert "use-active" in str(requests[2]["messages"][0])
    for marker in ("body-", "use-disabled", "use-duplicate", "use-invalid", str(tmp_path)):
        assert marker not in str(requests)
    for marker in ("broken", "absent", "duplicate", "invalid", "enabled.json"):
        assert marker in caplog.text


def test_run_copy_keeps_original_files_and_is_removed_on_exit(tmp_path):
    import asyncio
    from app.framework.agentscope.skills.catalog import open_skills

    async def exercise():
        folder = package(tmp_path, "method")
        resource = folder / "guide.md"
        resource.write_bytes(b"original")
        enable(tmp_path, "method")
        async with open_skills(tmp_path, "attempt", app_id="test") as snapshot:
            copy = snapshot.packages["method"].root
            resource.write_bytes(b"changed")
            assert (copy / "guide.md").read_bytes() == b"original"
            assert not copy.is_relative_to(tmp_path)
        assert not copy.exists()

    asyncio.run(exercise())


def test_changes_during_snapshot_exclude_the_package_or_the_entire_manifest(tmp_path, monkeypatch):
    import asyncio
    from pathlib import Path
    from app.framework.agentscope.skills.catalog import open_skills

    async def exercise():
        package(tmp_path, "valid")
        root = package(tmp_path, "unstable")
        trigger = root / "SKILL.md"
        enable(tmp_path, "valid", "unstable")
        original = Path.open

        def change_on_read(path, *args, **kwargs):
            stream = original(path, *args, **kwargs)
            if path == trigger:
                target.write_bytes(b"changed")
            return stream

        monkeypatch.setattr(Path, "open", change_on_read)
        target = root / "extra"
        async with open_skills(tmp_path, "one", app_id="test") as snapshot:
            assert set(snapshot.packages) == {"valid"}
        target = tmp_path / "enabled.json"
        async with open_skills(tmp_path, "two", app_id="test") as snapshot:
            assert not snapshot.packages

    asyncio.run(exercise())


def test_cancel_joins_copy_before_cleanup(tmp_path, monkeypatch):
    import asyncio
    from pathlib import Path
    from threading import Event
    import pytest
    from app.framework.agentscope.skills.catalog import open_skills

    ready, release = Event(), Event()
    copies = []
    original = Path.open

    def pause_output(path, mode="r", *args, **kwargs):
        if mode == "xb":
            copies.append(path.parent)
            ready.set()
            assert release.wait(5)
        return original(path, mode, *args, **kwargs)

    async def load():
        async with open_skills(tmp_path, "cancel", app_id="test"):
            pytest.fail("Cancelled load succeeded")

    async def exercise():
        package(tmp_path, "method")
        enable(tmp_path, "method")
        monkeypatch.setattr(Path, "open", pause_output)
        task = asyncio.create_task(load())
        try:
            assert await asyncio.to_thread(ready.wait, 5)
            task.cancel()
            await asyncio.sleep(0)
            assert not task.done() and copies[0].exists()
        finally:
            release.set()
            with pytest.raises(asyncio.CancelledError):
                await task
        assert not copies[0].exists()

    asyncio.run(exercise())


def test_only_requested_pages_from_selected_version_enter_model(tmp_path):
    from .test_context_readback import invoke, tool_result

    requests = []
    for name in ("one", "two"):
        folder = package(tmp_path, name)
        (folder / "guide.md").write_text(f"🧪规则-{name}-secret", encoding="utf-8-sig")
    enable(tmp_path, "one", "two")

    def respond(request):
        requests.append(json.loads(request.content))
        if len(requests) == 1:
            return invoke("Skill", skill="one")
        if len(requests) == 2:
            (tmp_path / "one" / "guide.md").write_bytes(b"replacement")
            enable(tmp_path, "two")
            return invoke("read_skill_file", skill="one", path="guide.md", start=1, count=6)
        return model_stream({"content": "ok"}, "stop")

    with with_model(respond, AGENT_SKILLS_DIR=str(tmp_path)) as client:
        first = ask(client, "choose")
        assert first["status"] == "completed", first
        assert ask(client, "again", session_id=first["session_id"])["status"] == "completed"
    initial, selected, page, follow = requests
    assert names(initial) == {"Skill"} and all(f"use-{name}" in str(initial) for name in ("one", "two"))
    assert "body-" not in str(initial)
    assert names(selected) == {"Skill", "read_skill_file"}
    assert "body-one" in str(selected) and "规则" not in str(selected)
    assert tool_result(page) == dict(status="ok", data="规则-one", start=1, returned=6, partial=True, next=7, total=14)
    assert all(marker not in str(requests) for marker in ("secret", "body-two", "replacement", tmp_path.name))
    assert names(follow) == {"Skill"}
    assert all(marker not in str(follow) for marker in ("use-one", "body-", "规则"))
