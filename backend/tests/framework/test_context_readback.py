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
