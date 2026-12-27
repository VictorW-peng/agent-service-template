"""Login lifetime and protected delivery using only the in-process service."""
import asyncio
import json
from contextlib import aclosing, asynccontextmanager, contextmanager
from dataclasses import replace
from threading import Event
from unittest.mock import Mock

import pytest
from fastapi import APIRouter, Depends, FastAPI, Request

from app.bootstrap import application
from app.extensions import (
    AccessPolicy, Login, OperationKey, Permit, Preview, Principal, Proceed, ReadOnly, RunHooks,
    WriteOperation, current_delegation, tool_policy,
)
from app.framework.api.events import api as events_api
from app.framework.db.store import Store
from app.framework.runtime.access import Access
from app.framework.runtime.contracts import ExecutionState, Executor, Owner, ReplyReader
from app.framework.runtime.errors import AccessDenied, AccessUnavailable
from app.framework.runtime.runs import Runs
from support.runs import find_first, model_stream, replay, wait_confirmation, wait_run, with_model
from support.store_fixture import make_store_engine
from support.tool_audit import audit_rows


def headers(key):
    return {"Authorization": f"Bearer test-{key}"}


class Grants:
    def __init__(self):
        self.hour = 0
        self.expiry = {"A": 72, "B": 74, "A2": 144, "C": 144}
        self.enabled = self.app = self.agent = self.query = True
        self.timeout = set()
        self.reuse = []
        self.policy = AccessPolicy(resolve=self.resolve, decide=self.decide)

    def login(self, key):
        return Login(principal=Principal(user_id="2" if key == "C" else "1"), session_ref="private-" + key)

    async def resolve(self, request):
        if not self.enabled:
            return None
        for key, end in self.expiry.items():
            if self.hour < end and request.headers.get("Authorization") == headers(key)["Authorization"]:
                return self.login(key)

    async def decide(self, login, target):
        key = login.session_ref.removeprefix("private-")
        if (key, target.kind) in self.timeout:
            raise TimeoutError("private-check")
        if not self.enabled or not self.app or self.hour >= self.expiry[key] or login != self.login(key):
            return None
        if target.kind == "app":
            return Permit()
        if self.agent:
            if target.kind == "agent":
                return Permit()
            if target.kind in ("tool", "data") and self.query:
                return Permit(scope_ref="records", delegation=login.session_ref)
            if target.kind == "reuse":
                self.reuse.append(target)
                if self.query and target.scope_ref == "records":
                    return Permit()


class Gate:
    def __init__(self):
        self.entered = Event()
        self.release = asyncio.Event()

    async def pause(self):
        self.entered.set()
        await self.release.wait()

    def wait(self):
        assert self.entered.wait(8)

    def resume(self, client):
        client.portal.call(self.release.set)


@contextmanager
def scenario(grants, model, **overrides):
    app = replace(application, access=grants.policy, **overrides)
    with with_model(model, business=app, AGENT_AUTH_MODE="required", AGENT_ACCESS_RECHECK_SECONDS="300") as client:
        client.headers.update(headers("A"))
        yield client


def ask(client, question="read", key="A", **fields):
    response = client.post("/api/runs", json={"input": question, **fields}, headers=headers(key))
    response.raise_for_status()
    return response.json()["run_id"]


def review(client, rid, failure=AccessDenied):
    active = client.app.state.runs.active[rid]
    with pytest.raises(failure):
        client.portal.call(active.access.recheck)


@contextmanager
def subscribed(client, grants, rid, key, *, after=0, ready=True):
    manager = client.app.state.runs
    active = manager.active[rid]
    access = replace(active.access.access, login=grants.login(key))
    stream = manager.for_access(access).subscribe(active.sid, after, live=True)

    async def read():
        async with asyncio.timeout(4):
            return await anext(stream)

    try:
        if ready:
            first = client.portal.call(read)
            assert first["type"] == ("stream.ready" if after else "run.accepted")
            while first["type"] != "stream.ready":
                first = client.portal.call(read)
                assert first["type"] != "access.closed"
        yield lambda: client.portal.call(read)
    finally:
        client.portal.call(stream.aclose)


def test_one_logout_stops_only_its_dispatch_and_subscriptions():
    grants, calls = Grants(), []
    gates = {"first": Gate(), "second": Gate()}

    @tool_policy(ReadOnly())
    async def fetch():
        calls.append(current_delegation())
        return "ok"

    def bind(run):
        async def execute(result):
            await gates[run.input].pause()
            await run.call_local(fetch)
        return RunHooks(after_result=execute)

    def model(request):
        return model_stream({"content": "previously delivered"}, "stop")

    with scenario(grants, model, local_tools=(fetch,), bind=bind) as client:
        a = ask(client, "first")
        gates["first"].wait()
        grants.hour = 2
        b = ask(client, "second", "B")
        gates["second"].wait()
        sid = client.app.state.runs.active[a].sid
        with subscribed(client, grants, a, "A") as first, subscribed(client, grants, a, "B") as other, \
                subscribed(client, grants, b, "B") as second:
            grants.expiry["A"] = 2
            review(client, a)
            assert first()["type"] == "access.closed"
            assert client.get("/api/app").status_code == 401
            client.headers.update(headers("B"))
            gates["second"].resume(client)
            assert wait_run(client, a)["error_code"] == "access_revoked"
            assert wait_run(client, b)["status"] == "completed"
            assert calls == ["private-B"]
            assert other()["type"] == second()["type"] == "run.ended"
        assert client.get(f"/api/sessions/{sid}", headers=headers("A2")).json()["runs"][0]["answer"] == "previously delivered"
        for method, path in (
            ("GET", f"/api/sessions/{sid}"), ("GET", f"/api/sessions/{sid}/events"),
            ("GET", f"/api/runs/{a}"), ("POST", f"/api/runs/{a}/retry"),
            ("POST", f"/api/runs/{a}/stop"), ("DELETE", f"/api/sessions/{sid}"),
        ):
            assert client.request(method, path, headers=headers("C")).status_code == 404


@pytest.mark.parametrize("change", ["expiry", "disable", "application", "assistant", "timeout"])
def test_admission_lifetime(change):
    grants = Grants()
    router = APIRouter()

    @router.get("/example")
    async def example():
        return {"ok": True}

    gates = [Gate(), Gate()]

    async def model(request):
        await gates[0 if not gates[0].entered.is_set() else 1].pause()
        return model_stream({"content": "ok"}, "stop")

    with scenario(grants, model, router=router) as client:
        a = ask(client)
        gates[0].wait()
        grants.hour = 2
        b = ask(client, key="B")
        gates[1].wait()
        grants.hour = 71
        sid = client.app.state.runs.active[a].sid
        assert client.get(f"/api/sessions/{sid}").status_code == 200
        with subscribed(client, grants, a, "A") as first, subscribed(client, grants, b, "B") as second:
            if change == "expiry":
                grants.hour = 72
            elif change == "disable":
                grants.enabled = False
                grants.expiry.update(A=71, B=71)
            elif change == "application":
                grants.app = False
            elif change == "assistant":
                grants.agent = False
            else:
                grants.timeout.add(("A", "agent"))
            review(client, a, AccessUnavailable if change == "timeout" else AccessDenied)
            assert first()["type"] == "access.closed"
            both = change in ("disable", "application", "assistant")
            if both:
                review(client, b)
                assert second()["type"] == "access.closed"
                if change != "disable":
                    assert client.get(f"/api/sessions/{sid}").status_code == 403
                    assert client.get(f"/api/sessions/{sid}/events").status_code == 403
                    assert client.get("/api/business/example").status_code == (200 if change == "assistant" else 403)
                    grants.app = grants.agent = True
                else:
                    assert client.get("/api/app", headers=headers("A2")).status_code == 401
                    grants.enabled = True
                    for key in ("A", "B"):
                        assert client.get("/api/app", headers=headers(key)).status_code == 401
            else:
                gates[1].resume(client)
                while (frame := second())["type"] != "run.ended":
                    assert frame["type"] != "access.closed"
                assert frame["status"] == "completed"
            grants.timeout.clear()
            client.headers.update(headers("A2"))
            assert wait_run(client, a)["error_code"] == ("access_unavailable" if change == "timeout" else "access_revoked")
            assert wait_run(client, b)["status"] == ("failed" if both else "completed")


@pytest.mark.parametrize("action", ["approve", "revoke", "relogin", "stop"])
def test_confirmation_belongs_to_initiating_login(action, monkeypatch):
    from app.framework.runtime.runs import UserRuns

    grants, writes = Grants(), []
    settling = Gate()
    finish = UserRuns.finish

    async def hold_failure(runs, rid, status, **details):
        if status == "failed":
            await settling.pause()
        return await finish(runs, rid, status, **details)

    if action == "revoke":
        monkeypatch.setattr(UserRuns, "finish", hold_failure)

    def recheck(ctx, preview):
        if action == "revoke":
            grants.query = False
        return Proceed()

    @tool_policy(WriteOperation(identify=lambda ctx: OperationKey("test", "row"),
                                describe=lambda ctx: Preview("edit", "row", {}, "changes record"), recheck=recheck))
    async def edit():
        writes.append(True)
        return "ok"

    def bind(run):
        async def write(result):
            await run.call_local(edit)
        return RunHooks(after_result=write)

    with scenario(grants, lambda _: model_stream({"content": "plan"}, "stop"), bind=bind, local_tools=(edit,)) as client:
        rid = ask(client)
        pending = wait_confirmation(client, rid)
        path = f"/api/runs/{rid}/confirmations/" + pending["confirmation_id"]
        approval = {"decision": "approve"}
        assert client.post(path, json=approval, headers=headers("C")).status_code == 404
        if action in ("relogin", "stop"):
            grants.expiry["A"] = 0
            client.headers.update(headers("A2"))
            client.headers["X-Chat-Viewer"] = client.get("/api/app").json()["viewer_key"]
            response = (client.post(path, json=approval) if action == "relogin"
                        else client.post(f"/api/runs/{rid}/stop"))
            assert response.status_code == 409
            assert client.get(f"/api/runs/{rid}").json()["pending_confirmation"] == pending
            review(client, rid)
            result = wait_run(client, rid)
            assert result["confirmations"][0]["resolution"] == "invalidated" and not writes
            return
        client.headers["X-Chat-Viewer"] = client.get("/api/app").json()["viewer_key"]
        approved = client.post(path, json=approval)
        assert approved.status_code == 200
        if action == "revoke":
            settling.wait()
            try:
                assert client.post(path, json=approval).json() == approved.json()
            finally:
                settling.resume(client)
        result = wait_run(client, rid)
        assert client.post(path, json=approval).json() == approved.json()
        assert result["confirmations"][0]["resolution"] == "approved"
        row, = audit_rows(client)
        if action == "approve":
            assert writes == [True] and row["dispatch"] == "dispatched"
        else:
            assert result["confirmations"][0]["execution"] == "not_sent"
            assert not writes and row["dispatch"] == "not_sent" and row["outcome"] == "not_executed"


def fetch_call():
    call = dict(index=0, id="lookup", type="function", function=dict(name="fetch", arguments="{}"))
    return model_stream({"role": "assistant", "tool_calls": [call]}, "tool_calls")


@pytest.mark.parametrize("phase", ["dispatch", "source", "answer", "batch", "unavailable"])
def test_revoke_during_query(monkeypatch, phase):
    from app.framework.db.store import _OwnerStore
    from app.framework.runtime.events import Events

    grants, gate, independent = Grants(), Gate(), Gate()
    sent, requests, previews = [], [], []
    prepare, preview = _OwnerStore.prepare_audit, Events.preview

    async def before_send(store, record):
        await prepare(store, record)
        if phase == "dispatch":
            await gate.pause()

    def on_preview(events, sid, fragment):
        previews.append(fragment.text)
        preview(events, sid, fragment)
        if phase == "batch" and fragment.text == "restricted-answer":
            grants.query = False

    monkeypatch.setattr(_OwnerStore, "prepare_audit", before_send)
    monkeypatch.setattr(Events, "preview", on_preview)

    @tool_policy(ReadOnly())
    async def fetch():
        """Read records."""
        sent.append(True)
        if phase == "source":
            await gate.pause()
        return "restricted-source"

    @find_first("fetch")
    async def model(request):
        messages = str(json.loads(request.content)["messages"])
        if "independent" in messages:
            await independent.pause()
            return model_stream({"content": "public-answer"}, "stop")
        requests.append(messages)
        if len(requests) == 1:
            return fetch_call()
        if phase in ("answer", "unavailable"):
            await gate.pause()
        return model_stream({"content": "restricted-answer"}, "stop")

    with scenario(grants, model, local_tools=(fetch,)) as client:
        rid = ask(client)
        if phase != "batch":
            gate.wait()
            other = ask(client, "independent")
            independent.wait()
            if phase == "unavailable":
                grants.timeout.add(("A", "tool"))
            else:
                grants.query = False
            gate.resume(client)
            independent.resume(client)
            assert wait_run(client, other)["answer"] == "public-answer"
        run = wait_run(client, rid)
        sid = run["session_id"]
        events = replay(client, sid, headers=headers("A"))
        detail = client.get(f"/api/sessions/{sid}").json()
        assert run["error_code"] == ("access_unavailable" if phase == "unavailable" else "access_revoked")
        assert sent == ([] if phase == "dispatch" else [True])
        assert "restricted-answer" not in str((events, detail, run))
        if phase != "batch":
            assert "restricted-answer" not in previews
        if phase in ("source", "dispatch"):
            assert len(requests) == 1 and "restricted-source" not in str((requests, events, detail, run))


def test_revoked_answers_are_readable_but_never_sent_back_to_model(caplog):
    grants, sent, requests = Grants(), [], []

    @tool_policy(ReadOnly())
    async def fetch():
        """Read records."""
        sent.append(True)
        return "private-source"

    @find_first("fetch", before=(1, 6))
    def model(request):
        requests.append(str(json.loads(request.content)["messages"]))
        if len(requests) in (1, 6):
            return fetch_call()
        return model_stream({"content": {2: "old-answer", 3: "derived-answer"}.get(len(requests), "safe")}, "stop")

    with scenario(grants, model, local_tools=(fetch,)) as client:
        first = wait_run(client, ask(client))
        sid = first["session_id"]
        follow = wait_run(client, ask(client, "explain", session_id=sid))
        assert "old-answer" in requests[-1] and follow["answer"] == "derived-answer"
        grants.query = False
        client.headers.update(headers("A2"))
        assert client.get(f"/api/runs/{first['run_id']}").json()["answer"] == "old-answer"
        assert "old-answer" in str(replay(client, sid, headers=headers("A2")))
        grants.timeout.add(("A2", "reuse"))
        failed = wait_run(client, ask(client, "outage", "A2", session_id=sid))
        assert failed["error_code"] == "access_unavailable" and len(requests) == 3
        grants.timeout.clear()
        assert wait_run(client, ask(client, "continue", "A2", session_id=sid))["status"] == "completed"
        for rid in (follow["run_id"], first["run_id"]):
            retried = wait_run(client, client.post(f"/api/runs/{rid}/retry").json()["run_id"])
            assert retried["status"] == "completed"
        assert sent == [True] and retried["tools"][0]["status"] == "denied"
        assert any(t.origin_run_id == first["run_id"] and t.scope_ref == "records" for t in grants.reuse)
        for marker in ("old-answer", "derived-answer", "private-source"):
            assert marker not in str(requests[3:])
        assert "private-A" not in str((requests, first, audit_rows(client))) + caplog.text


@tool_policy(ReadOnly())
async def fetch():
    """Read records."""
    return "verified-source"


def query_model(answer):
    @find_first("fetch")
    def model(request):
        if "verified-source" not in str(json.loads(request.content)["messages"]):
            return fetch_call()
        return model_stream({"content": answer}, "stop")
    return model


def test_protected_history_uses_reviewed_events_even_if_sdk_has_more(monkeypatch):
    grants = Grants()
    with scenario(grants, query_model("reviewed"), local_tools=(fetch,)) as client:
        first = wait_run(client, ask(client))
        assert first["answer"] == "reviewed"
        reader = client.app.state.runs.reader
        original = reader.read_replies

        async def divergent(sid, ids):
            blocks = await original(sid, ids)
            for block in blocks:
                block["text" if block["type"] == "text" else "output"] = "sdk-only"
            return blocks

        monkeypatch.setattr(reader, "read_replies", divergent)
        grants.query = False
        assert client.get("/api/runs/" + first["run_id"]).json() == first
        assert client.get("/api/sessions/" + first["session_id"]).json()["runs"] == [first]


@pytest.mark.parametrize("from_head", [False, True])
def test_pending_preview_rechecked_when_joining_live_stream(monkeypatch, from_head):
    from app.framework.runtime.output import RunOutput

    grants, gate = Grants(), Gate()
    append = RunOutput.append

    async def hold(output, kind, payload, source):
        if kind == "answer.delta":
            await gate.pause()
        await append(output, kind, payload, source)

    monkeypatch.setattr(RunOutput, "append", hold)

    with scenario(grants, query_model("not-persisted"), local_tools=(fetch,)) as client:
        rid = ask(client)
        gate.wait()
        try:
            grants.query = False
            active = client.app.state.runs.active[rid]
            cursor = client.portal.call(active.store.revision, active.sid) if from_head else 0
            with subscribed(client, grants, rid, "A", after=cursor, ready=from_head) as read:
                while (row := read())["type"] != "access.closed":
                    assert row["type"] in ("run.accepted", "run.started", "tool.started")
                assert row["code"] == "access_revoked"
        finally:
            gate.resume(client)
        assert wait_run(client, rid)["answer"] == ""


@asynccontextmanager
async def runtime(grants, execute, *, timeout=5):
    """Drive the real run lifecycle with a scripted executor and in-memory store."""
    engine = await make_store_engine()
    executor = Mock(spec=Executor)
    executor.execute.side_effect = execute
    executor.can_reuse.return_value = True
    executor.rebuild.side_effect = lambda sid, turns: {"rebuilt": repr(turns)}
    reader = Mock(spec=ReplyReader)
    reader.read_replies.return_value = []
    manager = Runs(Store(engine, "test"), executor, reader)

    def login(key):
        access = Access(owner=Owner(app_id="test", kind="user", user_id="1"), login=grants.login(key),
                        decide=grants.decide, timeout=timeout, recheck_seconds=60)
        return manager.for_access(access)

    try:
        async with asyncio.timeout(12):
            yield login
    finally:
        await manager.close()
        await engine.dispose()


async def read_records(accepted):
    await accepted.access.require("data", ("records",), initiator="business", arguments={})


@pytest.mark.parametrize("change", ["scope", "logout", "timeout"])
def test_r01_cancel_blocked_preview_for_both_logins(monkeypatch, change):
    monkeypatch.setattr("app.framework.runtime.output.BATCH_SECONDS", 60)
    asyncio.run(blocked_preview(change))


async def blocked_preview(change):
    grants = Grants()
    ready = {key: asyncio.Event() for key in ("A", "B")}
    sending = {key: asyncio.Event() for key in ready}
    release = asyncio.Event()
    independent = asyncio.Event()
    delivered = []

    async def execute(sid, rid, question, msg, base, emit, stopping, *, accepted, expires_at):
        await emit("run.started", {"_entry_id": "start"})
        if question == "other":
            await independent.wait()
        else:
            await read_records(accepted)
            await asyncio.gather(*(event.wait() for event in ready.values()))
            await emit("answer.delta", {"text": "uncommitted"})
            await asyncio.Event().wait()
        return ExecutionState({})

    async with runtime(grants, execute) as login:
        a, b = login("A"), login("B")
        app = FastAPI()
        app.state.runs = a.manager

        async def identity(request: Request):
            request.state.access = login(request.headers["test-login"]).access

        app.include_router(events_api, prefix="/api", dependencies=[Depends(identity)])
        ids = await a.accept("records")
        sid, rid = ids["session_id"], ids["run_id"]
        origin = a.active[rid]
        peer_id = (await b.accept("other"))["run_id"]
        peer = b.active[peer_id]

        async def consume(key):
            async def send(message):
                body = message.get("body", b"")
                if b"event: stream.ready" in body:
                    ready[key].set()
                if b"event: answer.preview" in body:
                    sending[key].set()
                    await release.wait()
                    delivered.append(key)

            await app({"type": "http", "method": "GET", "asgi": {"spec_version": "2.4"},
                       "path": f"/api/sessions/{sid}/events", "query_string": b"live=1",
                       "headers": [(b"test-login", key.encode())]}, asyncio.Event().wait, send)

        streams = [asyncio.create_task(consume(key)) for key in ready]
        try:
            await asyncio.gather(*(event.wait() for event in sending.values()))
            if change == "scope":
                grants.query = False
            elif change == "timeout":
                grants.timeout.add(("A", "data"))
            else:
                grants.expiry["A"] = 0
            with pytest.raises(AccessUnavailable if change == "timeout" else AccessDenied):
                await origin.access.recheck()
            await origin.task
            release.set()
            independent.set()
            await peer.task
            assert (await b.history.run(peer_id))["status"] == "completed"
            assert (await b.history.run(rid))["answer"] == ""
            await b.access.admit()
            assert delivered == []
            await asyncio.gather(*streams)
            assert not a.manager.events.waiters
        finally:
            for stream in streams:
                stream.cancel()
            await asyncio.gather(*streams, return_exceptions=True)


def test_r02_structured_only_result_needs_reuse_even_without_answer_events():
    asyncio.run(structured_only())


async def structured_only():
    grants, inputs = Grants(), []
    value = {"name": "restricted-report"}

    async def execute(sid, rid, question, msg, base, emit, stopping, *, accepted, expires_at):
        await emit("run.started", {"_entry_id": rid})
        if question == "report":
            await read_records(accepted)
            await emit("reply.bound", {"reply_id": rid})
            await emit("reply.saved", {"reply_id": rid, "value": value})
            return ExecutionState(value)
        inputs.append(base)
        return ExecutionState({"safe": True})

    async with runtime(grants, execute) as login:
        runs = login("A")
        first = await runs.accept("report", output_type="report")
        sid, rid = first["session_id"], first["run_id"]
        await runs.active[rid].task
        grants.query = False
        assert (await runs.history.run(rid))["structured_output"] == value
        assert not any(e["type"] == "answer.delta" for e in await runs.store.events(sid, 0))
        follow = (await runs.accept("explain", sid))["run_id"]
        await runs.active[follow].task
        retry = (await runs.retry(follow))["run_id"]
        await runs.active[retry].task
        assert (await runs.history.run(follow))["status"] == "completed"
        assert (await runs.history.run(retry))["status"] == "completed"
        assert [target.origin_run_id for target in grants.reuse] == [rid, rid]
        assert len(inputs) == 2 and "restricted-report" not in str(inputs)
        # A later rebuild starts from a clean snapshot whose own manifest
        # no longer mentions the first report. The original must stay out.
        grants.query = True
        later = (await runs.accept("report", sid, output_type="report"))["run_id"]
        await runs.active[later].task
        grants.query = False
        another = (await runs.accept("continue", sid))["run_id"]
        await runs.active[another].task
        assert len(inputs) == 3 and "restricted-report" not in str(inputs[-1])
        assert "explain" in str(inputs[-1])


@pytest.mark.parametrize("live, stall", [(False, False), (True, False), (True, True)])
def test_r03_delivery_and_persistence_share_no_queue_budget(live, stall):
    asyncio.run(slow_decisions(live, stall))


async def slow_decisions(live, stall):
    block_source = asyncio.Event()

    class SlowGrants(Grants):
        async def decide(self, login, target):
            if target.kind == "data" and block_source.is_set():
                await asyncio.Event().wait()
            await asyncio.sleep(0.1)
            return await super().decide(login, target)

    start, finish = asyncio.Event(), asyncio.Event()
    frames = []

    async def execute(sid, rid, question, msg, base, emit, stopping, *, accepted, expires_at):
        await emit("run.started", {"_entry_id": "start"})
        if question == "records":
            await read_records(accepted)
            await start.wait()
            await emit("answer.delta", {"text": "allowed"})
            if stall:
                block_source.set()
        else:
            await finish.wait()
        return ExecutionState({})

    async with runtime(SlowGrants(), execute, timeout=0.45) as login:
        runs = login("A")
        ids = await runs.accept("records")
        sid, rid = ids["session_id"], ids["run_id"]
        other = (await runs.accept("independent"))["run_id"]
        primary, peer = runs.active[rid], runs.active[other]

        async def consume():
            async with aclosing(runs.subscribe(sid, 0, live=True)) as stream:
                async for row in stream:
                    frames.append(row)
                    if row["type"] == "stream.ready":
                        start.set()
                    if row["type"] in ("access.closed", "run.ended"):
                        break

        async with asyncio.TaskGroup() as tasks:
            if live:
                tasks.create_task(consume())
            else:
                start.set()
            await primary.task
            finish.set()
            await peer.task
        results = [await runs.history.run(key) for key in (rid, other)]
        if stall:
            assert results[0]["error_code"] == "access_unavailable" and not results[0]["answer"]
            assert results[1]["status"] == "completed"
            assert frames[-1]["type"] == "access.closed" and "allowed" not in str(frames)
            return
        assert [run["status"] for run in results] == ["completed", "completed"], results
        assert results[0]["answer"] == "allowed"
        if live:
            assert any(row["type"] == "answer.preview" and row["text"] == "allowed" for row in frames)
