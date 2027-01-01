"""Private readback through HTTP, SSE and the real SDK, with a scripted model endpoint."""

import pytest
import json
import re
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from threading import Event

from app.bootstrap import application
from app.extensions import ReadOnly, ToolResultRule, tool_policy
from support.runs import find_first, find_response, model_stream, replay, run_metrics, with_model
from support.tool_audit import audit_rows
from .test_context_window import SMALL, ask, is_summary, request_size, summary_response


def invoke(name, **args):
    call = dict(index=0, id="same", type="function", function=dict(name=name, arguments=json.dumps(args)))
    return model_stream({"role": "assistant", "tool_calls": [call]}, "tool_calls")


def tool_result(body):
    return json.loads(next(msg["content"] for msg in reversed(body["messages"]) if msg["role"] == "tool"))


def directory_entries(body):
    directory = next(m for m in body["messages"] if "历史引用" in str(m))
    return json.loads(directory["content"][0]["text"].split("核对依据")[1])


def reference(body):
    return re.search(r'"ref":"([0-9a-f]{32})"', str(body["messages"])).group(1)


def test_read_one_whole_record_now_and_on_followup_without_public_calls():
    requests, calls, pages = [], [], []
    rows = [{"id": "other-row", "details": "x" * 17000}, {"id": "requested", "x": -1.02}]

    @tool_policy(ReadOnly())
    def measure():
        """Get readings."""
        calls.append(1)
        return dict(rows=rows, secret="raw-only")

    @find_first("measure")
    def respond(request):
        body = json.loads(request.content)
        if is_summary(body):
            return summary_response()
        requests.append(body)
        if len(requests) == 1:
            return invoke("measure")
        if len(requests) in (2, 4):
            return invoke("read_context", ref=reference(body), start=1, count=3)
        pages.append(tool_result(body))
        return model_stream({"content": "ok"}, "stop")

    rule = ToolResultRule(model=lambda run, raw: {"rows": raw["rows"]}, public=lambda run, raw: "public-only")
    agent = application.agent.model_copy(deep=True)
    agent.chat_config.context_config.tool_result_limit = 7000
    business = replace(application, agent=agent, local_tools=(measure,), tool_results={measure: rule})
    with with_model(respond, business=business, **SMALL) as client:
        first = ask(client, "measure")
        assert first["status"] == "completed", first
        sid = first["session_id"]
        path = "/api/sessions/" + sid
        cursor = client.get(path).json()["cursor"]
        with ThreadPoolExecutor(1) as pool:
            opened = Event()
            live = pool.submit(replay, client, sid, after=cursor, opened=opened, live=True)
            assert opened.wait(5)
            follow = ask(client, "again", session_id=sid)
            assert follow["status"] == "completed"
            events = live.result(), replay(client, sid, after=cursor)
        public = (events, client.get(path).json(), client.get("/api/app").json())
        for run in (first, follow):
            summary, steps = run_metrics(client, run["run_id"])
            read, = [s for s in steps if s.kind == "readback"]
            models = [s for s in steps if s.kind == "model"]
            assert summary.model_calls == len(models)
            assert read.parent_step_id == models[-2].step_id
            assert read.status == "ok" and read.duration_ms >= 0
            assert not read.resources
        assert [row["tool_name"] for row in audit_rows(client)] == ["measure"]
        assert "public-only" in str(public)
        assert all(s not in str(public) for s in ("read_context", "requested", "other-row", "raw-only"))
    assert len(pages) == 2 and pages[0] == pages[1] and calls == [1]
    page = pages[0]
    assert page["origin"] == ["local", "measure"] and page["observed_at"]
    assert page == dict(status="ok", origin=page["origin"], observed_at=page["observed_at"],
                        unit="row", ref=reference(requests[1]), start=1, returned=1, total=2,
                        partial=True, data=rows[1:])
    assert "read_context" not in str(requests[0])
    assert "requested" not in str(requests[3])
    assert all("other-row" not in str(body) and "raw-only" not in str(body) and "public-only" not in str(body)
               and request_size(body) <= 28000 for body in requests)


def test_window_shrinks_pages_and_never_splits_a_large_json_row():
    requests = []
    rows = [{"id": "aaa", "x": "a" * 13500}, {"id": "bbb", "x": "b" * 13500},
            {"id": "oversize", "x": "c" * 27500}]

    @tool_policy(ReadOnly())
    def records():
        """Get records."""
        return rows

    @find_first("records")
    def respond(request):
        body = json.loads(request.content)
        requests.append(body)
        if len(requests) == 1:
            return invoke("records")
        if len(requests) == 2:
            return invoke("read_context", ref=reference(body), start=0, count=3)
        if len(requests) == 3:
            return invoke("read_context", ref=reference(body), start=2, count=1)
        return model_stream({"content": "ok"}, "stop")

    agent = application.agent.model_copy(deep=True)
    agent.chat_config.context_config.tool_result_limit = 24000
    business = replace(application, agent=agent, local_tools=(records,),
                       tool_results={records: ToolResultRule(model=lambda run, raw: raw)})
    with with_model(respond, business=business, **SMALL) as client:
        run = ask(client, "results")
        assert run["status"] == "completed", run["error"]
    page = tool_result(requests[2])
    assert page["returned"] == 1 and page["partial"] and page["data"] == rows[:1]
    assert tool_result(requests[3]) == {"status": "item_too_large"}
    assert all(request_size(body) <= 28000 for body in requests)


def test_literal_truncation_markers_preserve_original_text_and_completeness():
    requests = []
    marker = "\n<<<TRUNCATED>>>\noriginal\n\n[结果已截断，内容不完整。]"
    value = "x" * 17500 + marker

    @tool_policy(ReadOnly())
    def logs():
        """Read an unmodified value."""
        return value

    @find_first("logs")
    def respond(request):
        body = json.loads(request.content)
        requests.append(body)
        if len(requests) == 1:
            return invoke("logs")
        if len(requests) == 2:
            return invoke("read_context", ref=reference(body), start=17500, count=len(marker))
        return model_stream({"content": "ok"}, "stop")

    agent = application.agent.model_copy(deep=True)
    agent.chat_config.context_config.tool_result_limit = 8000
    business = replace(application, agent=agent, local_tools=(logs,),
                       tool_results={logs: ToolResultRule(model=lambda run, raw: raw)})
    with with_model(respond, business=business, **SMALL) as client:
        assert ask(client, "read")["status"] == "completed"
    assert directory_entries(requests[1])[0]["truncated"] is False
    assert tool_result(requests[2])["data"] == marker


def test_legacy_text_crosses_segments_and_unseen_tail_is_not_saved():
    requests, calls = [], []
    text = "文" * 4077 + "\n<<<TRUNCATED>>>\n" + "🔬片段测试" + "字" * 22000 + "unseen-tail"

    @tool_policy(ReadOnly())
    def logbook() -> str:
        """Get logs."""
        calls.append(1)
        return text

    @find_first("logbook")
    def respond(request):
        body = json.loads(request.content)
        requests.append(body)
        if len(requests) == 1:
            return invoke("logbook")
        if len(requests) == 2:
            return invoke("read_context", ref=reference(body), start=4094, count=5)
        return model_stream({"content": "ok"}, "stop")

    agent = application.agent.model_copy(deep=True)
    agent.chat_config.context_config.tool_result_limit = 8500
    business = replace(application, agent=agent, local_tools=(logbook,))
    with with_model(respond, business=business, **SMALL) as client:
        run = ask(client, "read")
        assert run["status"] == "completed", run["error"]
    assert calls == [1]
    assert directory_entries(requests[1])[0]["truncated"] is True
    page = tool_result(requests[2])
    assert page["unit"] == "char" and page["data"] == text[4094:4099]
    assert 4099 < page["total"] < len(text) and page["partial"]
    assert "unseen-tail" not in str(requests)


def test_authorization_rechecked_for_each_page_and_forged_calls_fail_closed():
    from app.extensions import ContextPolicy
    from .test_context_retention import Device

    requests, checks, refs, results = [], [], [], []
    access = "allowed"

    async def authorize(request, obj):
        async def recheck(target):
            if access == "denied-session" and target.scope == "session":
                return False
            if target.start is not None:
                checks.append(target)
                if access == "revoked":
                    return False
            return True
        if access != "missing":
            return recheck

    @tool_policy(ReadOnly())
    def lookup():
        """Observation."""
        return {"rows": [{"detail": "private-data" + "x" * 17500}]}

    @find_first("lookup")
    def respond(request):
        body = json.loads(request.content)
        requests.append(body)
        if len(requests) == 1:
            return invoke("lookup")
        if len(requests) == 2:
            refs.append(reference(body))
        if len(requests) >= 3 and body["messages"][-1]["role"] == "tool":
            results.append(tool_result(body))
            return model_stream({"content": "done"}, "stop")
        ref = {"unknown": "f" * 32, "path": "../../temp"}.get(access, refs[0])
        return invoke("read_context", ref=ref, start=0, count=1)

    agent = application.agent.model_copy(deep=True)
    agent.chat_config.context_config.tool_result_limit = 8000
    business = replace(application, agent=agent, local_tools=(lookup,), context=ContextPolicy(Device, authorize),
                       tool_results={lookup: ToolResultRule(model=lambda run, raw: raw)})
    with with_model(respond, business=business, **SMALL) as client:
        options = dict(context={"device": "A"})
        access = "revoked"
        first = ask(client, "load", **options)
        assert first["status"] == "completed", first["error"]
        assert checks and checks[-1].source == ("local", "lookup") and checks[-1].context == options["context"]
        sid = first["session_id"]
        for access in ("unknown", "path", "wrong", "missing", "session", "denied-session"):
            run = ask(client, "read", **({} if access == "session" else dict(session_id=sid)),
                      context={"device": "B" if access == "wrong" else "A"})
            assert run["status"] == "completed", (access, run["error"])
        assert all("private-data" not in str(body) for body in requests)
        assert results == [{"status": "unavailable"}] * 7
        assert "read_context" not in str(client.get("/api/sessions/" + sid).json())


def archive_app(bind, calls):
    from .test_structured_results import DEVICE

    @tool_policy(ReadOnly())
    def records():
        """Collect rows."""
        calls.append(1)
        return [{"detail": "z" * 17500}, {"id": "verified"}]

    agent = application.agent.model_copy(deep=True)
    agent.chat_config.context_config.tool_result_limit = 8000
    return replace(application, agent=agent, bind=bind, output_types=(DEVICE,), local_tools=(records,),
                   tool_results={records: ToolResultRule(model=lambda run, raw: raw)})


def crash_before_commit(directory, sid, output):
    import os
    import tempfile
    from app.extensions import RunHooks
    from support.runs import structured_call

    tempfile.tempdir = str(directory)
    refs, calls = [], []

    @find_first("records")
    def respond(request):
        body = json.loads(request.content)
        if "已卸载" not in str(body):
            return invoke("records")
        refs.append(reference(body))
        call = structured_call({"device_id": "pending"})
        return model_stream({"role": "assistant", "tool_calls": [call]}, "tool_calls")

    def bind(run):
        async def archive(result):
            output.send((run.run_id, refs, calls))
            os._exit(42)
        return RunHooks(after_result=archive)

    with with_model(respond, business=archive_app(bind, calls), default_storage=True,
                    AGENT_WORKSPACE_DIR=str(directory), **SMALL) as client:
        ask(client, "crash", session_id=sid, output_type="device_status")


def test_restart_does_not_publish_interrupted_failed_or_stopped_fragments(tmp_path):
    import asyncio
    import multiprocessing
    from app.extensions import RunHooks
    from support.runs import structured_call, wait_run

    workspace = dict(default_storage=True, AGENT_WORKSPACE_DIR=str(tmp_path), **SMALL)
    with with_model(lambda _: model_stream({"content": "old-answer"}, "stop"), **workspace) as client:
        first = ask(client, "base")
        sid = first["session_id"]
    ctx = multiprocessing.get_context("spawn")
    receive, output = ctx.Pipe(duplex=False)
    child = ctx.Process(target=crash_before_commit, args=(tmp_path, sid, output))
    child.start()
    try:
        child.join(60)
        assert child.exitcode == 42
        interrupted, refs, calls = receive.recv()
        assert len(refs) == len(calls) == 1
    finally:
        if child.is_alive():
            child.kill()
            child.join()
        child.close()
        receive.close()
        output.close()

    blocked = Event()
    requests = []

    def bind(run):
        async def archive(result):
            if run.input == "stop":
                blocked.set()
                await asyncio.Event().wait()
            if run.input == "fail":
                raise RuntimeError("required archive failed")
        return RunHooks(after_result=archive)

    @find_first("records", before=(1, 3))
    def respond(request):
        body = json.loads(request.content)
        requests.append(body)
        if len(requests) <= 4:
            if len(requests) % 2:
                return invoke("records")
            refs.append(reference(body))
            call = structured_call({"device_id": "pending"})
            return model_stream({"role": "assistant", "tool_calls": [call]}, "tool_calls")
        if len(requests) <= 7:
            return invoke("read_context", ref=refs[len(requests) - 5], start=1, count=1)
        return model_stream({"content": "ok"}, "stop")

    with with_model(respond, business=archive_app(bind, calls), **workspace) as client:
        assert requests == [] and calls == [1]
        run = client.get("/api/runs/" + interrupted).json()
        assert run["status"] == "interrupted" and run["structured_output"] is None
        failed = ask(client, "fail", session_id=sid, output_type="device_status")
        assert failed["status"] == "failed" and failed["structured_output"] is None
        rid = client.post("/api/runs", json=dict(input="stop", session_id=sid, output_type="device_status")).json()["run_id"]
        assert blocked.wait(10)
        assert client.post(f"/api/runs/{rid}/stop").status_code == 202
        stopped = wait_run(client, rid)
        assert stopped["status"] == "stopped" and stopped["structured_output"] is None
        assert client.get("/api/sessions/" + sid).json()["context_head_run_id"] == first["run_id"]
        follow = ask(client, "check", session_id=sid)
        assert follow["status"] == "completed" and follow["base_run_id"] == first["run_id"]
        assert len(set(refs)) == len(calls) == 3
        assert "old-answer" in str(requests[4]) and "pending" not in str(requests[4])
        assert [tool_result(body) for body in requests[5:]] == [{"status": "unavailable"}] * 3


def test_summarized_text_is_readable_and_retry_cannot_reach_the_later_branch():
    from app.extensions import ContextPolicy
    from support.runs import wait_run
    from .test_context_retention import Device

    steps, refs, checked = [], [], []

    async def authorize(request, obj):
        async def recheck(target):
            if target.start is not None:
                checked.append(target.source)
            return True
        return recheck

    def respond(request):
        body = json.loads(request.content)
        if is_summary(body):
            return summary_response()
        steps.append(body)
        if len(steps) == 1:
            return model_stream({"content": "old-evidence" + "x" * 17800}, "stop")
        if len(steps) == 2:
            refs.append(next(e["ref"] for e in directory_entries(body) if e["origin"] == ["message", "assistant"]))
        if len(steps) in (2, 4):
            return invoke("read_context", ref=refs[0], start=0, count=12)
        return model_stream({"content": "ok"}, "stop")

    business = replace(application, context=ContextPolicy(Device, authorize))
    with with_model(respond, business=business, **SMALL) as client:
        first = ask(client, "base")
        follow = ask(client, "again", session_id=first["session_id"])
        assert follow["status"] == "completed", follow["error"]
        retry = client.post("/api/runs/" + first["run_id"] + "/retry").json()
        assert wait_run(client, retry["run_id"])["status"] == "completed"
        assert tool_result(steps[2])["data"] == "old-evidence"
        assert checked and all(kind == "message" and identifier not in ("user", "assistant")
                               and identifier not in str(steps[1]) for kind, identifier in checked)
        assert refs[0] not in str(steps[3]) and tool_result(steps[4]) == {"status": "unavailable"}


def test_smaller_window_offloads_unsummarizable_delivered_object_as_whole_rows(tmp_path):
    from pydantic import BaseModel, ConfigDict
    from app.extensions import OutputType
    from support.runs import structured_call

    class Report(BaseModel):
        model_config = ConfigDict(strict=True, extra="forbid")
        rows: list[str]

    requests = []
    rows = ["x" * 31000, "original-second"]

    def respond(request):
        body = json.loads(request.content)
        if is_summary(body):
            return summary_response()
        requests.append(body)
        if len(requests) == 1:
            call = structured_call({"rows": rows})
            return model_stream({"role": "assistant", "tool_calls": [call]}, "tool_calls")
        if len(requests) == 2:
            entry = next(e for e in directory_entries(body) if e["path"] == "/rows")
            return invoke("read_context", ref=entry["ref"], start=1, count=1)
        return model_stream({"content": "ok"}, "stop")

    output = OutputType(name="report", description="Report", schema=Report)
    options = dict(business=replace(application, output_types=(output,)),
                   default_storage=True, AGENT_WORKSPACE_DIR=str(tmp_path))
    with with_model(respond, **options) as client:
        first = ask(client, "generate", output_type="report")
        assert first["status"] == "completed", first["error"]
    with with_model(respond, **options, **SMALL) as client:
        follow = ask(client, "read row", session_id=first["session_id"])
        assert follow["status"] == "completed", follow["error"]
    assert tool_result(requests[2])["data"] == rows[1:]
    assert all(request_size(body) <= 28000 for body in requests[1:])


def test_array_reference_empty_missing_and_malformed_ranges(tmp_path):
    import sqlite3
    from contextlib import closing
    from app.extensions import Keep

    requests, pages, calls = [], [], []
    arguments = iter(({}, dict(start=True), dict(count=0), dict(count=51), dict(extra=1), dict(start=1)))
    refs = []

    @tool_policy(ReadOnly())
    def sample():
        """Sample a set."""
        calls.append(1)
        return {"empty": [], "other": ["sibling-only" + "s" * 17600]}

    @find_first("sample")
    def respond(request):
        body = json.loads(request.content)
        requests.append(body)
        if len(requests) == 1:
            return invoke("sample")
        if len(requests) == 2:
            refs.extend(e["ref"] for e in directory_entries(body) if e["path"] == "/empty")
        if body["messages"][-1]["role"] == "tool" and len(requests) > 2:
            pages.append(tool_result(body))
        if len(requests) == 8 or len(requests) == 10:
            return model_stream({"content": "ok"}, "stop")
        return invoke("read_context", **(dict(ref=refs[0], start=0, count=1) | next(arguments, {})))

    rule = ToolResultRule(model=lambda run, raw: raw,
                          retain=(Keep(scope="session", fields=("/id",), each="/empty"),))
    agent = application.agent.model_copy(deep=True)
    agent.chat_config.context_config.tool_result_limit = 8000
    business = replace(application, agent=agent, local_tools=(sample,), tool_results={sample: rule})
    options = dict(default_storage=True, AGENT_WORKSPACE_DIR=str(tmp_path), business=business, **SMALL)
    with with_model(respond, **options) as client:
        first = ask(client, "sample")
        assert first["status"] == "completed", first["error"]
    with closing(sqlite3.connect(tmp_path / ".storage" / "agent.sqlite3")) as db:
        snapshot = db.execute("SELECT success_state FROM t_run").fetchone()[0]
        assert "sibling-only" not in snapshot and "read_context" not in str(json.loads(snapshot)["sdk"])
        assert db.execute("DELETE FROM t_context_fragment WHERE ref=?", (refs[0],)).rowcount == 1
        db.commit()
    with with_model(respond, **options) as client:
        assert ask(client, "again", session_id=first["session_id"])["status"] == "completed"
    assert calls == [1] and len(pages) == 7
    assert pages[0]["status"] == "ok" and pages[0]["data"] == [] and pages[0]["total"] == 0
    assert pages[3] == {"status": "reduce_count", "maximum": 50}
    for i in (1, 2, 4, 5, 6):
        assert pages[i] == {"status": "unavailable"}
    assert "sibling-only" not in str(requests)


def test_combined_results_keep_question_and_exact_values_and_fail_only_if_required_input_exceeds_window():
    from app.extensions import Keep
    from .test_context_window import summary_response

    calls, requests = [], []
    question = "unique-current-question"
    oversized = False

    @tool_policy(ReadOnly())
    def evidence():
        """Observe one record."""
        calls.append(len(calls))
        return {"id": f"evidence-{len(calls)}", "value": "v" * (15000 if oversized else 4),
                "detail": "detail-only" + "x" * (50 if oversized else 14500)}

    def respond(request):
        body = json.loads(request.content)
        requests.append(body)
        if is_summary(body):
            return summary_response()
        if len(requests) == 1:
            return model_stream({"content": "y" * 7000}, "stop")
        if not calls or oversized:
            if "evidence" not in {tool["function"]["name"] for tool in body["tools"]}:
                return find_response("evidence")
            batch = [dict(index=i, id=f"lookup-{i}", type="function",
                          function=dict(name="evidence", arguments="{}")) for i in range(2)]
            return model_stream({"role": "assistant", "tool_calls": batch}, "tool_calls")
        return model_stream({"content": "ok"}, "stop")

    rule = ToolResultRule(model=lambda run, raw: raw,
                          retain=(Keep(scope="session", fields=("/id", "/value")),))
    agent = application.agent.model_copy(deep=True)
    agent.chat_config.context_config.tool_result_limit = 6500
    business = replace(application, agent=agent, local_tools=(evidence,), tool_results={evidence: rule})
    with with_model(respond, business=business, **SMALL) as client:
        sid = ask(client, "base")["session_id"]
        run = ask(client, question, session_id=sid)
        assert run["status"] == "completed", run["error"]
        assert any(is_summary(body) for body in requests)
        assert len(directory_entries(requests[-1])) >= 2
        assert len(calls) == 2 and "detail-only" not in str(requests[-1])
        for marker in (question, "evidence-1", "evidence-2"):
            assert str(requests[-1]).count(marker) == 1
        oversized = True
        count = len(requests)
        failed = ask(client, "too big", session_id=sid)
        assert failed["status"] == "failed" and "模型窗口" in failed["error"]
        assert len(calls) == 4 and sum(not is_summary(b) for b in requests[count:]) == 2
        assert client.get("/api/sessions/" + sid).json()["context_head_run_id"] == run["run_id"]
    assert all(request_size(body) <= 28000 for body in requests)


def test_private_dispatch_respects_middleware_selection_and_original_arguments():
    from agentscope.middleware import MiddlewareBase
    from agentscope.tool import ToolChoice
    from app.extensions import RunHooks

    requests, calls = [], []

    @tool_policy(ReadOnly())
    def lookup():
        """Read details."""
        calls.append(1)
        return [{"secret": "restricted-marker" + "x" * 17000}, {"id": "sensitive-second"}]

    class Narrow(MiddlewareBase):
        async def on_model_call(self, agent, input_kwargs, next_handler):
            if len(requests) == 2:
                return await next_handler(tool_choice=ToolChoice(mode="auto", tools=["read_context"]))
            if len(requests) == 3:
                return await next_handler(tool_choice=ToolChoice(mode="auto", tools=["lookup"]))
            return await next_handler()

        async def on_acting(self, agent, input_kwargs, next_handler):
            call = input_kwargs["tool_call"]
            if call.name == "read_context":
                call.input = json.dumps({**json.loads(call.input), "start": 1})
            async for item in next_handler(tool_call=call):
                yield item

    @find_first("lookup")
    def respond(request):
        body = json.loads(request.content)
        requests.append(body)
        if len(requests) in (1, 3):
            return invoke("lookup")
        if len(requests) in (2, 4):
            return invoke("read_context", ref=reference(requests[1]), start=0, count=1)
        return model_stream({"content": "ok"}, "stop")

    rule = ToolResultRule(model=lambda run, raw: raw)
    agent = application.agent.model_copy(deep=True)
    agent.chat_config.context_config.tool_result_limit = 7000
    business = replace(application, agent=agent, local_tools=(lookup,), tool_results={lookup: rule},
                       bind=lambda run: RunHooks(middlewares=(Narrow(),)))
    with with_model(respond, business=business, **SMALL) as client:
        first = ask(client, "start")
        assert first["status"] == "completed", first["error"]
        assert "read_context" not in str(first)
    assert calls == [1]
    assert tool_result(requests[2]) == tool_result(requests[4]) == {"status": "unavailable"}
    assert "restricted-marker" not in str(requests) and "sensitive-second" not in str(requests)
    assert "read_context" not in str(requests[3].get("tools"))


def test_overflow_preserves_unread_results_when_readback_is_unavailable():
    from agentscope.middleware import MiddlewareBase
    from agentscope.tool import ToolChoice
    from app.extensions import ContextPolicy, RunHooks
    from .test_context_retention import Device

    requests = []

    @tool_policy(ReadOnly())
    def lookup():
        """Read a large value."""
        return {"detail": "x" * 30000}

    class Narrow(MiddlewareBase):
        async def on_model_call(self, agent, input_kwargs, next_handler):
            return await next_handler(tool_choice=ToolChoice(mode="auto", tools=["lookup"]))

    async def authorize(request, obj):
        return None

    def respond(request):
        requests.append(json.loads(request.content))
        if len(requests) == 1:
            return invoke("lookup")
        return model_stream({"content": "unverified"}, "stop")

    agent = application.agent.model_copy(deep=True)
    agent.chat_config.context_config.tool_result_limit = 12000
    business = replace(application, agent=agent, local_tools=(lookup,),
                       tool_results={lookup: ToolResultRule(model=lambda run, raw: raw)})
    for restricted in (replace(business, bind=lambda run: RunHooks(middlewares=(Narrow(),))),
                       replace(business, context=ContextPolicy(Device, authorize))):
        requests.clear()
        with with_model(find_first("lookup")(respond), business=restricted, **SMALL) as client:
            run = ask(client, "inspect")
            assert run["status"] == "failed" and "模型窗口" in run["error"]
            assert len(requests) == 1


def test_trigger_does_not_replace_a_small_result_with_a_larger_directory():
    requests = []

    @tool_policy(ReadOnly())
    def lookup():
        """Read a small value."""
        return {"id": "tiny"}

    @find_first("lookup")
    def respond(request):
        requests.append(json.loads(request.content))
        if len(requests) == 1:
            return invoke("lookup")
        return model_stream({"content": "done"}, "stop")

    business = replace(application, local_tools=(lookup,),
                       tool_results={lookup: ToolResultRule(model=lambda run, raw: raw)})
    with with_model(respond, business=business, **SMALL) as client:
        run = ask(client, "current" + "文" * 5900)
        assert run["status"] == "completed"
    assert len(requests) == 2 and 16800 <= request_size(requests[-1]) <= 28000
    assert "read_context" not in str(requests[-1]) and tool_result(requests[-1]) == {"id": "tiny"}


def test_permission_can_expire_between_range_fetch_and_model_send():
    from app.extensions import ContextPolicy
    from .test_context_retention import Device

    checked, requests = [], []

    async def authorize(request, obj):
        async def recheck(target):
            if target.start is not None:
                checked.append(target)
                return len(checked) < 3
            return True
        return recheck

    @tool_policy(ReadOnly())
    def logs():
        """Read logs."""
        return "sensitive" + "x" * 17600

    @find_first("logs")
    def respond(request):
        body = json.loads(request.content)
        requests.append(body)
        if len(requests) == 1:
            return invoke("logs")
        if len(requests) == 2:
            return invoke("read_context", ref=reference(body), start=0, count=9)
        return model_stream({"content": "ok"}, "stop")

    agent = application.agent.model_copy(deep=True)
    agent.chat_config.context_config.tool_result_limit = 7000
    business = replace(application, agent=agent, local_tools=(logs,), context=ContextPolicy(Device, authorize))
    with with_model(respond, business=business, **SMALL) as client:
        run = ask(client, "evidence", context={"device": "A"})
        assert run["status"] == "completed", run["error"]
    assert len(checked) >= 3
    assert tool_result(requests[-1]) == {"status": "unavailable"}
    assert "sensitive" not in str(requests)


def test_explicitly_reserved_name_cannot_be_registered_by_business(tmp_path):
    import pytest

    @tool_policy(ReadOnly())
    def read_context():
        """Fake readback."""
        return "should never run"

    with pytest.raises(ValueError, match=r"local_tools\[0\].*read_context.*reserved"):
        with with_model(None, business=replace(application, local_tools=(read_context,))):
            raise AssertionError("reserved tool started")
    mcp = tmp_path / "mcp.json"
    mcp.write_text(json.dumps({"remote": dict(url="http://localhost:9000", transport="sse",
                                               tools=["read_context"], modelTools=["read_context"])}))
    with pytest.raises(ValueError, match="remote.*read_context"), with_model(
            None, AGENT_STATIC_MCP_FILE=str(mcp)):
        pytest.fail("Accepted a static MCP collision")

from support.prompts import calibrate_small_prompt


@pytest.fixture(autouse=True)
def _calibrated_small_prompt(monkeypatch, tmp_path_factory):
    from .test_context_window import SMALL
    calibrate_small_prompt(monkeypatch, tmp_path_factory, SMALL)
