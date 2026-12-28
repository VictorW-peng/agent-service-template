"""Local DeepSeek protocol and public outline through real run admission and persistence."""
import json
from dataclasses import replace

import pytest

from app.bootstrap import application
from support.knowledge import chunk, deployment, search_response, weknora
from support.runs import replay, streamed_reply, wait_run, with_model
from .test_thinking import ask

DIRECT = dict(MODEL_THINKING_PARAM="thinking.type")
OUTLINE = dict(**DIRECT, MODEL_THINKING_DESCRIPTION="public_outline",
               MODEL_GENERATION_PARAMS='{"thinking":{"type":"enabled"}}')
PRIVATE = {"reasoning_content": "PRIVATE_SENTINEL"}
PREFIX = "[思路] 先分组。\n[回答]\n"


@pytest.mark.parametrize("params,default", [
    ("{}", None), ('{"thinking":null}', None), ('{"thinking":{"type":"disabled"}}', False),
    ('{"thinking":{"type":"enabled"}}', True),
])
def test_direct_control(params, default):
    sent = []

    def model(request):
        body = json.loads(request.content)
        assert "chat_template_kwargs" not in body
        sent.append(body.get("thinking", "missing"))
        return streamed_reply({"content": "ok"})

    with with_model(model, **DIRECT, MODEL_GENERATION_PARAMS=params) as client:
        assert client.get("/api/app").json()["thinking_control"] == {"supported": True, "default_enabled": default}
        first = ask(client)
        path = "/api/runs/" + first["run_id"] + "/retry"
        for enabled in (True, False):
            retry = client.post(path, json={"thinking_enabled": enabled}).json()
            assert wait_run(client, retry["run_id"])["status"] == "completed"
        assert sent == [json.loads(params).get("thinking") or "missing", {"type": "enabled"}, {"type": "disabled"}]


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


def test_outline_is_separate_from_answer_and_next_turn(caplog):
    sent = []

    def model(request):
        sent.append(json.loads(request.content))
        if len(sent) == 1:
            return streamed_reply(PRIVATE, {"content": "[思"}, {"content": "路] 先分组。\r"},
                                  {"content": "\n[思路] 再称量。\n[回答]\n结论"})
        return streamed_reply(PRIVATE, {"content": "[思路] 分析本轮。\n[回答]\n追问"})

    with with_model(model, **OUTLINE) as client:
        run = ask(client)
        assert run["answer"] == "结论", run
        assert run["thinking"][0]["text"] == "先分组。\n再称量。\n"
        sid = run["session_id"]
        assert client.get("/api/sessions/" + sid).json()["runs"] == [run]
        assert "PRIVATE_SENTINEL" not in str((run, replay(client, sid), caplog.text))
        follow = ask(client, session_id=sid)
        assert follow["answer"] == "追问"
        assert follow["thinking"][0]["text"] == "分析本轮。\n"
    assert len(sent) == 2
    assert not sent[0].get("tools") and "[思路]" in str(sent[0]["messages"][0])
    assert "先分组" not in str(sent[1]) and "结论" in str(sent[1])


@pytest.mark.parametrize("chunks,expected,description", [
    ([{"content": PREFIX + "答案"}], "答案", "先分组。\n"),
    ([PRIVATE], "", ""),
    ([PRIVATE, {"content": "普通" + PREFIX}], "普通" + PREFIX, ""),
    ([PRIVATE, {"content": "[思路]  \n普通"}], "[思路]  \n普通", ""),
    ([PRIVATE, {"content": "[思"}, {"content": "想] x"}], "[思想] x", ""),
    ([PRIVATE, {"content": "[思"}, {}], "[思", ""),
    ([{**PRIVATE, "content": PREFIX + "答案"}], "答案", "先分组。\n"),
    ([PRIVATE, {"content": PREFIX}], "", "先分组。\n"),
    ([PRIVATE, {"content": PREFIX.rstrip()}, {}], "", "先分组。\n"),
    ([PRIVATE, {"content": "[思路] 一\n[思路] 二"}, {}], "", "一\n二\n"),
    ([PRIVATE, {"content": "[思路] 一\n[回"}, {"content": "答]\r\n" + PREFIX}], PREFIX, "一\n"),
    ([PRIVATE, {"content": "[思路] " + "球" * 339 + "\n答"}], "[思路] " + "球" * 339 + "\n答", ""),
    ([PRIVATE, {"content": "[思路] 一\n" * 5 + "答"}], "[思路] 一\n答", "一\n" * 4),
])
def test_prefix_boundaries(chunks, expected, description):
    calls = []

    def model(request):
        calls.append(request)
        return streamed_reply(*chunks)

    with with_model(model, **OUTLINE) as client:
        run = ask(client)
        assert run["answer"] == expected
        assert run["status"] == ("completed" if expected else "failed")
        assert [block["text"] for block in run["thinking"]] == ([] if description is None else [description])
        if len(chunks) == 1 and "content" in chunks[0] and "reasoning_content" not in chunks[0]:
            block = run["thinking"][0]
            assert block["kind"] == "outline" and "duration_ms" not in block
        assert "PRIVATE_SENTINEL" not in str(replay(client, run["session_id"]))
    assert len(calls) == 1


@pytest.mark.parametrize("case", ["off", "tools", "default", "middleware", "private"])
def test_restricted_request_cannot_claim_description(case):
    from app.extensions import RunHooks
    from support.runs import read_marker

    options = dict(OUTLINE)
    if case == "private":
        options["business"] = replace(application, prompts=replace(application.prompts, public_instructions=False))
    if case == "tools":
        options["business"] = replace(application, local_tools=(read_marker,))
    if case == "middleware":
        options["business"] = replace(application, bind=lambda run: RunHooks())
    if case == "default":
        options.pop("MODEL_THINKING_DESCRIPTION")

    def model(request):
        assert "[思路]" not in request.content.decode()
        return streamed_reply(PRIVATE, {"content": PREFIX + "答"})

    with with_model(model, **options) as client:
        run = ask(client, thinking_enabled=case != "off")
        assert run["answer"] == PREFIX + "答"
        assert run["thinking"][0]["text"] == ""


def test_private_instruction_change_requires_explicit_approval():
    from app.framework.agentscope.outline import public_role
    from app.framework.agentscope.service import compile_business_prompts

    changed = replace(compile_business_prompts(application), instructions="Private business rules")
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

    with with_model(respond, business=assistant(), **OUTLINE) as client:
        run = ask(client, input="A08?")
        assert len(queries) == 1 and run["answer"] == "已核对。"
        assert run["thinking"][0]["text"] == ""
        assert "A08 停机" not in str(replay(client, run["session_id"]))


def test_live_steps_before_answer_and_stop():
    import asyncio
    import time
    import httpx2 as httpx
    from support.runs import model_stream

    gates = [asyncio.Event(), asyncio.Event()]
    calls = []
    arrivals = {}

    class Controlled(httpx.AsyncByteStream):
        def __init__(self, question):
            self.question = question

        async def __aiter__(self):
            started = time.monotonic()
            yield model_stream(PRIVATE, None).content
            await asyncio.sleep(.04)
            arrivals[self.question] = time.monotonic() - started
            for gate, line in zip(gates, [self.question, "再称量"]):
                yield model_stream({"content": f"[思路] {line}\n"}, None).content
                await asyncio.wait_for(gate.wait(), 6)
            yield model_stream({"content": "[回答]\n正式答案"}, "stop").content

    def model(request):
        question = json.loads(request.content)["messages"][1]["content"][0]["text"]
        calls.append(question)
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, stream=Controlled(question))

    def wait_step(rid, expected):
        deadline = time.monotonic() + 4
        while time.monotonic() < deadline:
            run = client.get("/api/runs/" + rid).json()
            assert run["status"] in {"accepted", "running"} and not run["answer"]
            if run["thinking"] and run["thinking"][0]["text"] == expected:
                assert run["thinking"][0]["status"] == "active"
                return
            time.sleep(.02)
        pytest.fail("missing live step")

    with with_model(model, **OUTLINE) as client:
        one, two = [client.post("/api/runs", json={"input": q}).json()["run_id"] for q in ("小球分组", "另一题")]
        wait_step(one, "小球分组\n")
        wait_step(two, "另一题\n")
        assert client.post(f"/api/runs/{two}/stop").status_code == 202
        stopped = wait_run(client, two)
        assert stopped["status"] == "stopped" and "duration_ms" not in stopped["thinking"][0]
        client.portal.call(gates[0].set)
        wait_step(one, "小球分组\n再称量\n")
        client.portal.call(gates[1].set)
        run = wait_run(client, one)
        assert run["answer"] == "正式答案"
        assert 1 <= run["thinking"][0]["duration_ms"] <= arrivals["小球分组"] * 1000 + 50
        sid = run["session_id"]
        cursors = []
        events = replay(client, sid, cursors=cursors)
        ordered = [e for e in events if e["type"].startswith(("thinking.", "answer."))]
        assert [e["type"] for e in ordered] == [
            "thinking.started", "thinking.delta", "thinking.delta", "thinking.finished", "answer.delta"]
        assert len({(e["reply_id"], e["block_index"]) for e in ordered[:-1]}) == 1
        cursor = cursors[events.index(ordered[1])]
        assert [e["text"] for e in replay(client, sid, after=cursor) if e["type"] == "thinking.delta"] == ["再称量\n"]
        assert len(calls) == 2


def test_unrequested_tool_cannot_start_a_second_call():
    sent = []

    def model(request):
        sent.append(request)
        call = dict(index=0, id="forged", type="function", function=dict(name="read_context", arguments="{}"))
        return streamed_reply(PRIVATE, {"content": "[思路] 一\n"}, {"tool_calls": [call]}, finish="tool_calls")

    with with_model(model, **OUTLINE) as client:
        run = ask(client)
        assert run["status"] == "failed" and not run["tools"]
        assert len(sent) == 1 and not run["answer"]


@pytest.mark.parametrize("after", [0, 1])
def test_revoked_before_publication(monkeypatch, after):
    from app.framework.agentscope.events import active_attempt
    from app.framework.runtime.errors import AccessDenied
    from app.framework.runtime.run_access import BoundAccess

    original = BoundAccess.recheck

    async def revoke(self, **kwargs):
        attempt = active_attempt.get(None)
        if attempt and attempt.outline and not attempt.outline.closed and attempt.outline.lines == after:
            self.invalidate(AccessDenied)
        return await original(self, **kwargs)

    monkeypatch.setattr(BoundAccess, "recheck", revoke)
    with with_model(lambda req: streamed_reply(PRIVATE, {"content": "[思路] 待发。\n" + PREFIX + "正文"}), **OUTLINE) as client:
        run = ask(client)
        assert run["status"] == "failed"
        events = replay(client, run["session_id"])
        assert "access_revoked" in str(run)
        assert all(e["type"] not in {"thinking.delta", "thinking.finished", "answer.delta"} for e in events)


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
    with with_model(respond, **OUTLINE) as client:
        run = ask(client)
        assert run["answer"] == PREFIX + "答" and not run["thinking"][0]["text"]
    assert len(sent) == 1 and "[思路]" not in sent[0] and "hidden" not in sent[0]


def test_direct_control_rejected_for_formal_authentication():
    from app.extensions import AccessPolicy
    from support.access import TestAccess

    async def login(request):
        pytest.fail("formal authorization should never be reached")

    business = replace(application, access=AccessPolicy(resolve=login, decide=TestAccess().decide))
    with pytest.raises(ValueError, match="requires local development"):
        with with_model(None, business=business, AGENT_AUTH_MODE="required", **OUTLINE):
            pytest.fail("accepted a local protocol for formal authentication")


def test_template_deployment_supports_public_outline_and_retries():
    sent = []

    def model(request):
        body = json.loads(request.content)
        assert body["chat_template_kwargs"] == {"enable_thinking": True}
        assert "thinking" not in body
        sent.append(body["messages"])
        i = len(sent)
        return streamed_reply(PRIVATE, {"content": f"[思路] 步骤{i}。\n[回答]\n结论{i}。"})

    with with_model(model, MODEL_THINKING_PARAM="chat_template_kwargs.enable_thinking",
                    MODEL_THINKING_DESCRIPTION="public_outline") as client:
        session = {}
        runs = []
        for question in ("小球题", "第二种情况呢", "赛马题"):
            run = ask(client, input=question, thinking_enabled=True, **session)
            runs.append(run)
            session = {"session_id": run["session_id"]}
        retry = client.post("/api/runs/" + runs[1]["run_id"] + "/retry", json={"thinking_enabled": True})
        runs.append(wait_run(client, retry.json()["run_id"]))
    assert [r["thinking"][0]["text"] for r in runs] == [f"步骤{i}。\n" for i in range(1, 5)]
    assert len(sent) == 4
    assert "结论1。" in str(sent[1]) and "结论2。" in str(sent[2])
    assert "结论1。" in str(sent[3]) and "赛马题" not in str(sent[3])
    assert "步骤1。" not in str(sent) and "PRIVATE_SENTINEL" not in str(sent)


def test_two_tools_with_separate_plans_progress_and_answer():
    from app.extensions import ReadOnly, tool_policy
    from support.runs import find_response

    executed = []
    sent = []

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
            if page == 1:
                return streamed_reply({**PRIVATE, "content": "[思路] 先查第一页。\n", "tool_calls": [call]},
                                      finish="tool_calls")
            return streamed_reply({"content": "[思路] 再查第二页。\n[思"}, {"tool_calls": [call]},
                                  finish="tool_calls")
        return streamed_reply(PRIVATE, {"content": "[思路] 两页相加。\n[回答]\n共30条"})

    business = replace(application, local_tools=(page_total,), public_outline_tools=(page_total,))
    with with_model(model, business=business, **OUTLINE) as client:
        run = ask(client)
        assert run["status"] == "completed", run
        assert executed == [1, 2] and len(sent) == 4
        assert run["answer"] == "共30条"
        assert [b["text"] for b in run["thinking"]] == ["先查第一页。\n", "再查第二页。\n", "两页相加。\n"]
        assert [b["block_index"] for b in run["thinking"]] == [0, 1, 2]
        assert run["thinking"][1]["kind"] == "outline"
        events = replay(client, run["session_id"])
        assert "PRIVATE_SENTINEL" not in str((events, run))
        assert "先查第一页。" not in str(sent) and "已读取第" not in str(sent)
        assert all("[思路]" in str(body["messages"][0]) for body in sent[1:])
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
        assert follow["thinking"][0]["text"] == "两页相加。\n"
        assert len(sent) == 5 and "共30条" in str(sent[-1])


def test_compression_and_followups_never_replay_prefix():
    from .test_context_window import SMALL, is_summary, summary_response
    sent = []

    def model(request):
        body = json.loads(request.content)
        sent.append(body)
        if is_summary(body):
            return summary_response()
        if len(sent) == 1:
            return streamed_reply(PRIVATE, {"content": PREFIX + "x" * 17000})
        return streamed_reply(PRIVATE, {"content": "完成"})

    with with_model(model, **OUTLINE, **SMALL) as client:
        first = ask(client)
        assert first["thinking"][0]["text"] == "先分组。\n"
        for _ in range(3):
            run = ask(client, session_id=first["session_id"])
            assert run["answer"] == "完成" and not run["thinking"][0]["text"]
    assert any(is_summary(body) for body in sent)
    assert "PRIVATE_SENTINEL" not in str(sent) and "先分组。" not in str(sent)
    assert all("[思路]" not in str(body) for body in sent[1:])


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
    with with_model(model, business=business, **OUTLINE) as client:
        run = ask(client)
        assert run["answer"] == "完成"
        events = replay(client, run["session_id"])
        assert all(word not in str((run, events)) for word in ("hidden-value", "PRIVATE_SENTINEL"))
        assert len(sent) == 3
        if hidden:
            assert "hidden-value" in str(sent[2])
            assert not run["tools"][0].get("progress")
        else:
            assert run["thinking"][-1]["text"] == "工具已执行完成，正在整理结果。\n"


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

    with with_model(model, business=replace(application, local_tools=(fetch_pages,)), **OUTLINE) as client:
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


def test_outline_restart_and_older_plain_history():
    from fastapi.testclient import TestClient
    from app.bootstrap import create_app
    from support.runs import model_environment

    sent = []

    def model(request):
        sent.append(json.loads(request.content))
        return streamed_reply(PRIVATE, {"content": f"[思路] 轮{len(sent)}。\n[回答]\n答{len(sent)}"})

    with model_environment(model, **OUTLINE) as database:
        options = {}
        for i in range(1, 4):
            with TestClient(create_app(database=database)) as client:
                run = ask(client, **options)
                assert run["answer"] == f"答{i}"
                assert run["thinking"][0]["text"] == f"轮{i}。\n"
                options = dict(session_id=run["session_id"])
        assert "答1" in str(sent[-1]) and "轮1。" not in str(sent[-1])


def test_reverse_completion_keeps_progress_with_original_invocation():
    import asyncio
    from app.extensions import ReadOnly, report_tool_progress, tool_policy
    from support.runs import find_response

    done = asyncio.Event()
    calls = []

    @tool_policy(ReadOnly())
    async def load_page(page: int) -> str:
        """Look up one page."""
        await report_tool_progress("page", page)
        if page == 1:
            await asyncio.wait_for(done.wait(), 2)
            await asyncio.sleep(.05)
        else:
            done.set()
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

    with with_model(model, business=replace(application, local_tools=(load_page,)), **OUTLINE) as client:
        run = ask(client)
        assert calls == [2, 1]
        assert [t["output"] for t in run["tools"]] == ["页1", "页2"]
        assert [t["progress"][0]["text"] for t in run["tools"]] == ["已读取第 1 页", "已读取第 2 页"]
        events = replay(client, run["session_id"])
        assert [e["tool_call_id"] for e in events if e["type"] == "tool.finished"] == ["load1", "load0"]
