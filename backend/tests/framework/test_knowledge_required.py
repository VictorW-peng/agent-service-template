"""Observe mandatory searches and checked answers through the public run API."""
import asyncio
import json
from threading import Event

import httpx
import httpx2
import pytest

from app.extensions import KnowledgePlan, RunHooks
from support.knowledge import chunk, deployment, search_response, weknora
from support.runs import find_response, model_stream, replay, wait_run, with_model
from .test_knowledge_auto import ask, assistant, configure


def test_required_search_is_independent_of_hits_and_ordinary_failures(deployment, weknora):
    configure(deployment, libraries={"cases": {"id": "kb-2", "enabled": True},
                                     "safety": {"id": "kb-1", "enabled": True},
                                     "manual": {"id": "kb-3", "enabled": True}})
    cases = chunk(knowledge_base_id="kb-2", content="维修案例")
    weknora(search_response(cases), search_response(chunk()), httpx.ReadTimeout("manual"),
            search_response(cases), httpx.ReadTimeout("safety"), search_response(),
            search_response(cases), search_response(), search_response())

    def model(request):
        return model_stream({"content": "需要停机[1]。"}, "stop")

    with with_model(model, business=assistant(knowledge=KnowledgePlan(required=("safety",)))) as client:
        ordinary, missing, empty = ask(client), ask(client), ask(client)
        events = replay(client, missing["session_id"])
    assert all(run["status"] == "completed" for run in (ordinary, missing, empty))
    assert "需要停机[1]" in ordinary["answer"] and "超时" in ordinary["answer"]
    assert [c["library"] for c in ordinary["citations"]] == ["cases"]
    assert "需要停机" not in str((missing, events)) and not missing["citations"]
    assert "必查" in missing["answer"] and "超时" in missing["answer"]
    assert "需要停机[1]" in empty["answer"] and "未找到匹配" in empty["answer"]


def investigate(draft):
    call = dict(index=0, id="search", type="function",
                function=dict(name="search_knowledge", arguments='{"query":"A08"}'))
    return model_stream({"content": draft, "tool_calls": [call]}, "tool_calls")


def test_agentic_required_search_releases_only_subsequent_steps(deployment, weknora):
    queries = weknora(search_response(chunk()))
    observed = []
    replies = iter([model_stream({"content": "未查先答"}, "stop"), find_response("search_knowledge"),
                    investigate("过早结论[1]"), model_stream({"content": "复核[1]。"}, "stop")])

    def model(request):
        observed.append((len(queries), json.loads(request.content)))
        return next(replies)

    with with_model(model, business=assistant(knowledge=KnowledgePlan(required=("safety",)))) as client:
        skipped, checked = ask(client), ask(client)
        events = replay(client, checked["session_id"])
    assert [n for n, _ in observed] == [0, 0, 0, 1]
    assert "尚未查询" in skipped["answer"] and "未查先答" not in skipped["answer"]
    assert "尚未查询" in str(observed[0][1]) and "尚未查询" not in str(observed[-1][1])
    assert checked["answer"] == "复核[1]。" and len(checked["citations"]) == 1
    assert "过早结论" not in str(events)


def watch(client, sid):
    frames, ready, ended = [], Event(), asyncio.Event()

    async def send(message):
        for line in message.get("body", b"").decode().splitlines():
            if line.startswith("data: "):
                frame = json.loads(line[6:])
                frames.append(frame)
                if frame["type"] == "stream.ready":
                    ready.set()
                if frame["type"] == "run.ended":
                    ended.set()

    async def receive():
        await ended.wait()
        return {"type": "http.disconnect"}

    async def stream():
        async with asyncio.timeout(10):
            await client.app({"type": "http", "method": "GET", "path": f"/api/sessions/{sid}/events",
                              "headers": [], "query_string": b"live=1"}, receive, send)

    task = client.portal.start_task_soon(stream)
    assert ready.wait(5)
    return frames, task


@pytest.mark.parametrize("evidence", ["required", "assist"])
def test_visibility_during_verification(deployment, weknora, evidence):
    configure(deployment)
    weknora(search_response(chunk()))
    start, paused, resume = Event(), Event(), Event()

    class Frames(httpx2.AsyncByteStream):
        async def __aiter__(self):
            assert await asyncio.to_thread(start.wait, 8)
            yield model_stream({"content": "停机[1"}, None).content
            paused.set()
            assert await asyncio.to_thread(resume.wait, 8)
            yield model_stream({"content": "]。"}, "stop").content

    def model(request):
        return httpx2.Response(200, headers={"content-type": "text/event-stream"}, stream=Frames())

    plan = KnowledgePlan(required=("safety",), evidence=evidence)
    with with_model(model, business=assistant(knowledge=plan)) as client:
        ids = client.post("/api/runs", json={"input": "A08?"}).json()
        rid, sid = ids["run_id"], ids["session_id"]
        try:
            live, first = watch(client, sid)
            start.set()
            assert paused.wait(5)
            catchup, second = watch(client, sid)
            detail = client.get(f"/api/runs/{rid}").json()
            session = client.get(f"/api/sessions/{sid}").json()
            assert any(f["type"] == "tool.finished" for f in catchup)
            if evidence == "required":
                assert "停机" not in str((live, catchup, detail, session))
            else:
                assert any(f["type"] == "answer.preview" and f["text"] == "停机" for f in live)
        finally:
            start.set()
            resume.set()
        run = wait_run(client, rid)
        first.result()
        second.result()
        for events in (live, catchup, replay(client, sid)):
            assert "".join(f["text"] for f in events if f["type"] == "answer.delta") == "停机[1]。"
        assert run["answer"] == "停机[1]。" and len(run["citations"]) == 1
        assert client.get(f"/api/sessions/{sid}").json()["runs"] == [run]


@pytest.mark.parametrize(("draft", "empty"), [
    ("停机[1][2]", False), ("停机[1][0]", False), ("停机[1][99", False), ("停机", False), ("停机[1]", True),
])
def test_strict_rejects_unverified_answer_as_a_whole(deployment, weknora, draft, empty):
    from agentscope.middleware import MiddlewareBase

    weknora(search_response() if empty else search_response(chunk(), chunk(id="omitted", content="unselected")))
    results, requests = [], []

    async def receive(value):
        results.append(value)

    def bind(run):
        class SelectFirst(MiddlewareBase):
            async def on_reply(self, agent, input_kwargs, next_handler):
                await run.search_knowledge("alarm", for_model=lambda batch: [h.number for h in batch.items[:1]])
                async for event in next_handler(**input_kwargs):
                    yield event

        return RunHooks(middlewares=(SelectFirst(),), after_result=receive)

    def model(request):
        requests.append(json.loads(request.content))
        return model_stream({"content": draft}, "stop")

    plan = KnowledgePlan(required=("safety",), evidence="required")
    with with_model(model, business=assistant(knowledge=plan, bind=bind)) as client:
        run = ask(client)
        events = replay(client, run["session_id"])
    assert run["status"] == "completed"
    assert "unselected" not in str(requests) and ("A08 停机" in str(requests)) == (not empty)
    assert "停机" not in str((run, events, results))
    assert not run["citations"] and not results[0].citations
    assert "依据" in run["answer"] == results[0].answer
    if empty:
        assert "未找到匹配" in run["answer"] and "必查" not in run["answer"]


@pytest.mark.parametrize("final", ["核对[1]。", "没有依据。"])
def test_strict_only_accepts_final_answer_after_last_investigation(deployment, weknora, final):
    configure(deployment, "combined")
    queries = weknora(search_response(chunk()), search_response(chunk(), chunk(id="new")))
    replies = iter([find_response("search_knowledge"), investigate("草稿[1][2]"),
                    model_stream({"content": final}, "stop")])
    plan = KnowledgePlan(required=("safety",), evidence="required")
    with with_model(lambda request: next(replies), business=assistant(knowledge=plan)) as client:
        run = ask(client)
        events = replay(client, run["session_id"])
    assert run["status"] == "completed" and len(queries) == 2
    assert "草稿" not in str((run, events)) and "[2]" not in run["answer"]
    if "[1]" in final:
        assert run["answer"] == final
        assert [c["number"] for c in run["citations"]] == [1]
    else:
        assert "依据" in run["answer"] and run["answer"] != final and not run["citations"]
    assert "".join(f["text"] for f in events if f["type"] == "answer.delta") == run["answer"]


@pytest.mark.parametrize("evidence", ["assist", "required"])
def test_business_lookup_after_reasoning_cannot_validate_earlier_draft(deployment, weknora, evidence):
    from agentscope.middleware import MiddlewareBase

    queries = weknora(search_response(chunk()))
    received = []

    def bind(run):
        class LateSearch(MiddlewareBase):
            async def on_reasoning(self, agent, input_kwargs, next_handler):
                async for event in next_handler():
                    yield event
                received.append(await run.search_knowledge("alarm", for_model=lambda result: [1]))

        return RunHooks(middlewares=(LateSearch(),))

    def model(request):
        return model_stream({"content": "过早判断[1]。"}, "stop")

    plan = KnowledgePlan(required=("safety",), evidence=evidence)
    with with_model(model, business=assistant(knowledge=plan, bind=bind)) as client:
        run = ask(client)
        events = replay(client, run["session_id"])
    assert run["status"] == "completed" and len(queries) == 1 and received[0].items[0].number == 1
    assert "过早判断" not in str((run, events)) and not run["citations"]
    assert run["answer"] and "尚未查询" not in run["answer"]


@pytest.mark.parametrize("phase", ["revoke", "stop", "callback"])
def test_unverified_text_never_becomes_restart_history(deployment, weknora, tmp_path, phase):
    from app.extensions import BusinessFailure, WholeLibrary

    configure(deployment)
    weknora(*[search_response(chunk(content="temporary-source")) for _ in range(3)])
    paused, revoked = Event(), Event()
    requests = []

    async def scope(login, target):
        return None if revoked.is_set() else WholeLibrary()

    async def receive(result):
        if len(requests) == 2 and phase == "callback":
            raise BusinessFailure()

    class Frames(httpx2.AsyncByteStream):
        async def __aiter__(self):
            yield model_stream({"content": "candidate[1]"}, None).content
            paused.set()
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                yield model_stream({"content": "late-reply"}, "stop").content

    def model(request):
        requests.append(json.loads(request.content))
        if len(requests) == 1:
            return model_stream({"content": "draft[1][77]"}, "stop")
        if len(requests) == 2 and phase != "callback":
            return httpx2.Response(200, headers={"content-type": "text/event-stream"}, stream=Frames())
        return model_stream({"content": "checked[1]"}, "stop")

    business = assistant(scope, knowledge=KnowledgePlan(evidence="required"),
                         bind=lambda run: RunHooks(after_result=receive))
    options = dict(business=business, default_storage=True, AGENT_WORKSPACE_DIR=str(tmp_path),
                   AGENT_ACCESS_RECHECK_SECONDS="0.1")
    with with_model(model, **options) as client:
        first = ask(client)
        sid = first["session_id"]
        rid = client.post("/api/runs", json={"input": "then?", "session_id": sid}).json()["run_id"]
        if phase != "callback":
            assert paused.wait(5)
            if phase == "revoke":
                revoked.set()
            else:
                assert client.post(f"/api/runs/{rid}/stop").status_code == 202
        failed = wait_run(client, rid)
        assert failed["status"] == ("stopped" if phase == "stop" else "failed")
        if phase == "revoke":
            assert failed["error_code"] == "access_revoked"
        assert failed["answer"] == ("checked[1]" if phase == "callback" else "")
        assert failed["citations"] == []
    revoked.clear()
    with with_model(model, **options) as client:
        snapshot = client.get(f"/api/sessions/{sid}").json()
        assert snapshot["runs"] == [first, failed]
        assert snapshot["context_head_run_id"] == first["run_id"]
        follow = ask(client, "next?", session_id=sid)
    assert follow["status"] == "completed" and follow["base_run_id"] == first["run_id"]
    assert first["answer"] in str(requests[-1]) and "checked[1]" not in str(requests[-1])
    for marker in ("draft[1]", "[77]", "candidate[1]", "late-reply"):
        assert marker not in str((snapshot, requests))
