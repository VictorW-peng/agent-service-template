"""Call authorization, native stream and tool progress through real run admission and persistence."""
import json
from dataclasses import replace

import pytest

from app.bootstrap import application
from support.knowledge import chunk, deployment, search_response, weknora
from support.runs import replay, streamed_reply, wait_run, with_model
from .test_thinking import ask

DIRECT = dict(MODEL_THINKING_PARAM="thinking.type")
ROUTE = DIRECT
PRIVATE = {"reasoning_content": "PRIVATE_SENTINEL"}
PREFIX = "[思路] 先分组。\n[回答]\n"


@pytest.mark.parametrize("extra", [
    {"MODEL_GENERATION_PARAMS": '{"thinking":{"type":true}}'},
    {"MODEL_GENERATION_PARAMS": '{"thinking":{"type":"enabled","extra":1}}'},
    {"MODEL_GENERATION_PARAMS": '{"chat_template_kwargs":{"thinking":true}}'},
    {"business": replace(application, generation_extensions={"thinking": bool})},
    {"MODEL_THINKING_DESCRIPTION": "raw"},
])
def test_invalid_direct_configuration(extra):
    with pytest.raises(ValueError, match="MODEL_"):
        with with_model(None, **DIRECT, **extra):
            pytest.fail("accepted invalid deployment")


@pytest.mark.parametrize("case", ["off", "default", "middleware", "private"])
def test_restricted_request_cannot_claim_description(case):
    from app.extensions import RunHooks

    options = dict(ROUTE)
    if case == "private":
        options["business"] = replace(application, prompts=replace(application.prompts, public_instructions=False))
    if case == "middleware":
        options["business"] = replace(application, bind=lambda run: RunHooks())
    if case == "default":
        options.clear()
    if case == "off":
        options["MODEL_GENERATION_PARAMS"] = '{"thinking":{"type":"disabled"}}'

    def model(request):
        assert "[思路]" not in request.content.decode()
        return streamed_reply(PRIVATE, {"content": PREFIX + "答"})

    with with_model(model, **options) as client:
        run = ask(client)
        assert run["answer"] == PREFIX + "答"
        assert run["thinking"][0]["body_status"] == "status_only"


def test_private_instruction_change_requires_explicit_approval():
    from app.framework.agentscope.outline import public_role
    from app.framework.agentscope.service import compile_business_prompts
    from app.framework.prompts.bundle import replace_snapshot_resource

    compiled = compile_business_prompts(application)
    changed = replace(compiled, snapshot=replace_snapshot_resource(
        compiled.snapshot, "business.definition", "Private business rules"))
    assert not public_role(application.prompts, changed)
    assert public_role(replace(application.prompts, public_instructions=True), changed)


def test_retrieved_knowledge_does_not_allow_public_outline(deployment, weknora):
    from .test_knowledge_auto import assistant, configure

    configure(deployment)
    queries = weknora(search_response(chunk()))

    def respond(request):
        messages = json.loads(request.content)["messages"]
        assert "A08 停机" in str(messages) and "[思路]" not in str(messages)
        return streamed_reply(PRIVATE, {"content": "已核对。"})

    with with_model(respond, business=assistant(), **ROUTE) as client:
        run = ask(client, input="A08?")
        assert len(queries) == 1 and run["answer"] == "已核对。"
        assert run["thinking"][0]["body_status"] == "status_only"
        assert "A08 停机" not in str(replay(client, run["session_id"]))


def test_final_request_with_injected_messages_is_not_eligible(monkeypatch):
    from app.framework.agentscope import model

    verify = model.verified_request

    def contaminated(body, expected):
        assert verify(body, expected)
        body["messages"].append(dict(role="user", content="hidden"))
        return verify(body, expected)

    sent = []

    def respond(request):
        sent.append(request.content.decode())
        return streamed_reply(PRIVATE, {"content": PREFIX + "答"})

    monkeypatch.setattr(model, "verified_request", contaminated)
    with with_model(respond, **ROUTE) as client:
        run = ask(client)
        assert run["answer"] == PREFIX + "答" and not run["thinking"][0]["text"]
    assert len(sent) == 1 and "[思路]" not in sent[0] and "hidden" not in sent[0]


@pytest.mark.parametrize(("ledger", "change_arguments"), [(False, False), (True, False), (True, True)])
def test_two_tools_with_separate_plans_progress_and_answer(monkeypatch, ledger, change_arguments):
    import asyncio
    import httpx2
    from app.extensions import ReadOnly, tool_policy
    from app.framework.db import thinking
    from support.runs import find_response, model_stream

    # Compare the complete run and session projections at the same TTL.
    instant = thinking.now_ms()
    monkeypatch.setattr(thinking, "now_ms", lambda: instant)
    executed = []
    sent = []
    received = {text: asyncio.Event() for text in ("step-1", "step-2", "sum")}

    def gated(text, delta, finish):
        class Stream(httpx2.AsyncByteStream):
            async def __aiter__(self):
                yield model_stream({"reasoning_content": text}, None).content
                # Neither the tool call nor the answer is available to the
                # backend until its preceding native delta reaches the reader.
                await asyncio.wait_for(received[text].wait(), 3)
                yield model_stream(delta, finish).content
        return httpx2.Response(200, headers={"content-type": "text/event-stream"}, stream=Stream())

    def acknowledge(frame):
        if frame["type"] == "thinking.delta":
            received[frame["text"]].set()

    if change_arguments:
        from app.framework.agentscope.context import window
        prepare = window.prepare

        async def change_after_dispatch(*args, **kwargs):
            messages, tools, choice = await prepare(*args, **kwargs)
            for message in messages:
                for block in message.content:
                    if block.type == "tool_call" and block.name == "page_total":
                        block.input = '{"page": 99}'
            return messages, tools, choice

        monkeypatch.setattr(window, "prepare", change_after_dispatch)

    @tool_policy(ReadOnly())
    async def page_total(page: int) -> str:
        """Read a public page."""
        from app.extensions import report_tool_progress
        executed.append(page)
        await report_tool_progress("page", page)
        await report_tool_progress("page", page)
        return f"共{page * 10}条"

    def model(request):
        sent.append(json.loads(request.content))
        if len(sent) == 1:
            return find_response("page_total")
        page = len(sent) - 1
        if page <= 2:
            call = dict(index=0, id=f"q{page}", type="function",
                        function=dict(name="page_total", arguments=json.dumps(dict(page=page))))
            if not change_arguments:
                return gated(f"step-{page}", {"tool_calls": [call]}, "tool_calls")
            return streamed_reply({"reasoning": f"step-{page}", "tool_calls": [call]}, finish="tool_calls")
        if page == 3 and not change_arguments:
            return gated("sum", {"content": "共30条"}, "stop")
        return streamed_reply({"reasoning_content": "sum"}, {"content": "共30条"})

    business = replace(application, local_tools=(page_total,), public_thinking_tools=(page_total,))
    if ledger:
        from app.business.tooling import bind_tooling, list_in_use_tooling
        business = replace(business, local_tools=(page_total, list_in_use_tooling), bind=bind_tooling(None))
    with with_model(model, business=business, **ROUTE) as client:
        ids = client.post("/api/runs", json={"input": "hello"}).json()
        replay(client, ids["session_id"], live=True, on_frame=acknowledge)
        run = wait_run(client, ids["run_id"])
        assert run["status"] == "completed", run
        assert executed == [1, 2] and len(sent) == 4
        assert run["answer"] == "共30条"
        if change_arguments:
            assert '{"page": 99}' in str(sent[2]["messages"])
            assert [b["body_status"] for b in run["thinking"]] == ["available", "status_only", "status_only"]
            assert [e["text"] for e in replay(client, run["session_id"]) if e["type"] == "thinking.delta"] == ["step-1"]
            return
        assert [b["body_status"] for b in run["thinking"]] == ["available"] * 3
        events = replay(client, run["session_id"])
        assert [e["text"] for e in events if e["type"] == "thinking.delta"] == ["step-1", "step-2", "sum"]
        assert "step-1" not in str(sent) and "已读取第" not in str(sent)
        assert all("[思路]" not in str(body["messages"][0]) for body in sent[1:])
        for page, tool in enumerate(run["tools"], 1):
            assert tool["output"] == f"共{page * 10}条"
            assert [item["text"] for item in tool["progress"]] == [f"已读取第 {page} 页"]
            items = [e for e in events if e.get("invocation_id") == tool["invocation_id"]]
            assert items[0]["type"] == "tool.started" and items[-1]["type"] == "tool.finished"
            progress, = [e for e in items if "progress_text" in e]
            assert progress["progress_text"] == tool["progress"][0]["text"] and "output" not in progress
            assert run["thinking"][page - 1]["start_seq"] < tool["start_seq"] < run["thinking"][page]["start_seq"]
        assert client.get("/api/sessions/" + run["session_id"]).json()["runs"] == [run]
        follow = ask(client, session_id=run["session_id"])
        assert follow["thinking"][0]["body_status"] == "available"
        assert len(sent) == 5 and "共30条" in str(sent[-1])


@pytest.mark.parametrize("hidden", [True, False])
def test_unapproved_tool_never_authorizes_model_descriptions(hidden):
    from app.extensions import ReadOnly, ToolResultRule, report_tool_progress, tool_policy
    from support.runs import find_response

    @tool_policy(ReadOnly())
    async def lookup() -> str:
        """Read a value."""
        await report_tool_progress("items", 1)
        return "hidden-value" if hidden else "ok"

    sent = []

    def model(request):
        body = json.loads(request.content)
        sent.append(body)
        assert "[思路]" not in str(body)
        if len(sent) == 1:
            return find_response("lookup")
        if len(sent) == 2:
            return streamed_reply(dict(tool_calls=[dict(index=0, id="x", type="function",
                                  function=dict(name="lookup", arguments="{}"))]), finish="tool_calls")
        return streamed_reply(PRIVATE, {"content": "完成"})

    business = replace(application, local_tools=(lookup,),
                       tool_results={lookup: ToolResultRule(model=lambda run, raw: raw)} if hidden else {})
    with with_model(model, business=business, **ROUTE) as client:
        run = ask(client)
        assert run["answer"] == "完成"
        events = replay(client, run["session_id"])
        assert all(word not in str((run, events)) for word in ("hidden-value", "PRIVATE_SENTINEL"))
        assert len(sent) == 3
        if hidden:
            assert "hidden-value" in str(sent[2])
            assert not run["tools"][0].get("progress")
        else:
            assert run["thinking"][-1]["body_status"] == "status_only"


def test_limit_and_replay_progress_without_reexecuting_tool():
    from app.extensions import ReadOnly, report_tool_progress, tool_policy
    from support.runs import find_response

    executed = []
    sent = []

    @tool_policy(ReadOnly())
    async def fetch_pages() -> str:
        """Return a public value."""
        executed.append(True)
        for i in range(1, 68):
            await report_tool_progress("page", i)
        return "汇总"

    def model(request):
        sent.append(request)
        if len(sent) == 1:
            return find_response("fetch_pages")
        if len(sent) == 2:
            return streamed_reply(dict(tool_calls=[dict(index=0, id="f", type="function",
                                  function=dict(name="fetch_pages", arguments="{}"))]), finish="tool_calls")
        return streamed_reply({"content": "已完成"})

    with with_model(model, business=replace(application, local_tools=(fetch_pages,)), **ROUTE) as client:
        run = ask(client)
        tool, = run["tools"]
        assert tool["status"] == "success" and tool["output"] == "汇总"
        assert len(tool["progress"]) == 64
        sid = run["session_id"]
        cursors = []
        events = replay(client, sid, cursors=cursors)
        for seq in (45, 48):
            assert replay(client, sid, after=f"{sid}:{seq}") == events[seq:]
        assert len(executed) == 1 and len(sent) == 3


def test_reverse_completion_keeps_progress_with_original_invocation():
    import asyncio
    from app.extensions import ReadOnly, report_tool_progress, tool_policy
    from support.runs import find_response
    from support.store_fixture import instrument_development_runs

    done = asyncio.Event()
    calls = []

    @tool_policy(ReadOnly())
    async def load_page(page: int) -> str:
        """Look up one page."""
        await report_tool_progress("page", page)
        if page == 1:
            await asyncio.wait_for(done.wait(), 2)
        calls.append(page)
        return f"页{page}"

    sent = []

    def model(request):
        sent.append(request)
        if len(sent) == 1:
            return find_response("load_page")
        if len(sent) == 2:
            return streamed_reply({"tool_calls": [
                dict(index=i, id=f"load{i}", type="function",
                     function=dict(name="load_page", arguments=json.dumps({"page": i + 1})))
                for i in range(2)]}, finish="tool_calls")
        return streamed_reply({"content": "完成"})

    with with_model(model, business=replace(application, local_tools=(load_page,)), **ROUTE) as client:
        store = instrument_development_runs(client.app.state.runs).store
        append = store.append

        async def observe(rid, kind, data, **kwargs):
            result = await append(rid, kind, data, **kwargs)
            if kind == "tool.finished" and data["tool_call_id"] == "load1":
                done.set()
            return result

        store.append = observe
        run = ask(client)
        assert calls == [2, 1]
        assert [t["output"] for t in run["tools"]] == ["页1", "页2"]
        assert [t["progress"][0]["text"] for t in run["tools"]] == ["已读取第 1 页", "已读取第 2 页"]
        events = replay(client, run["session_id"])
        assert [e["tool_call_id"] for e in events if e["type"] == "tool.finished"] == ["load1", "load0"]
