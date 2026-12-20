"""Private readback through HTTP, SSE and the real SDK, with a scripted model endpoint."""
import json
import re
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from threading import Event

from app.bootstrap import application
from app.extensions import ToolResultRule
from support.runs import model_stream, replay, with_model
from .test_context_window import SMALL, ask, is_summary, request_size, summary_response


def invoke(name, **args):
    call = dict(index=0, id="same", type="function", function=dict(name=name, arguments=json.dumps(args)))
    return model_stream({"role": "assistant", "tool_calls": [call]}, "tool_calls")


def tool_result(body):
    return json.loads(next(msg["content"] for msg in reversed(body["messages"]) if msg["role"] == "tool"))


def reference(body):
    return re.search(r'"ref":"([0-9a-f]{32})"', str(body["messages"])).group(1)


def test_read_one_whole_record_now_and_on_followup_without_public_calls():
    requests, calls, pages = [], [], []
    rows = [{"id": "other-row", "details": "x" * 17000}, {"id": "requested", "x": -1.02}]

    def measure():
        """Get readings."""
        calls.append(1)
        return dict(rows=rows, secret="raw-only")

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

    def records():
        """Get records."""
        return rows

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


def test_legacy_text_crosses_segments_and_unseen_tail_is_not_saved():
    requests, calls = [], []
    text = "文" * 4094 + "🔬片段测试" + "字" * 22000 + "unseen-tail"

    def logbook() -> str:
        """Get logs."""
        calls.append(1)
        return text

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
            if target.start is not None:
                checks.append(target)
                if access == "revoked":
                    return False
            return True
        if access != "missing":
            return recheck

    def lookup():
        """Observation."""
        return {"rows": [{"detail": "private-data" + "x" * 17500}]}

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
        for access in ("unknown", "path", "wrong", "missing", "session"):
            run = ask(client, "read", **({} if access == "session" else dict(session_id=sid)),
                      context={"device": "B" if access == "wrong" else "A"})
            assert run["status"] == "completed", (access, run["error"])
        assert all("private-data" not in str(body) for body in requests)
        assert results == [{"status": "unavailable"}] * 6
        assert "read_context" not in str(client.get("/api/sessions/" + sid).json())
