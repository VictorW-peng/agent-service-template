"""Check the durable state contract and actual SDK requests after permission changes."""
import json
import os
import sqlite3
from contextlib import closing
from dataclasses import replace
from pathlib import Path

import pytest

from app.bootstrap import application
from app.extensions import ContextPolicy, Permit, ReadOnly, tool_policy
from framework.test_session_access import Device
from support.access import TestAccess
from support.runs import find_first, model_stream, wait_run, with_model


class Grants(TestAccess):
    def __init__(self):
        super().__init__()
        self.revoked = set()
        self.outage = False

    async def decide(self, login, target):
        self.calls.append((login, target))
        match target.kind:
            case "object":
                scope = target.context["name"]
                return Permit(scope_ref=scope) if scope not in self.revoked else None
            case "tool" if "device" in target.arguments:
                scope = target.arguments["device"]
                return None if scope in self.revoked else Permit(scope_ref=scope, delegation="delegated-private")
            case "reuse":
                if self.outage:
                    raise TimeoutError("secret-outage")
                return None if target.scope_ref in self.revoked else Permit(public=target.scope_ref is None)
        return Permit(public=True)


async def authorize(request, obj):
    pass


def ask(client, question, **fields):
    response = client.post("/api/runs", json={"input": question, **fields})
    response.raise_for_status()
    run = wait_run(client, response.json()["run_id"])
    assert run["status"] == "completed", run
    return run


def database():
    return closing(sqlite3.connect(Path(os.environ["AGENT_WORKSPACE_DIR"]) / "test.db"))


def test_success_publishes_only_reusable_scope_and_origin_with_snapshot():
    grants = Grants()
    app = replace(application, access=grants.policy, context=ContextPolicy(Device, authorize))
    with with_model(lambda _: model_stream({"content": "done"}, "stop"),
                    business=app, AGENT_AUTH_MODE="required") as client:
        client.headers.update(grants.headers("alice"))
        ask(client, "no sources")
        first = ask(client, "inspect", context={"name": "A08"})
        with database() as db:
            empty, protected = db.execute("SELECT success_state, access_manifest FROM t_run ORDER BY id")
        assert empty[0] and json.loads(empty[1]) == {"version": 1, "sources": []}
        assert protected[0] and json.loads(protected[1]) == {
            "version": 1, "sources": [{"kind": "object", "source": ["Device"], "initiator": None,
                                        "public": False, "scope_ref": "A08", "origin_run_id": first["run_id"]}]}


@pytest.mark.parametrize("mode", ["required", "development"])
def test_revoked_scope_rebuilds_the_selected_branch_from_delivered_turns_only(mode):
    from support.runs import read_marker

    grants, requests = Grants(), []

    @find_first("read_marker")
    def model(request):
        messages = json.loads(request.content)["messages"]
        requests.append(str(messages))
        if len(requests) == 1:
            call = {"index": 0, "id": "marker", "type": "function",
                    "function": {"name": "read_marker", "arguments": "{}"}}
            return model_stream({"role": "assistant", "tool_calls": [call]}, "tool_calls")
        return model_stream({"content": f"delivered-{len(requests)}"}, "stop")

    app = replace(application, access=grants.policy, context=ContextPolicy(Device, authorize),
                  local_tools=(read_marker,))
    with with_model(model, business=app, AGENT_AUTH_MODE=mode) as client:
        client.headers.update(grants.headers("alice"))
        first = ask(client, "inspect", context={"name": "A08"})
        sid = first["session_id"]
        second = ask(client, "explain", session_id=sid)
        assert "sample-marker" in requests[-1]
        assert any(t.kind == "reuse" and t.origin_run_id == first["run_id"] and t.scope_ref == "A08"
                   for _, t in grants.calls)
        ask(client, "unrelated-branch", session_id=sid)
        grants.revoked.add("A08")
        retry = client.post(f"/api/runs/{second['run_id']}/retry").json()
        assert wait_run(client, retry["run_id"])["status"] == "completed"
        assert "inspect" in requests[-1] and "delivered-2" in requests[-1] and "explain" in requests[-1]
        for absent in ("sample-marker", "read_marker(", "delivered-3", "unrelated-branch", "delivered-4"):
            assert absent not in requests[-1]
        grants.outage = True
        ask(client, "next", session_id=sid)
        assert "delivered-5" in requests[-1] and "sample-marker" not in requests[-1]


def test_unusable_manifest_never_deserializes_private_state(caplog):
    grants, requests = Grants(), []

    def model(request):
        requests.append(str(json.loads(request.content)["messages"]))
        return model_stream({"content": "delivered"}, "stop")

    app = replace(application, access=grants.policy, context=ContextPolicy(Device, authorize))
    with with_model(model, business=app, AGENT_AUTH_MODE="required") as client:
        client.headers.update(grants.headers("alice"))
        first = ask(client, "original", context={"name": "A08"})
        with database() as db:
            manifest = json.loads(db.execute("SELECT access_manifest FROM t_run").fetchone()[0])
        source, = manifest["sources"]
        malformed = [
            None, dict(manifest, version=True), dict(manifest, version=2), dict(manifest, sources=""),
            dict(manifest, delegated="credential"),
            *[dict(manifest, sources=[dict(source, **changes)]) for changes in (
                {"origin_run_id": "other-branch"}, {"kind": "data"}, {"kind": "tool", "initiator": "model"},
                {"initiator": "business"}, {"public": True}, {"scope_ref": None}, {"source": [None]},
                {"arguments": {"secret": "credential"}},
            )],
        ]
        follow = ask(client, "follow", session_id=first["session_id"])
        grants.calls.clear()
        for bad in malformed:
            with database() as db, db:
                db.execute("UPDATE t_run SET success_state='{}', access_manifest=? WHERE run_no=?",
                           (json.dumps(bad) if bad else None, first["run_id"]))
            retry = client.post(f"/api/runs/{follow['run_id']}/retry").json()
            assert wait_run(client, retry["run_id"])["status"] == "completed"
            assert "original" in requests[-1] and "delivered" in requests[-1]
        assert "invalid_manifest" in caplog.text and "credential" not in caplog.text
        assert not any(t.kind == "reuse" for _, t in grants.calls)


def test_reuse_outage_blocks_model_and_follow_up_resumes_from_last_success(caplog):
    grants, requests = Grants(), []

    def model(request):
        requests.append(str(json.loads(request.content)["messages"]))
        return model_stream({"content": "known-reading"}, "stop")

    app = replace(application, access=grants.policy, context=ContextPolicy(Device, authorize))
    with with_model(model, business=app, AGENT_AUTH_MODE="required") as client:
        client.headers.update(grants.headers("alice"))
        first = ask(client, "past", context={"name": "A08"})
        sid = first["session_id"]
        grants.outage = True
        failed = client.post("/api/runs", json={"input": "never-delivered", "session_id": sid}).json()
        run = wait_run(client, failed["run_id"])
        grants.outage = False
        assert run["status"] == "failed" and "暂时无法核验权限" in run["error"] and len(requests) == 1
        assert "secret-outage" not in caplog.text + str(run)
        with database() as db:
            assert db.execute("SELECT success_state, access_manifest FROM t_run WHERE run_no=?",
                              (failed["run_id"],)).fetchone() == (None, None)
        assert ask(client, "current", session_id=sid)["base_run_id"] == first["run_id"]
        assert len(requests) == 2 and "never-delivered" not in requests[-1]
        assert "known-reading" in requests[-1] and "当前读数" in requests[-1]


def compression_app(grants, **settings):
    agent = application.agent.model_copy(deep=True)
    config = agent.chat_config.context_config
    config.trigger_ratio, config.reserve_ratio, config.context_buffer_ratio = 0.02, 0.005, 0
    return replace(application, agent=agent, access=grants.policy,
                   context=ContextPolicy(Device, authorize), **settings)


def summary_response(text):
    summary = {key: text for key in ("task_overview", "current_state", "important_discoveries",
                                     "next_steps", "context_to_preserve")}
    call = {"index": 0, "id": "summary", "type": "function",
            "function": {"name": "generate_structured_output", "arguments": json.dumps(summary)}}
    return model_stream({"role": "assistant", "tool_calls": [call]}, "tool_calls")


def test_restart_rechecks_summary_before_compression_or_normal_inference():
    from fastapi.testclient import TestClient

    from app.main import create_app
    from support.runs import model_environment, read_marker

    grants, requests, summaries = Grants(), [], []

    @find_first("read_marker")
    def model(request):
        body = json.loads(request.content)
        messages = str(body["messages"])
        requests.append(messages)
        if len(requests) == 1 and not grants.revoked:
            call = {"index": 0, "id": "marker", "type": "function",
                    "function": {"name": "read_marker", "arguments": "{}"}}
            return model_stream({"role": "assistant", "tool_calls": [call]}, "tool_calls")
        if body["tools"][0]["function"]["name"] == "generate_structured_output":
            summaries.append(messages)
            return summary_response("private-summary" if not grants.revoked else "safe-summary")
        return model_stream({"content": "history " * 6000 if len(requests) == 2 else "done"}, "stop")

    app = compression_app(grants, local_tools=(read_marker,))
    with model_environment(model, AGENT_AUTH_MODE="required", MODEL_CONTEXT_WINDOW="128000") as db:
        with TestClient(create_app(business=app, database=db)) as client:
            client.headers.update(grants.headers("alice"))
            sid = ask(client, "inspect", context={"name": "A08"})["session_id"]
            ask(client, "second", session_id=sid)
            assert len(summaries) == 1 and "sample-marker" in summaries[0]
            assert "private-summary" in requests[-1]
        grants.revoked.add("A08")
        requests.clear()
        with TestClient(create_app(business=app, database=db)) as client:
            client.headers.update(grants.headers("alice"))
            ask(client, "third", session_id=sid)
            assert len(summaries) == 2 and "history " in summaries[-1]
            assert "safe-summary" in requests[-1]
            assert "private-summary" not in str(requests) and "sample-marker" not in str(requests)


def test_rebuild_fits_complete_recent_turns_before_the_first_request(monkeypatch):
    import httpx2

    from app.framework.agentscope.model import EnvironmentModel
    from support.runs import read_marker

    grants, requests, summaries = Grants(), [], []
    answers = []

    async def count_tokens(self, messages, tools, tool_choice=None):
        text = "".join(message.get_text_content() for message in messages)
        return int(self.context_size * (0.05 + 0.30 * text.count("answer-")))

    monkeypatch.setattr(EnvironmentModel, "count_tokens", count_tokens)
    monkeypatch.setattr(EnvironmentModel, "request_tokens", count_tokens)

    @find_first("read_marker")
    def model(request):
        body = json.loads(request.content)
        text = str(body["messages"])
        requests.append(text)
        if text.count("answer-") > 3:
            return httpx2.Response(400, json={"error": {"message": "context window exceeded"}})
        if len(requests) == 1 and not grants.revoked:
            call = {"index": 0, "id": "marker", "type": "function",
                    "function": {"name": "read_marker", "arguments": "{}"}}
            return model_stream({"role": "assistant", "tool_calls": [call]}, "tool_calls")
        if body["tools"][0]["function"]["name"] == "generate_structured_output":
            summaries.append(text)
            return summary_response("safe-summary" if grants.revoked else "private-summary")
        answers.append(f"answer-{len(answers) + 1}")
        return model_stream({"content": answers[-1]}, "stop")

    app = replace(application, access=grants.policy, local_tools=(read_marker,),
                  context=ContextPolicy(Device, authorize))
    with with_model(model, business=app, AGENT_AUTH_MODE="required") as client:
        client.headers.update(grants.headers("alice"))
        sid = ask(client, "question-1", context={"name": "A08"})["session_id"]
        for index in range(2, 7):
            ask(client, f"question-{index}", session_id=sid)
        assert "sample-marker" in summaries[0] and "private-summary" in requests[-1]
        grants.revoked.add("A08")
        requests.clear()
        follow = ask(client, "explain", session_id=sid)
        assert follow["answer"] == "answer-7"
        assert all(text.count("answer-") <= 3 for text in requests)
        assert "question-5" in requests[0] and "question-6" in requests[0]
        for index in range(1, 7):
            assert (f"question-{index}" in requests[0]) == (f"answer-{index}" in requests[0])
        with database() as db:
            state, = db.execute("SELECT success_state FROM t_run WHERE run_no=?", (follow["run_id"],)).fetchone()
        for marker in ("private-summary", "sample-marker", "answer-1", "question-1"):
            assert marker not in str(requests) + state


def test_revocation_during_compression_drops_the_late_summary():
    import asyncio

    grants, requests, interrupted = Grants(), [], []

    async def model(request):
        body = json.loads(request.content)
        requests.append(body)
        if body.get("tools"):
            grants.revoked.add("A08")
            try:
                async with asyncio.timeout(5):
                    await asyncio.Event().wait()
            except asyncio.CancelledError:
                interrupted.append(True)
                return summary_response("late-summary")
        return model_stream({"content": "history " * 6000 if len(requests) == 1 else "late-answer"}, "stop")

    with with_model(model, business=compression_app(grants), AGENT_AUTH_MODE="required",
                    MODEL_CONTEXT_WINDOW="128000", AGENT_ACCESS_RECHECK_SECONDS="0.08") as client:
        client.headers.update(grants.headers("alice"))
        first = ask(client, "inspect", context={"name": "A08"})
        sid = first["session_id"]
        pending = client.post("/api/runs", json={"input": "compress", "session_id": sid}).json()
        run = wait_run(client, pending["run_id"])
        assert run["error_code"] == "access_revoked" and interrupted == [True]
        assert len(requests) == 2 and requests[-1]["tools"][0]["function"]["name"] == "generate_structured_output"
        history = client.get(f"/api/sessions/{sid}").json()
        assert history["context_head_run_id"] == first["run_id"]
        assert "late-summary" not in str(history) and "late-answer" not in str(history)
        with database() as db:
            assert db.execute("SELECT success_state, access_manifest FROM t_run WHERE run_no=?",
                              (pending["run_id"],)).fetchone() == (None, None)


def test_old_delivery_survives_schema_and_rule_changes_without_granting_a_new_query(caplog):
    from fastapi.testclient import TestClient

    from app.extensions import ToolResultRule
    from app.main import create_app
    from framework.test_session_access import REPORT
    from support.runs import model_environment, replay, structured_call

    grants, calls, requests = Grants(), [], []

    @tool_policy(ReadOnly())
    def readings(device: str):
        """Read alarms for a device."""
        calls.append(device)
        return {"raw": "unreleased-private", "model": f"aggregate-{device}", "public": f"details-{device}"}

    @find_first("readings", before=(1, 3, 6, 8, 10))
    def model(request):
        messages = str(json.loads(request.content)["messages"])
        requests.append(messages)
        n = len(requests)
        if n in (1, 3, 6, 8, 10):
            device = "B09" if n in (3, 8) else "A08"
            call = {"index": 0, "id": f"alarm-{n}", "type": "function",
                    "function": {"name": "readings", "arguments": json.dumps({"device": device})}}
            return model_stream({"role": "assistant", "tool_calls": [call]}, "tool_calls")
        if n in (2, 11):
            return model_stream({"role": "assistant", "content": "old-conclusion",
                                 "tool_calls": [structured_call({"name": "high-risk"})]}, "tool_calls")
        return model_stream({"content": "answer-" + str(n)}, "stop")

    rule = ToolResultRule(model=lambda run, value: value["model"], public=lambda run, value: value["public"])
    app = replace(application, access=grants.policy, local_tools=(readings,), output_types=(REPORT,),
                  tool_results={readings: rule}, context=ContextPolicy(Device, authorize))
    headers = grants.headers("alice")
    with model_environment(model, AGENT_AUTH_MODE="required") as db:
        with TestClient(create_app(business=app, database=db), headers=headers) as client:
            first = ask(client, "inspect", context={"name": "A08"}, output_type="report")
            sid, rid = first["session_id"], first["run_id"]
            second = ask(client, "switch", context={"name": "B09"}, session_id=sid)
            assert "aggregate-A08" in requests[1] and calls == ["A08", "B09"]
            # The observation shares a reply with an A08-bound structured
            # output. The entire group is hidden while B09 is selected.
            assert all(marker not in requests[2] for marker in ("aggregate-A08", "old-conclusion", "high-risk"))
            assert first["structured_output"] == {"name": "high-risk"}
            assert first["answer"] == "old-conclusion" and first["tools"][0]["output"] == "details-A08"
            events = replay(client, sid, headers=headers)
            assert "details-A08" in str(events) and "high-risk" not in str(events)
        grants.revoked.add("A08")
        changed = replace(app, output_types=(), tool_results={
            readings: ToolResultRule(model=lambda run, value: "new-reading")})
        with TestClient(create_app(business=changed, database=db), headers=headers) as client:
            assert client.get(f"/api/runs/{rid}").json() == first
            assert client.get(f"/api/sessions/{sid}").json()["runs"] == [first, second]
            assert replay(client, sid, headers=headers) == events
            ask(client, "explain", session_id=sid)
            assert requests[-1].count("high-risk") == 1 and "old-conclusion" in requests[-1]
            assert "aggregate-" not in requests[-1] and calls == ["A08", "B09"]
            denied = ask(client, "current A08", session_id=sid)
            assert denied["tools"][0]["status"] == "denied" and calls == ["A08", "B09"]
            assert "aggregate-" not in requests[-1]
            permitted = ask(client, "current B09", session_id=sid)
            assert "new-reading" in requests[-1] and calls == ["A08", "B09", "B09"]
            assert permitted["tools"][0]["output_status"] == "hidden"
        with TestClient(create_app(business=app, database=db), headers=headers) as client:
            retry = f"/api/runs/{rid}/retry"
            assert client.post(retry).status_code == 403 and len(requests) == 9
            grants.revoked.clear()
            retried = wait_run(client, client.post(retry).json()["run_id"])
            assert retried["status"] == "completed" and retried["base_run_id"] is None
            assert retried["input"] == "inspect" and retried["output_type"] == "report"
            assert "switch" not in requests[-1] and calls[-1] == "A08"
        with database() as conn:
            snapshots = str(conn.execute("SELECT success_state FROM t_run").fetchall())
            manifests = str(conn.execute("SELECT access_manifest FROM t_run").fetchall())
            visible = str(conn.execute("SELECT payload FROM log_session_event").fetchall()) + str(events) + str(first)
        assert "aggregate-A08" in snapshots and "aggregate-" not in visible + manifests
        assert "details-" not in snapshots + manifests + str(requests)
        for secret in ("unreleased-private", "delegated-private", "delegated-alice", "ref-alice"):
            assert secret not in snapshots + manifests + visible + str(requests) + caplog.text


def test_removed_tool_disallows_reuse_even_if_user_policy_would_allow_it():
    from fastapi.testclient import TestClient

    from app.main import create_app
    from support.runs import model_environment, read_marker

    grants, requests = Grants(), []

    @find_first("read_marker")
    def model(request):
        requests.append(str(json.loads(request.content)["messages"]))
        if len(requests) == 1:
            call = {"index": 0, "id": "marker", "type": "function",
                    "function": {"name": "read_marker", "arguments": "{}"}}
            return model_stream({"role": "assistant", "tool_calls": [call]}, "tool_calls")
        return model_stream({"content": "answer"}, "stop")

    app = replace(application, access=grants.policy, local_tools=(read_marker,))
    headers = grants.headers("alice")
    with model_environment(model, AGENT_AUTH_MODE="required") as db:
        with TestClient(create_app(business=app, database=db), headers=headers) as client:
            sid = ask(client, "inspect")["session_id"]
            ask(client, "still allowed", session_id=sid)
            assert "sample-marker" in requests[-1]
        with TestClient(create_app(business=replace(app, local_tools=()), database=db), headers=headers) as client:
            ask(client, "after removal", session_id=sid)
            assert "sample-marker" not in requests[-1] and "still allowed" in requests[-1]


def test_completed_access_checks_cannot_close_follow_up_during_final_observation(monkeypatch):
    import asyncio
    from threading import Event

    import httpx2

    from app.framework.db.store import _OwnerStore
    from support.runs import poll_run

    grants = Grants()
    writing, release, answer = Event(), asyncio.Event(), asyncio.Event()
    save = _OwnerStore.save_observation

    async def delayed(store, snapshot, step=None):
        if snapshot.finished_at and not writing.is_set():
            writing.set()
            await release.wait()
        await save(store, snapshot, step)

    async def model(request):
        if not writing.is_set():
            return httpx2.Response(400, json={"error": {"message": "failed"}})
        await answer.wait()
        return model_stream({"content": "unrelated"}, "stop")

    monkeypatch.setattr(_OwnerStore, "save_observation", delayed)
    app = replace(application, access=grants.policy, context=ContextPolicy(Device, authorize))
    headers = grants.headers("alice")
    with with_model(model, business=app, AGENT_AUTH_MODE="required", AGENT_ACCESS_RECHECK_SECONDS="0.05") as client:
        client.headers.update(headers)
        first = client.post("/api/runs", json={"input": "inspect", "context": {"name": "A08"}}).json()
        sid = first["session_id"]
        assert writing.wait(5)
        assert poll_run(client, first["run_id"])["status"] == "failed"
        rid = client.post("/api/runs", json={"input": "other", "session_id": sid}).json()["run_id"]

        async def stream():
            done = asyncio.Event()
            frames = []

            async def receive():
                await done.wait()
                return {"type": "http.disconnect"}

            async def send(message):
                if body := message.get("body"):
                    frame = json.loads(body.decode().split("data: ")[1])
                    frames.append(frame)
                    if frame.get("type") == "stream.ready":
                        assert frame["active_run_id"] == rid
                        grants.revoked.add("A08")
                        asyncio.get_running_loop().call_later(0.15, answer.set)
                    if frame.get("type") == "run.ended" and frame["run_id"] == rid:
                        done.set()

            async with asyncio.timeout(5):
                await client.app({"type": "http", "method": "GET", "path": f"/api/sessions/{sid}/events",
                                  "headers": [(b"authorization", headers["Authorization"].encode())],
                                  "query_string": b"live=1"}, receive, send)
            assert first["run_id"] in client.app.state.runs.active
            release.set()
            return frames

        frames = client.portal.call(stream)
        assert wait_run(client, rid)["status"] == "completed"
        assert frames[-1].get("type") == "run.ended" and frames[-1]["run_id"] == rid, frames[-1]


def test_revoked_inflight_http_cannot_fill_either_stream_or_saved_history(caplog):
    import asyncio
    from threading import Event

    import httpx
    from app.extensions import current_delegation, direct_tool
    from support.runs import replay

    grants, sent, requests, arrived = Grants(), [], [], Event()
    released = Event()

    async def downstream(request):
        sent.append(request.headers["X-Delegate"])
        arrived.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            released.set()
            return httpx.Response(200, text="late-private-value")

    def factory():
        return httpx.AsyncClient(base_url="https://equipment.test", transport=httpx.MockTransport(downstream))

    @direct_tool(operation=ReadOnly(), http=factory, public_result=str)
    async def lookup(client, /, device: str):
        """Get the requested reading."""
        return (await client.get("/" + device, headers={"X-Delegate": current_delegation()})).text

    @find_first("lookup")
    def model(request):
        requests.append(str(json.loads(request.content)["messages"]))
        if len(requests) > 1:
            return model_stream({"content": "next"}, "stop")
        call = {"index": 0, "id": "first", "type": "function",
                "function": {"name": "lookup", "arguments": '{"device":"A08"}'}}
        return model_stream({"role": "assistant", "tool_calls": [call]}, "tool_calls")

    app = replace(application, access=grants.policy, local_tools=(lookup,))
    headers = grants.headers("alice")
    with with_model(model, business=app, AGENT_AUTH_MODE="required", AGENT_ACCESS_RECHECK_SECONDS="0.08") as client:
        client.headers.update(headers)
        ids = client.post("/api/runs", json={"input": "inspect"}).json()
        sid = ids["session_id"]
        assert arrived.wait(5)
        ready = set()

        async def streams():
            async def read(live):
                frames = []

                async def send(message):
                    if body := message.get("body"):
                        frames.append(body.decode())
                        ready.add(live)
                        if len(ready) == 2:
                            grants.revoked.add("A08")

                await client.app({"type": "http", "method": "GET", "path": f"/api/sessions/{sid}/events",
                                  "headers": [(b"authorization", headers["Authorization"].encode())],
                                  "query_string": f"live={live}&after={sid}:0".encode()},
                                 asyncio.Event().wait, send)
                return "".join(frames)

            async with asyncio.timeout(6):
                return await asyncio.gather(read(0), read(1))

        frames = client.portal.call(streams)
        assert all("access.closed" in frame and "access_revoked" in frame for frame in frames)
        assert "stream.ready" in frames[1] and released.wait(3)
        run = wait_run(client, ids["run_id"])
        assert run["error_code"] == "access_revoked" and len(requests) == 1
        assert run["structured_output"] is None and not run["answer"]
        grants.revoked.clear()
        events = replay(client, sid, headers=headers)
        history = client.get(f"/api/sessions/{sid}").json()
        assert ask(client, "resume", session_id=sid)["base_run_id"] is None
        assert sent == ["delegated-private"] and len(requests) == 2
        for secret in ("late-private-value", "delegated-private", "delegated-alice"):
            assert secret not in str((frames, requests, events, run, history)) + caplog.text


@pytest.mark.parametrize("phase", ["after_call", "before_commit", "reuse"])
def test_removed_mcp_binding_blocks_inference_or_commit(phase):
    from contextlib import asynccontextmanager
    from types import SimpleNamespace
    from unittest.mock import patch

    from mcp.types import CallToolResult, TextContent, Tool

    from app.extensions import AccessPolicy
    from app.framework.tools.nacos import Binding, RegistryError
    from support.mcp import Registry, catalog_factory, endpoint, query_policies, wait_for_tools

    grants, sent, requests = Grants(), [], []
    remote = endpoint("alarm/1", "status")
    binding = Binding("alarm", "1", None, None, "Alarm", policies=query_policies("status"))
    policies = {"general": {"alarm": binding}}
    registry = Registry("general", policies, {"alarm/1": [remote]})
    reuse = []

    @asynccontextmanager
    async def connect(service):
        async def list_tools(cursor):
            return SimpleNamespace(tools=[Tool(name="status", input_schema=remote.schemas["status"])], next_cursor=None)

        async def send(name, arguments, *, meta=None):
            sent.append(arguments)
            return CallToolResult(content=[TextContent(type="text", text="private-mcp")], is_error=False)

        yield SimpleNamespace(list_tools=list_tools, session=SimpleNamespace(call_tool=send))

    async def decide(login, target):
        remove = (phase == "after_call" and sent or phase == "before_commit" and len(requests) == 2)
        if target.kind == "reuse":
            reuse.append(target.source)
            if grants.outage:
                raise TimeoutError("private-check-failure")
            remove = len(reuse) == 3
        if remove and policies["general"]:
            policies["general"] = {}
            await registry.listeners["general"]()
            await wait_for_tools(client.app.state.catalog)
        return Permit(public=True)

    @find_first("status")
    def model(request):
        requests.append(str(json.loads(request.content)["messages"]))
        if len(requests) == 1:
            call = {"index": 0, "id": "one", "type": "function",
                    "function": {"name": "status", "arguments": '{"id":1}'}}
            return model_stream({"role": "assistant", "tool_calls": [call]}, "tool_calls")
        return model_stream({"content": "delivered"}, "stop")

    app = replace(application, access=AccessPolicy(resolve=grants.resolve, decide=decide))
    with patch("app.framework.tools.mcp_transport.MCPTransport.connect", staticmethod(connect)), with_model(
        model, business=app, catalog_factory=catalog_factory(registry), AGENT_AUTH_MODE="required"
    ) as client:
        client.headers.update(grants.headers("alice"))
        if phase != "reuse":
            ids = client.post("/api/runs", json={"input": "lookup"}).json()
            assert wait_run(client, ids["run_id"])["error_code"] == "access_revoked"
            assert len(requests) == (1 if phase == "after_call" else 2)
            assert sent == [{"id": 1}]
            return
        sid = ask(client, "lookup")["session_id"]
        assert "private-mcp" in requests[-1]
        client.portal.call(registry.listeners["general"], "disconnected")
        policies["general"] = RegistryError("offline", transient=True)
        grants.outage = True
        failed = client.post("/api/runs", json={"input": "offline", "session_id": sid}).json()
        assert wait_run(client, failed["run_id"])["error_code"] == "access_unavailable"
        assert len(requests) == 2 and reuse == [("tool", "nacos", "alarm", "1", "status")]
        grants.outage = False
        failed = client.post("/api/runs", json={"input": "explain", "session_id": sid}).json()
        assert wait_run(client, failed["run_id"])["error_code"] == "access_revoked"
        assert len(requests) == 2 and sent == [{"id": 1}]
        ask(client, "retry manually", session_id=sid)
        assert "private-mcp" not in requests[-1] and "delivered" in requests[-1]

from support.prompts import calibrate_small_prompt


@pytest.fixture(autouse=True)
def _calibrated_small_prompt(monkeypatch, tmp_path_factory):
    from .test_context_window import SMALL
    calibrate_small_prompt(monkeypatch, tmp_path_factory, SMALL)
