"""A2: real SDK discovery, policy checks, local dispatch and delivery with offline peers."""
import asyncio
import json
from contextlib import contextmanager
from dataclasses import replace
from threading import Event

import pytest

from app.business import application
from app.business.tooling import bind_tooling, list_in_use_tooling
from app.extensions import AccessPolicy, Login, Permit, Principal
from support.runs import find_response, model_stream, replay, streamed_reply, wait_run, with_model
from support.tool_audit import audit_rows

QUESTION = "目前有哪些工装正在使用"
TOOL = "list_in_use_tooling"
SOURCE = ("local", "app.business.tooling", TOOL)
SCOPE = "tooling:in-use:v1"
REF = "12345678-1234-4234-8234-123456789abc"
HEADERS = {"Authorization": "Bearer test-admin-credential"}
INVENTED = "虚构夹具"


class Bridge:
    def __init__(self):
        self.items = [{"id": 1, "name": "晶圆载具定位治具"}]
        self.calls = []
        self.targets = []
        self.allowed = True
        self.delegation = REF
        self.requests = []
        self.skip_query = False
        self.arguments = {}
        self.wait_for_stream = None
        self.hold_query = False
        self.entered = Event()
        self.release = asyncio.Event()

    async def resolve(self, request):
        if request.headers.get("Authorization") == HEADERS["Authorization"]:
            return Login(principal=Principal(user_id="42"), session_ref=REF)

    async def decide(self, login, target):
        if target.kind in {"app", "agent", "reuse"}:
            return Permit()
        self.targets.append(target)
        if (self.allowed and target.kind == "tool" and target.source == SOURCE
                and target.initiator == "model" and target.arguments == {}):
            return Permit(scope_ref=SCOPE, delegation=self.delegation)

    async def in_use(self, *, user_id, session_ref, run_id, invocation_id):
        self.calls.append((user_id, session_ref, run_id, invocation_id))
        result = self.items
        if self.hold_query:
            self.entered.set()
            await asyncio.wait_for(self.release.wait(), 8)
        if isinstance(result, Exception):
            raise result
        return result

    async def model(self, request):
        body = json.loads(request.content)
        self.requests.append(body)
        if self.wait_for_stream:
            assert await asyncio.to_thread(self.wait_for_stream.wait, 5)
        last = body["messages"][-1]
        if self.skip_query:
            return model_stream({"content": INVENTED}, "stop")
        if last["role"] == "user":
            return find_response(TOOL)
        if last.get("tool_call_id") == "find-0":
            call = {"index": 0, "id": "lookup", "type": "function",
                    "function": {"name": TOOL, "arguments": json.dumps(self.arguments)}}
            return streamed_reply({"content": INVENTED}, {"tool_calls": [call]}, finish="tool_calls")
        return streamed_reply({"content": INVENTED}, {"content": "正在使用。"})

    @contextmanager
    def serve(self, *, model=None, audit_fields=None):
        bind = bind_tooling(self)
        app = replace(application, access=AccessPolicy(resolve=self.resolve, decide=self.decide),
                      local_tools=(list_in_use_tooling,),
                      bind=lambda run: replace(bind(run), audit_fields=audit_fields))
        with with_model(model or self.model, business=app, AGENT_AUTH_MODE="required") as client:
            client.headers.update(HEADERS)
            yield client


def start(client, question=QUESTION, **kwargs):
    response = client.post("/api/runs", json={"input": question, **kwargs})
    response.raise_for_status()
    return response.json()


def ask(client, question=QUESTION, **kwargs):
    run = wait_run(client, start(client, question, **kwargs)["run_id"])
    assert run["status"] == "completed", run
    assert INVENTED not in str(run)
    return run


def test_model_query_filters_preview_saved_answer_and_reused_history(capsys):
    bridge = Bridge()
    bridge.wait_for_stream = Event()
    with bridge.serve() as client:
        ids = start(client)
        sid = ids["session_id"]
        live = replay(client, sid, live=True, headers=HEADERS, opened=bridge.wait_for_stream)
        first = wait_run(client, ids["run_id"])
        assert first["status"] == "completed", first
        assert first["answer"] == "目前正在使用的工装有晶圆载具定位治具。"
        for kind in ("answer.preview", "answer.delta"):
            assert "".join(event["text"] for event in live if event["type"] == kind) == first["answer"]
        bridge.items = [{"id": 9, "name": "夹具九"}, {"id": 7, "name": "量具七"}]
        second = ask(client, QUESTION + "？", session_id=sid)
        assert second["answer"] == "目前正在使用的工装有夹具九、量具七。"
        assert len(bridge.requests) == 6
        for request in bridge.requests[1::3]:
            schema, = [tool["function"] for tool in request["tools"] if tool["function"]["name"] == TOOL]
            assert not schema["parameters"].get("properties")
        history = client.get(f"/api/sessions/{sid}").json()["runs"]
        assert history == [first, second]
        assert INVENTED not in str((live, history, bridge.requests))
        rows = audit_rows(client)
        assert len(rows) == len(bridge.calls) == 2
        for row, query, run in zip(rows, bridge.calls, history, strict=True):
            tool, = run["tools"]
            assert query == ("42", REF, run["run_id"], tool["invocation_id"])
            assert (row["run_no"], row["invocation_id"]) == query[2:]
            assert (row["owner_id"], row["initiator"], row["source"], row["tool_name"]) == (
                "42", "model", "local", TOOL)
            assert (row["authorization"], row["basis"], row["dispatch"], row["outcome"]) == (
                "allowed", "restricted", "dispatched", "success")
        assert {t.run_id for t in bridge.targets} == {first["run_id"], second["run_id"]}
        logs = capsys.readouterr().err
        assert "tool.ended" in logs
        for secret in (REF, "test-admin-credential"):
            assert secret not in str((live, history, bridge.requests, rows, logs))
        for name in ("晶圆载具定位治具", "夹具九"):
            assert name not in str((rows, logs))


@pytest.mark.parametrize(("case", "calls", "expected"), [
    ("empty", 1, "暂无正在使用的工装。"),
    ("missing", 0, "无权查询在用工装。"),
    ("denied", 0, "无权查询在用工装。"),
    ("source_denied", 1, "无权查询在用工装。"),
    ("timeout", 1, "暂时无法查询在用工装，请稍后重试。"),
    ("invalid", 1, "暂时无法查询在用工装，请稍后重试。"),
    ("skipped", 0, "暂时无法查询在用工装，请稍后重试。"),
    ("spoof", 0, "暂时无法查询在用工装，请稍后重试。"),
])
def test_only_verified_empty_means_empty(case, calls, expected, capsys):
    bridge = Bridge()
    with bridge.serve() as client:
        before = ask(client)
        if case == "missing":
            bridge.delegation = None
        elif case == "denied":
            bridge.allowed = False
        elif case == "skipped":
            bridge.skip_query = True
        elif case == "spoof":
            bridge.arguments = {"user_id": "7", "app_id": "other"}
        else:
            bridge.items = {"empty": [], "source_denied": PermissionError("private-detail"),
                            "timeout": RuntimeError("private-timeout"),
                            "invalid": RuntimeError("private-protocol")}[case]
        run = ask(client, QUESTION + "?", session_id=before["session_id"])
        assert run["answer"] == expected
        assert len(bridge.calls) == 1 + calls
        assert "晶圆载具定位治具" not in str(run)
        assert "private-" not in str((run, bridge.requests, audit_rows(client), capsys.readouterr().err))
        if case in {"missing", "denied", "source_denied"}:
            assert run["tools"][0]["status"] == "denied"
        elif case in {"invalid", "timeout"}:
            assert run["tools"][0]["status"] == "error"


@pytest.mark.parametrize("interrupt", [False, True])
def test_revoke_after_audit_before_dispatch(interrupt):
    bridge = Bridge()
    worker = None
    cancellations = []

    def cancel_worker():
        cancellations.append(worker.cancel())

    def prepared(view):
        nonlocal worker
        if view.phase == "prepare":
            worker = asyncio.current_task()
            bridge.allowed = False
        elif interrupt and view.phase == "finish":
            # Revocation interrupts both the SDK worker and the owning run.
            # Make the second cancellation land while the audit is settling.
            cancel_worker()
            loop = asyncio.get_running_loop()
            loop.call_soon(loop.call_soon, cancel_worker)

    with bridge.serve(audit_fields=prepared) as client:
        run = wait_run(client, start(client)["run_id"])
        assert cancellations == ([True, True] if interrupt else [])
        assert run["status"] == "failed" and not run["answer"]
        assert not bridge.calls
        row, = audit_rows(client)
        assert (row["authorization"], row["dispatch"], row["outcome"]) == (
            "denied", "not_sent", "not_executed")


def test_late_revoked_query_cannot_contaminate_concurrent_run():
    bridge = Bridge()
    bridge.hold_query = True
    with bridge.serve() as client:
        first = start(client)
        try:
            assert bridge.entered.wait(5)
            bridge.hold_query = False
            bridge.items = [{"id": 3, "name": "另一工装"}]
            assert ask(client)["answer"] == "目前正在使用的工装有另一工装。"
            bridge.allowed = False
        finally:
            client.portal.call(bridge.release.set)
        late = wait_run(client, first["run_id"])
        assert late["status"] == "failed" and not late["answer"]
        events = replay(client, first["session_id"], headers=HEADERS)
        assert len(bridge.calls) == 2
        for forbidden in ("晶圆载具定位治具", "另一工装", INVENTED):
            assert forbidden not in str((late, events, bridge.requests))


def test_ordinary_chat_and_admin_requests_have_no_write_tools_or_prefetch():
    bridge = Bridge()
    cases = [("你好", None), ("帮我修改角色", "update_role"), ("开通一个成员", "create_member"),
             ("改写工装状态", "update_tooling")]
    offers = {}

    def model(request):
        body = json.loads(request.content)
        last = body["messages"][-1]
        if action and last["role"] == "user":
            return find_response(action)
        offers[action] = {tool["function"]["name"] for tool in body.get("tools", ())}
        return model_stream({"content": "普通回复"}, "stop")

    with bridge.serve(model=model) as client:
        for text, action in cases:
            assert ask(client, text)["answer"] == "普通回复"
        # A fuzzy match for "update_tooling" may offer the read-only list function.
        assert set(offers) == {action for _, action in cases}
        assert all(names <= {"discover_capabilities", "read_context", TOOL} for names in offers.values())
        assert not bridge.calls and not bridge.targets and not audit_rows(client)
        assert [tool["name"] for tool in client.get("/api/app").json()["tools"]] == [TOOL]
