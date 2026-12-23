"""Observe actual model requests, not the server-side registry."""
import json
from dataclasses import replace

from agentscope.middleware import MiddlewareBase
from agentscope.tool import ToolChoice

from app.bootstrap import application
from app.extensions import ReadOnly, RunHooks, tool_policy
from support.runs import find_response, model_stream, replay, run_metrics, with_model
from .test_context_readback import invoke, tool_result
from .test_context_window import SMALL, ask
from .test_local_skills import enable, names, package

DISCOVER = "discover_capabilities"


def scripted(requests, *steps):
    def respond(request):
        body = json.loads(request.content)
        requests.append(body)
        if len(requests) <= len(steps):
            return steps[len(requests) - 1]()
        return model_stream({"content": "OK"}, "stop")
    return respond


def test_greeting_cost_is_independent_of_catalog_and_prior_discovery(tmp_path):
    requests = []
    package(tmp_path, "wafer-check")
    enable(tmp_path, "wafer-check")
    with with_model(scripted(requests), AGENT_SKILLS_DIR=str(tmp_path), **SMALL) as client:
        sid = ask(client, "tes")["session_id"]
        extra = [f"unrelated-{i}" for i in range(32)]
        for name in extra:
            package(tmp_path, name)
        enable(tmp_path, "wafer-check", *extra)
        assert ask(client, "你好", session_id=sid)["status"] == "completed"
        assert ask(client, "tes")["status"] == "completed"
    def make_tool(index):
        @tool_policy(ReadOnly())
        def lookup():
            raise AssertionError("No business action expected")

        lookup.__name__ = lookup.__qualname__ = f"lookup_{index}"
        lookup.__doc__ = f"catalog-only-{index} " * 100
        return lookup

    business = replace(application, local_tools=tuple(make_tool(i) for i in range(32)))
    with with_model(scripted(requests), business=business, AGENT_SKILLS_DIR=str(tmp_path), **SMALL) as client:
        assert ask(client, "tes")["status"] == "completed"
    assert len(requests) == 4
    assert all(names(r) == {DISCOVER} and r["tools"] == requests[0]["tools"] for r in requests)
    assert all(word not in str(requests) for word in ("wafer-check", "unrelated-", "read_skill_file", "catalog-only-"))
    assert requests[0]["messages"][0] == requests[2]["messages"][0] == requests[3]["messages"][0]


def test_browse_does_not_activate_and_guessed_package_is_denied(tmp_path):
    requests = []
    packages = [f"method-{i}" for i in range(7)]
    for name in packages:
        package(tmp_path, name)
    enable(tmp_path, *packages)
    model = scripted(requests,
                     lambda: invoke(DISCOVER, mode="list", kind="skill"),
                     lambda: invoke(DISCOVER, mode="list", kind="skill", page=2),
                     lambda: invoke("Skill", skill="method-6"),
                     lambda: find_response(skills=("method-0",)),
                     lambda: invoke("Skill", skill="method-6"),
                     lambda: invoke("Skill", skill="method-0"))
    with with_model(model, AGENT_SKILLS_DIR=str(tmp_path)) as client:
        first = ask(client, "浏览方法，再按任务查找")
        assert first["status"] == "completed"
        summary, steps = run_metrics(client, first["run_id"])
        models = [s for s in steps if s.kind == "model"]
        discoveries = [s for s in steps if s.kind == "discovery"]
        assert summary.model_calls == len(models) == len(requests) == 7
        assert [m.resources["model_call_seq"] for m in models] == list(range(1, 8))
        assert [(s.resources, s.status) for s in discoveries] == [
            ({"mode": "list"}, "listed"), ({"mode": "list"}, "listed"),
            ({"mode": "find", "skill_matches": ["method-0"]}, "matched")]
        assert [s.parent_step_id for s in discoveries] == [models[i].step_id for i in (0, 1, 3)]
        assert all(s.duration_ms >= 0 for s in discoveries)
        sid = first["session_id"]
        assert ask(client, "你好", session_id=sid)["status"] == "completed"
        public = str((replay(client, sid), client.get(f"/api/sessions/{sid}").json(), client.get("/api/app").json()))
    assert [names(r) for r in requests[:4]] == [{DISCOVER}] * 4
    assert [i["name"] for r in requests[1:3] for i in tool_result(r)["items"]] == packages
    assert tool_result(requests[3]) == tool_result(requests[5]) == {"status": "unavailable"}
    assert "Skill" in names(requests[4]) and "method-6" not in str(requests[4]["messages"][0])
    assert "body-method-0" in str(requests[6]) and "body-method-6" not in str(requests)
    assert names(requests[7]) == {DISCOVER} and "method-" not in str(requests[7])
    assert all(word not in public for word in (DISCOVER, "method-", "read_skill_file"))


def test_find_by_intent_and_switch_candidates_without_cross_grant(tmp_path):
    requests, calls = [], []

    @tool_policy(ReadOnly())
    def docs_lookup(topic: str):
        """查询 LangGraph 开发文档与 API。"""
        calls.append(topic)
        return "docs result"

    package(tmp_path, "wafer-check")
    (tmp_path / "wafer-check" / "SKILL.md").write_text(
        "---\nname: wafer-check\ndescription: 按本地规范核对 A08 晶圆偏移\n---\nFLOW", encoding="utf-8")
    enable(tmp_path, "wafer-check")
    business = replace(application, local_tools=(docs_lookup,))
    model = scripted(requests,
                     lambda: invoke(DISCOVER, mode="find", query="A08 晶圆偏移"),
                     lambda: invoke(DISCOVER, mode="find", query="LangGraph API"),
                     lambda: invoke("docs_lookup", topic="LangGraph"),
                     lambda: invoke(DISCOVER, mode="find", query="unknown-object"),
                     lambda: invoke(DISCOVER, mode="find", query="unknown-object"))
    with with_model(model, business=business, AGENT_SKILLS_DIR=str(tmp_path)) as client:
        run = ask(client, "你好，先查 A08 晶圆的量测方法，再查开发文档")
    assert run["status"] == "completed" and calls == ["LangGraph"]
    assert names(requests[0]) == {DISCOVER}
    assert "wafer-check" in str(requests[1]["messages"][0]) and "docs_lookup" not in str(requests[1])
    assert names(requests[2]) == {DISCOVER, "docs_lookup"}
    assert "wafer-check" not in str(requests[2]) and "开发文档与 API" not in str(requests[2]["messages"][0])
    assert names(requests[4]) == {DISCOVER} and tool_result(requests[4])["status"] == "not_found"
    assert tool_result(requests[5])["status"] == "unchanged"
    assert DISCOVER not in names(requests[5])


def test_same_response_cannot_use_new_candidate_or_bypass_revocation():
    calls, requests = [], []

    @tool_policy(ReadOnly())
    def lookup():
        """Get device readings."""
        calls.append(True)
        return "actual result"

    def parallel():
        batch = [
            dict(index=i, id=f"call-{i}", type="function", function=dict(name=name, arguments=json.dumps(args)))
            for i, (name, args) in enumerate([(DISCOVER, {"mode": "find", "query": "lookup"}), ("lookup", {})])
        ]
        return model_stream({"role": "assistant", "tool_calls": batch}, "tool_calls")

    class Narrow(MiddlewareBase):
        async def on_model_call(self, agent, input_kwargs, next_handler):
            if len(requests) >= 2:
                return await next_handler(tool_choice=ToolChoice(mode="none"))
            return await next_handler()

    business = replace(application, local_tools=(lookup,), bind=lambda run: RunHooks(middlewares=(Narrow(),)))
    model = scripted(requests, parallel, lambda: invoke(DISCOVER, mode="list"), lambda: invoke("lookup"))
    with with_model(model, business=business) as client:
        run = ask(client, "Get device readings")
    assert run["status"] == "completed" and not calls
    assert names(requests[1]) == {DISCOVER, "lookup"}
    assert not names(requests[2]) and "Get device readings." not in str(requests[2])


def test_optional_definition_drops_before_history_is_compressed():
    requests = []

    @tool_policy(ReadOnly())
    def lookup():
        """Get current measurement."""

    @tool_policy(ReadOnly())
    def large():
        pass

    large.__doc__ = "unused-detail " * 1200
    model = scripted(requests, lambda: model_stream({"content": "earlier answer"}, "stop"),
                     lambda: find_response("lookup", "large"), lambda: find_response("large"))
    business = replace(application, local_tools=(lookup, large))
    with with_model(model, business=business, **SMALL) as client:
        first = ask(client, "tes")
        run = ask(client, "check", session_id=first["session_id"])
        assert run["status"] == "completed"
        summary, steps = run_metrics(client, run["run_id"])
        assert summary.model_calls == len(requests) - 1 == 3
        assert not any(s.kind == "compression" for s in steps)
    assert len(requests) == 4
    assert names(requests[2]) == {DISCOVER, "lookup"}
    assert tool_result(requests[2])["status"] == "deferred"
    assert "earlier answer" in str(requests[2]) and "unused-detail" not in str(requests[:3])
    assert names(requests[3]) == {DISCOVER, "large"}
    assert tool_result(requests[3])["status"] == "matched"


def test_follow_up_restarts_from_authorized_catalog_even_when_messages_repeat(tmp_path):
    requests = []
    for name in ("previous", "current"):
        package(tmp_path, name)
    enable(tmp_path, "previous")
    model = scripted(requests, lambda: find_response(skills=("previous",)),
                     lambda: model_stream({"content": "OK"}, "stop"),
                     lambda: find_response(skills=("current",)),
                     lambda: model_stream({"content": "OK"}, "stop"))
    with with_model(model, AGENT_SKILLS_DIR=str(tmp_path)) as client:
        sid = ask(client, "核对 A08")["session_id"]
        enable(tmp_path, "current")
        assert ask(client, "换成 A09", session_id=sid)["status"] == "completed"
        enable(tmp_path)
        assert ask(client, "再查一次", session_id=sid)["status"] == "completed"
    assert "use-previous" in str(requests[1]) and "use-previous" not in str(requests[2:])
    assert names(requests[2]) == {DISCOVER} and "use-current" in str(requests[3])
    assert not names(requests[4]) and "use-current" not in str(requests[4])
