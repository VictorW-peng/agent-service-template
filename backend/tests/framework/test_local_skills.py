"""Exercise the SDK Skill tools through the public HTTP API and a scripted model endpoint."""
import json

from app.extensions import ReadOnly, tool_policy
from support.runs import find_first, find_response, model_stream, run_metrics, with_model
from support.tool_audit import audit_rows
from .test_context_window import ask


# Fit the four prompt layers and tool schemas, leaving room for one large page.
SKILL_INPUT_TOKENS = 5400
SKILL_WINDOW = dict(MODEL_CONTEXT_WINDOW=str(SKILL_INPUT_TOKENS + 1000), MODEL_OUTPUT_RESERVE="1000")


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
    from .test_context_readback import invoke

    def respond(request):
        requests.append(json.loads(request.content))
        if len(requests) == 3:
            return invoke("discover_capabilities", mode="list", kind="skill")
        return model_stream({"content": "ok"}, "stop")

    with with_model(respond) as client:
        assert ask(client, "without a root")["status"] == "completed"
    with with_model(respond, AGENT_SKILLS_DIR=str(tmp_path)) as client:
        assert ask(client, "without a list")["status"] == "completed"
        package(tmp_path, "active", release="r2")
        for item in ("disabled", "broken", "duplicate", "invalid"):
            package(tmp_path, item)
        (tmp_path / "broken" / "SKILL.md").write_text("wrong declaration", encoding="utf-8")
        enable(tmp_path, "broken", "absent", "duplicate", "DUPLICATE", "private-skill\nforged",
               {"name": "invalid", "allow_scripts": 1},
               {"name": "active", "release": "r2"})
        assert ask(client, "mixed list")["status"] == "completed"
        (tmp_path / "enabled.json").write_text('{"skills":[], "skills":[{"name":"disabled"}]}', encoding="utf-8")
        assert ask(client, "ambiguous list")["status"] == "completed"
    assert [names(r) for r in requests] == [set(), set(), {"discover_capabilities"}, {"discover_capabilities"}, set()]
    assert "use-active" not in str(requests[2]) and "use-active" in str(requests[3]["messages"])
    for marker in ("body-", "use-disabled", "use-duplicate", "use-invalid", str(tmp_path)):
        assert marker not in str(requests)
    for marker in ("broken", "absent", "DUPLICATE", "private-skill", "forged", str(tmp_path)):
        assert marker not in caplog.text
    records = [json.loads(record.getMessage()) for record in caplog.records
               if record.name == "app.framework.agentscope.skills.catalog"]
    assert {row["reason"] for row in records if row["source"] == "skill"} == {
        "invalid_package", "duplicate_name", "invalid_entry", "invalid_manifest"}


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


def test_only_successful_reads_count_and_each_request_tracks_its_pages(tmp_path, capsys):
    from .test_context_readback import invoke

    active = package(tmp_path, "one", release="deployed")
    (active / "guide.md").write_text("secret-guide")
    package(tmp_path, "two")
    package(tmp_path, "three")
    enable(tmp_path, dict(name="one", release="deployed"), "two", dict(name="three", allow_scripts=True))
    replies = [find_response(skills=("one", "two")), invoke("Skill", skill="one"),
               invoke("read_skill_file", skill="one", path="guide.md"),
               invoke("read_skill_file", skill="two", path="private-missing"),
               model_stream({"content": "done"}, "stop")]
    requests = []

    def respond(request):
        requests.append(json.loads(request.content))
        return replies.pop(0)

    with with_model(respond, AGENT_SKILLS_DIR=str(tmp_path)) as client:
        run = ask(client, "choose")
        assert run["status"] == "completed"
        _, steps = run_metrics(client, run["run_id"])
        assert not audit_rows(client)
    assert all(name in str(requests[1]) for name in ("use-one", "use-two"))
    assert "use-three" not in str(requests)
    index, = [s for s in steps if s.kind == "skill_index"]
    assert index.resources == {"skills": {"one": "deployed", "two": None, "three": None}}
    assert sorted(s.resources["skill_matches"] for s in steps if s.kind == "discovery") == [["one"], ["two"]]
    logs = capsys.readouterr().err
    assert all(marker not in logs for marker in ('"one"', '"two"', '"three"', "skill_matches", "skill_candidates"))
    models = [s for s in steps if s.kind == "model"]
    view, = [s for s in steps if s.kind == "skill_view"]
    guide, rejected = [s for s in steps if s.kind == "skill_read"]
    assert view.status == guide.status == "ok"
    assert rejected.status != "ok" and "skill_name" not in rejected.resources
    assert view.parent_step_id == models[1].step_id and guide.parent_step_id == models[2].step_id
    assert view.resources == dict(initiator="model", skill_name="one", skill_release="deployed", path="SKILL.md")
    assert guide.resources == dict(view.resources, path="guide.md")
    assert all(text not in str(steps) for text in ("body-one", "secret-guide", "private-missing", "allow_scripts",
                                                   "use-one", "use-two", str(tmp_path)))
    assert len(models) == len(requests)
    for model, request in zip(models, requests):
        candidates = [name for name in ("one", "two", "three") if f"Skill({name})" in str(request["messages"][0])]
        assert model.resources.get("skill_candidates", []) == candidates
        pages = [s.step_id for s, marker in ((view, "body-one"), (guide, "secret-guide")) if marker in str(request)]
        assert model.resources.get("skill_pages", []) == pages


def test_skill_match_trimmed_before_sending_is_not_offered_or_used(tmp_path, capsys):
    from .test_context_readback import invoke, tool_result
    from .test_context_window import SMALL

    package(tmp_path, "one")
    folder = package(tmp_path, "two")
    (folder / "SKILL.md").write_text("---\nname: two\ndescription: " + "long-description " * 1200 + "\n---\nbody")
    enable(tmp_path, "one", "two")
    requests = []

    def respond(request):
        requests.append(json.loads(request.content))
        if len(requests) == 1:
            return invoke("discover_capabilities", mode="find", kind="skill", query="one two private-query")
        return model_stream({"content": "done"}, "stop")

    with with_model(respond, AGENT_SKILLS_DIR=str(tmp_path), **SMALL) as client:
        run = ask(client, "choose")
        assert run["status"] == "completed"
        _, steps = run_metrics(client, run["run_id"])
        assert not audit_rows(client)
    assert tool_result(requests[1]) == {"status": "partial"}
    assert "Skill(one)" in str(requests[1]) and "Skill(two)" not in str(requests[1])
    discovery, = [s for s in steps if s.kind == "discovery"]
    assert discovery.resources == {"mode": "find", "skill_matches": ["one", "two"]}
    assert [s.resources.get("skill_candidates", []) for s in steps if s.kind == "model"] == [[], ["one"]]
    assert not any(s.kind == "skill_view" for s in steps)
    assert "private-query" not in str(steps) + capsys.readouterr().err


def test_only_requested_pages_from_selected_version_enter_model(tmp_path):
    from dataclasses import replace
    from app.bootstrap import application
    from .test_context_readback import invoke, tool_result

    requests = []
    for name in ("one", "two"):
        folder = package(tmp_path, name)
        (folder / "guide.md").write_text(f"🧪规则-{name}-secret", encoding="utf-8-sig")
    enable(tmp_path, "one", "two")

    @tool_policy(ReadOnly())
    def calculate():
        """Compute the result."""
        return "computed-value"

    @find_first("calculate", skills=("one",))
    def respond(request):
        requests.append(json.loads(request.content))
        if len(requests) == 1:
            return invoke("Skill", skill="one")
        if len(requests) == 2:
            (tmp_path / "one" / "guide.md").write_bytes(b"replacement")
            enable(tmp_path, "two")
            return invoke("read_skill_file", skill="one", path="guide.md", start=1, count=6)
        if len(requests) == 3:
            return invoke("calculate")
        return model_stream({"content": "ok"}, "stop")

    business = replace(application, local_tools=(calculate,))
    with with_model(respond, business=business, AGENT_SKILLS_DIR=str(tmp_path)) as client:
        first = ask(client, "choose")
        assert first["status"] == "completed", first
        assert ask(client, "again", session_id=first["session_id"])["status"] == "completed"
    initial, selected, page, result, follow = requests
    assert names(initial) == {"discover_capabilities", "Skill", "calculate"}
    assert "use-one" in str(initial) and "use-two" not in str(requests)
    assert "body-" not in str(initial)
    assert names(selected) == {"discover_capabilities", "Skill", "read_skill_file", "calculate"}
    assert "body-one" in str(selected) and "规则-one" not in str(selected)
    assert tool_result(page) == dict(status="ok", data="规则-one", start=1, returned=6, partial=True, next=7, total=14)
    for request in (page, result):
        for marker in ("body-one", "规则-one"):
            assert str(request["messages"]).count(marker) == 1
    assert "computed-value" in str(result["messages"])
    assert all(marker not in str(requests) for marker in ("secret", "body-two", "replacement", tmp_path.name))
    assert names(follow) == {"discover_capabilities"} and "computed-value" in str(follow)
    assert all(marker not in str(follow) for marker in ("use-one", "body-", "规则-one"))


def test_small_window_removes_read_pairs_only_and_allows_rereading_the_run_copy(tmp_path):
    from dataclasses import replace
    from app.bootstrap import application
    from .test_context_readback import invoke, tool_result
    from .test_context_window import request_size

    requests = []
    folder = package(tmp_path, "one", body="original" + "x" * 6400)
    (folder / "guide.md").write_text("guide-page" + "y" * 7500)
    enable(tmp_path, "one")

    @tool_policy(ReadOnly())
    def calculate():
        """Compute a value."""
        return "computed-value"

    @find_first("calculate", skills=("one",))
    def respond(request):
        requests.append(json.loads(request.content))
        if len(requests) == 1:
            return batch([("Skill", {"skill": "one"}), ("calculate", {})])
        if len(requests) == 2:
            (folder / "SKILL.md").write_text("replacement")
            return invoke("read_skill_file", skill="one", path="guide.md")
        if len(requests) == 3:
            return invoke("read_skill_file", skill="one", path="SKILL.md", count=8)
        return model_stream({"content": "done"}, "stop")

    business = replace(application, local_tools=(calculate,))
    with with_model(respond, business=business, AGENT_SKILLS_DIR=str(tmp_path),
                    MODEL_COMPRESSION_TRIGGER_RATIO="0.6", **SKILL_WINDOW) as client:
        run = ask(client, "choose")
        assert run["status"] == "completed", run
        summary, steps = run_metrics(client, run["run_id"])
        assert summary.model_calls == len(requests) + 1  # Includes find_first.
        assert not any(s.kind == "compression" for s in steps)
        model_pages = [s.resources.get("skill_pages", []) for s in steps if s.kind == "model"]
        view, guide, reread = [s for s in steps if s.kind in ("skill_view", "skill_read")]
        assert model_pages == [[], [], [view.step_id], [guide.step_id], [reread.step_id]]
    _, selected, guide, reread = requests
    assert "original" in str(selected) and "original" not in str(guide)
    assert tool_result(guide)["data"].startswith("guide-page")
    assert tool_result(reread)["data"] == "original" and "guide-page" not in str(reread)
    for request in (guide, reread):
        messages = request["messages"]
        calls = [c for m in messages for c in m.get("tool_calls", [])]
        results = [m for m in messages if m["role"] == "tool"]
        assert [c["function"]["name"] for c in calls] == ["calculate", "read_skill_file"]
        assert [c["id"] for c in calls] == [r["tool_call_id"] for r in results]
        assert "computed-value" in results[0]["content"] and request_size(request) <= 4 * SKILL_INPUT_TOKENS


def test_long_main_and_continuation_fit_tool_and_remaining_window(tmp_path):
    from dataclasses import replace
    from app.bootstrap import application
    from .test_context_readback import invoke, tool_result
    from .test_context_window import request_size

    requests = []
    body = "文" * 20000 + "last"
    package(tmp_path, "large", body=body)
    enable(tmp_path, "large")

    @find_first(skills=("large",))
    def respond(request):
        requests.append(json.loads(request.content))
        if len(requests) == 1:
            return invoke("Skill", skill="large")
        if len(requests) == 2:
            return invoke("read_skill_file", skill="large", path="SKILL.md", start=tool_result(requests[-1])["next"])
        return model_stream({"content": "ok"}, "stop")

    agent = application.agent.model_copy(deep=True)
    agent.chat_config.context_config.tool_result_limit = 3000
    with with_model(respond, business=replace(application, agent=agent), AGENT_SKILLS_DIR=str(tmp_path),
                    **SKILL_WINDOW) as client:
        first = ask(client, "choose")
        assert first["status"] == "completed", first
    offset = 0
    for request in requests[1:]:
        page = tool_result(request)
        assert page["partial"] and page["start"] == offset < page["next"] == offset + page["returned"]
        assert page["data"] == body[offset:page["next"]]
        assert request_size(request) <= 4 * SKILL_INPUT_TOKENS
        offset = page["next"]
    assert 0 < offset < len(body)


def test_skill_without_a_delivered_page_does_not_enable_scripts(tmp_path):
    from dataclasses import replace
    from app.bootstrap import application
    from .test_context_readback import tool_result

    requests = []
    package(tmp_path, "large", body="文" * 20000)
    package(tmp_path, "alpha")
    enable(tmp_path, "large", dict(name="alpha", allow_scripts=True))

    @find_first(skills=("large", "alpha"))
    def respond(request):
        requests.append(json.loads(request.content))
        if len(requests) == 1:
            return batch([("Skill", {"skill": "large"}), ("Skill", {"skill": "alpha"})])
        return model_stream({"content": "done"}, "stop")

    agent = application.agent.model_copy(deep=True)
    agent.chat_config.context_config.tool_result_limit = 3000
    with with_model(respond, business=replace(application, agent=agent), AGENT_SKILLS_DIR=str(tmp_path),
                    **SKILL_WINDOW) as client:
        run = ask(client, "choose")
        assert run["status"] == "completed", run["error"]
        _, steps = run_metrics(client, run["run_id"])
        views = {s.resources["skill_name"]: s.step_id for s in steps if s.kind == "skill_view" and s.status == "ok"}
        assert set(views) == {"large", "alpha"}
        model, = [s for s in steps if s.kind == "model" and s.resources.get("skill_pages")]
        assert model.resources["skill_pages"] == [views["large"]]
        offered, = [s for s in steps if s.kind == "model" and s.resources["model_call_seq"] == 2]
        assert offered.resources["skill_candidates"] == ["alpha", "large"]
        assert not audit_rows(client)
    assert tool_result(requests[1]) == {"status": "item_too_large"}
    assert names(requests[1]) == {"discover_capabilities", "Skill", "read_skill_file"}
    assert "run_skill_script" not in str(requests[1]["messages"][0])


def test_only_business_tools_receive_selected_assets_and_results_stay_public(tmp_path):
    import asyncio
    from dataclasses import replace
    import pytest
    from app.bootstrap import application
    from app.extensions import RunHooks, ToolResultRule
    from support.runs import replay, structured_call
    from .test_context_readback import invoke
    from .test_structured_results import DEVICE

    requests, runs, assets = [], [], []
    for name in ("one", "two", "off"):
        folder = package(tmp_path, name)
        (folder / "assets").mkdir()
        (folder / "assets/report.xlsx").write_bytes(b"\xffworkbook-" + name.encode())
    enable(tmp_path, "one", "two")

    def bind(run):
        runs.append(run)
        return RunHooks()

    @tool_policy(ReadOnly())
    async def export():
        """Export reports."""
        read = runs[-1].read_skill_asset
        for name, path in (("off", "assets/report.xlsx"), ("two", "../one/assets/report.xlsx"),
                           ("two", "SKILL.md"), ("two", "assets/../SKILL.md")):
            with pytest.raises(ValueError, match="unavailable"):
                await read(skill=name, path=path)
        for name in ("one", "two"):
            assets.append(await read(skill=name, path="assets/report.xlsx"))
        return {"model": "exported", "public": "ready-to-download"}

    @find_first("export", skills=("one", "two"))
    def respond(request):
        requests.append(json.loads(request.content))
        if len(requests) <= 2:
            return invoke("Skill", skill=("one", "two")[len(requests) - 1])
        if len(requests) == 3:
            return invoke("export")
        if len(requests) == 4:
            call = structured_call({"device_id": "D-2", "alarm_count": 3})
            return model_stream({"role": "assistant", "tool_calls": [call]}, "tool_calls")
        return model_stream({"content": "ok"}, "stop")

    rule = ToolResultRule(model=lambda run, raw: raw["model"], public=lambda run, raw: raw["public"])
    business = replace(application, bind=bind, local_tools=(export,), output_types=(DEVICE,), tool_results={export: rule})
    with with_model(respond, business=business, AGENT_SKILLS_DIR=str(tmp_path)) as client:
        first = ask(client, "export", output_type=DEVICE.name)
        assert first["status"] == "completed", first
        sid = first["session_id"]
        assert first["structured_output"] == {"device_id": "D-2", "alarm_count": 3}
        _, steps = run_metrics(client, first["run_id"])
        reads = [s.resources for s in steps if s.kind == "skill_read" and s.status == "ok"]
        assert reads == [dict(initiator="business", skill_name=name, skill_release=None, path="assets/report.xlsx")
                         for name in ("one", "two")]
        assert not any(marker in str(steps) for marker in ("workbook-", "../one", tmp_path.name))
        assert [row["tool_name"] for row in audit_rows(client)] == ["export"]
        with pytest.raises(RuntimeError, match="no longer active"):
            asyncio.run(runs[0].read_skill_asset(skill="one", path="assets/report.xlsx"))
        assert ask(client, "again", session_id=sid)["status"] == "completed"
        public = str((replay(client, sid), client.get("/api/sessions/" + sid).json(), client.get("/api/app").json()))
    assert assets == [b"\xffworkbook-one", b"\xffworkbook-two"]
    assert "ready-to-download" in public and "exported" in str(requests[3]) and "D-2" in str(requests[4])
    assert all(marker not in public for marker in ("Skill", "body-", "read_skill_file", "GenerateStructuredOutput"))
    assert all(marker not in str(requests) for marker in ("ready-to-download", "workbook-", "read_skill_asset"))


def test_reserve_enabled_skill_names_and_reject_writable_workspace_overlap(tmp_path):
    from dataclasses import replace
    import pytest
    from app.bootstrap import application

    @tool_policy(ReadOnly())
    def Skill():
        """An ordinary tool without local skills."""

    with pytest.raises(ValueError, match="AGENT_SKILLS_DIR"), with_model(
            None, AGENT_SKILLS_DIR=str(tmp_path), AGENT_WORKSPACE_DIR=str(tmp_path / "work")):
        pytest.fail("Accepted overlapping directories")
    with pytest.raises(ValueError, match=r"local_tools\[0\].*Skill"), with_model(
            None, business=replace(application, local_tools=(Skill,)), AGENT_SKILLS_DIR=str(tmp_path)):
        pytest.fail("Accepted a local collision")
    mcp = tmp_path / "mcp.json"
    mcp.write_text(json.dumps({"remote": dict(url="http://localhost:9000", transport="sse",
                                               tools=["read_skill_file"], modelTools=["read_skill_file"])}))
    with pytest.raises(ValueError, match="remote.*read_skill_file"), with_model(
            None, AGENT_SKILLS_DIR=str(tmp_path), AGENT_STATIC_MCP_FILE=str(mcp)):
        pytest.fail("Accepted a static MCP collision")


def batch(calls):
    tools = [{"index": i, "id": f"call-{i}", "type": "function",
              "function": {"name": name, "arguments": args if isinstance(args, str) else json.dumps(args)}}
             for i, (name, args) in enumerate(calls)]
    return model_stream({"role": "assistant", "tool_calls": tools}, "tool_calls")


def test_same_batch_selection_paths_and_narrowed_tools_cannot_grant_access(tmp_path):
    from dataclasses import replace
    from agentscope.middleware import MiddlewareBase
    from agentscope.tool import ToolChoice
    from app.bootstrap import application
    from app.extensions import RunHooks
    from .test_context_readback import invoke, tool_result

    requests, calls = [], []
    root = package(tmp_path, "one", body="call restricted")
    for name in ("two", "off"):
        (package(tmp_path, name) / "guide").write_bytes(b"out-of-scope")
    for relative in (".env", "scripts/a.py", "vendor/lib.txt", "requirements.txt", "skill-package.json", "guide"):
        (root / relative).parent.mkdir(exist_ok=True)
        (root / relative).write_bytes(b"out-of-scope")
    (root / "binary").write_bytes(b"out-of-scope\0")
    link = package(tmp_path, "linked") / "guide"
    link.hardlink_to(tmp_path / "off" / "guide")
    enable(tmp_path, "one", "two", "linked")

    class Narrow(MiddlewareBase):
        async def on_model_call(self, agent, input_kwargs, next_handler):
            allowed = ["Skill", "read_skill_file"] if len(requests) < 2 else ["read_skill_file"]
            return await next_handler(tool_choice=ToolChoice(mode="auto", tools=allowed))

    @tool_policy(ReadOnly())
    def restricted():
        """Forbidden by middleware."""
        calls.append(True)

    invalid = [("read_skill_file", dict(skill="one", path=path))
               for path in ("/guide", "../two/guide", "C:/guide", "x\\guide", ".env", "binary", "scripts/a.py",
                            "vendor/lib.txt", "requirements.txt", "skill-package.json")]
    invalid += [("read_skill_file", dict(skill=name, path="guide")) for name in ("off", "two", "linked")]
    invalid += [("read_skill_file", '{"skill":"two","skill":"one","path":"guide"}')]

    @find_first(skills=("one", "two"))
    def respond(request):
        requests.append(json.loads(request.content))
        if len(requests) == 1:
            return invoke("Skill", skill="one")
        if len(requests) == 2:
            return batch([("Skill", {"skill": "two"}), *invalid, ("restricted", {})])
        if len(requests) == 3:
            return invoke("Skill", skill="one")
        return model_stream({"content": "done"}, "stop")

    business = replace(application, local_tools=(restricted,), bind=lambda run: RunHooks(middlewares=(Narrow(),)))
    with with_model(respond, business=business, AGENT_SKILLS_DIR=str(tmp_path)) as client:
        run = ask(client, "check")
        assert run["status"] == "completed", run
    assert not calls and "use-linked" not in str(requests)
    assert "out-of-scope" not in str(requests)
    results = [m for m in requests[2]["messages"] if m["role"] == "tool" and m["name"] == "read_skill_file"]
    assert len(results) == len(invalid)
    assert all(json.loads(m["content"]) == {"status": "unavailable"} for m in results)
    assert names(requests[2]) == {"read_skill_file"} and "use-one" not in str(requests[2]["messages"][0])
    # The first authorized selection remains visible, but the new selection was denied.
    assert str(requests[3]["messages"]).count("call restricted") == 1
    assert tool_result(requests[3]) == {"status": "unavailable"}


def test_summary_and_public_history_exclude_reads_and_retry_reselects(tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event
    from support.runs import replay, wait_run
    from .test_context_readback import invoke, directory_entries
    from .test_context_window import SMALL, is_summary, summary_response

    steps, summaries = [], []
    folder = package(tmp_path, "method")
    (folder / "guide").write_text("private-page" + "x" * 7700)
    enable(tmp_path, "method")

    pending = [find_response(skills=("method",))]

    def respond(request):
        body = json.loads(request.content)
        if is_summary(body):
            summaries.append(body)
            return summary_response("first-summary")
        if pending and len(steps) in (1, 5):
            return pending.pop()
        steps.append(body)
        if len(steps) == 1:
            return model_stream({"content": "previous" + "a" * 10000}, "stop")
        if len(steps) == 2:
            return invoke("Skill", skill="method")
        if len(steps) == 3:
            return invoke("read_skill_file", skill="method", path="guide")
        return model_stream({"content": "delivered"}, "stop")

    with with_model(respond, AGENT_SKILLS_DIR=str(tmp_path), **SMALL) as client:
        first = ask(client, "begin")
        sid = first["session_id"]
        path = "/api/sessions/" + sid
        cursor = client.get(path).json()["cursor"]
        with ThreadPoolExecutor(1) as pool:
            opened = Event()
            live = pool.submit(replay, client, sid, after=cursor, opened=opened, live=True)
            assert opened.wait(5)
            second = ask(client, "read", session_id=sid)
            assert second["status"] == "completed", second
            public = (live.result(), replay(client, sid, after=cursor), client.get(path).json(),
                      client.get("/api/app").json(), client.get("/api/runs/" + second["run_id"]).json())
        assert "delivered" in str(public)
        assert "private-page" in str(steps[3]) and "first-summary" in str(steps[3])
        assert directory_entries(steps[3])
        assert ask(client, "follow", session_id=sid)["status"] == "completed"
        package(tmp_path, "updated")
        enable(tmp_path, "updated")
        pending.append(find_response(skills=("updated",)))
        retry = client.post("/api/runs/" + second["run_id"] + "/retry").json()
        assert wait_run(client, retry["run_id"])["status"] == "completed"
    for item in (public, summaries, steps[4:]):
        assert all(marker not in str(item) for marker in ("read_skill_file", "private-page", "body-method", "guide"))
    assert "Skill" not in str(public) and "use-method" not in str(summaries)
    assert "delivered" in str(steps[4]) and "use-updated" in str(steps[5]) and "use-method" not in str(steps[5])
    assert all("read_skill_file" not in names(step) for step in steps[4:])


def test_script_resolution_requires_selected_enabled_python_under_scripts(tmp_path):
    import asyncio
    import pytest
    from app.framework.agentscope.skills.catalog import open_skills
    from app.framework.agentscope.skills.resources import resolve

    async def exercise():
        for name in ("preview", "execute"):
            folder = package(tmp_path, name)
            (folder / "scripts").mkdir()
            (folder / "scripts" / "run.py").write_bytes(b"pass")
            (folder / "scripts" / "run.txt").write_bytes(b"pass")
            (folder / "bad.py").write_bytes(b"pass")
        enable(tmp_path, "preview", {"name": "execute", "allow_scripts": True})
        async with open_skills(tmp_path, "attempt", app_id="test") as snapshot:
            with pytest.raises(ValueError):
                resolve(snapshot, "execute", "run.py", "script")
            snapshot.sent_selected = frozenset(snapshot.packages)
            for name, path in (("preview", "run.py"), ("execute", "../bad.py"), ("execute", "run.txt")):
                with pytest.raises(ValueError):
                    resolve(snapshot, name, path, "script")
            target = resolve(snapshot, "execute", "run.py", "script")
            assert target == snapshot.packages["execute"].root / "scripts/run.py"

    asyncio.run(exercise())


def test_recovery_only_reclaims_abandoned_copies_of_this_app(tmp_path):
    import asyncio
    import shutil
    from app.framework.agentscope.skills.catalog import open_skills, recover_skills

    async def exercise():
        package(tmp_path, "method")
        enable(tmp_path, "method")
        private = tmp_path / "private"
        async with open_skills(tmp_path, "run", app_id="example", private=private) as snapshot:
            folder = snapshot.packages["method"].root
            active = folder.parent.parent
            another = private / "other"
            another.mkdir()
            foreign = another / active.name
            shutil.copytree(active, foreign, ignore=shutil.ignore_patterns(".owner"))
            unmarked = active.parent / "attempt-unknown"
            unmarked.mkdir()
            await recover_skills(private, "example")
            assert folder.exists()
            obsolete = active.parent / "attempt-abandoned"
            shutil.copytree(active, obsolete, ignore=shutil.ignore_patterns(".owner"))
            (obsolete / ".owner").write_text("example")
        await recover_skills(private, "example")
        assert not obsolete.exists() and not active.exists()
        assert foreign.exists() and unmarked.exists()

    asyncio.run(exercise())


def test_failed_run_removes_snapshot_even_if_after_result_fails(tmp_path):
    from dataclasses import replace
    from app.bootstrap import application
    from app.extensions import RunHooks
    from .test_context_readback import invoke

    root = tmp_path / "skills"
    work = tmp_path / "work"
    package(root, "one")
    enable(root, "one")
    requests = []

    @find_first(skills=("one",))
    def respond(request):
        requests.append(json.loads(request.content))
        if len(requests) == 1:
            return invoke("Skill", skill="one")
        return model_stream({"content": "ok"}, "stop")

    seen = []

    async def fail(result):
        seen.extend((work / ".skill-runs").rglob("SKILL.md"))
        raise RuntimeError("archive failed")

    business = replace(application, bind=lambda run: RunHooks(after_result=fail))
    with with_model(respond, business=business, AGENT_WORKSPACE_DIR=str(work), AGENT_SKILLS_DIR=str(root)) as client:
        assert ask(client, "fail")["status"] == "failed"
        assert len(seen) == 1 and not seen[0].exists()
        assert (root / "one/SKILL.md").exists()


def test_directory_link_excludes_only_its_package(tmp_path):
    import asyncio
    import os
    from app.framework.agentscope.skills.catalog import open_skills

    async def exercise():
        target = package(tmp_path, "private")
        package(tmp_path, "safe")
        link = package(tmp_path, "unsafe") / "references"
        enable(tmp_path, "safe", "unsafe")
        if os.name == "nt":
            # A junction exercises reparse-point rejection without symlink privileges.
            import _winapi
            _winapi.CreateJunction(str(target), str(link))
        else:
            link.symlink_to(target, target_is_directory=True)
        try:
            async with open_skills(tmp_path, "run", app_id="test") as snapshot:
                assert set(snapshot.packages) == {"safe"}
        finally:
            if link.is_junction():
                link.rmdir()
            elif link.is_symlink():
                link.unlink()
        assert (target / "SKILL.md").exists()

    asyncio.run(exercise())
