"""Loopback HTTP and SSE with the real SDK, replacing only the upstream network."""
import asyncio
import json
import secrets
from contextlib import contextmanager

import httpx2 as httpx
import pytest
from fastapi.testclient import TestClient

from app.bootstrap import create_app
from support.runs import model_environment, model_stream, replay, wait_run

ORIGIN = "http://127.0.0.1:15001"
LOCAL = dict(OPENAI_BASE_URL="https://api.deepseek.com/v1", SERVER_HOST="127.0.0.1",
             MODEL_THINKING_PARAM="thinking.type", MODEL_THINKING_DESCRIPTION="local_live",
             MODEL_GENERATION_PARAMS='{"thinking":{"type":"enabled"}}')


@contextmanager
def local_client(model, *, business=None, **env):
    with model_environment(model, **{**LOCAL, **env}) as database:
        app = create_app(database=database, **({"business": business} if business else {}))
        with TestClient(app, base_url=ORIGIN, client=("127.0.0.1", 51000)) as client:
            yield client


def test_local_preview_is_an_explicit_capability():
    with local_client(None) as client:
        assert client.get("/api/app").json()["local_thinking_preview"] is True
    with local_client(None, MODEL_THINKING_DESCRIPTION="public_outline") as client:
        assert "local_thinking_preview" not in client.get("/api/app").json()


@pytest.mark.parametrize("env", [
    dict(OPENAI_BASE_URL="https://api.deepseek.com.invalid/v1"),
    dict(OPENAI_BASE_URL="http://api.deepseek.com"),
    dict(SERVER_HOST="0.0.0.0"),
    dict(MODEL_THINKING_PARAM="none", MODEL_GENERATION_PARAMS="{}"),
])
def test_incompatible_deployment_rejects_local_preview(env):
    with pytest.raises(ValueError, match="local_live"), local_client(None, **env):
        pytest.fail("unsafe preview enabled")


def page():
    return {"Origin": ORIGIN, "Host": "127.0.0.1:15001", "X-Local-Preview": secrets.token_hex(32)}


def test_live_before_any_content_is_page_bound_and_not_replayed(caplog):
    headers = page()
    sent = []
    pieces = ["MARKER_一", "  二\n\n  <script>三</script>"]
    gates = [asyncio.Event(), asyncio.Event()]

    class Controlled(httpx.AsyncByteStream):
        async def __aiter__(self):
            for text, gate in zip(pieces, gates):
                yield model_stream({"reasoning_content": text}, None).content
                await asyncio.wait_for(gate.wait(), 2)
            yield model_stream({"content": "[思路] 方法\n[回答]\n答案"}, "stop").content

    def respond(request):
        sent.append(request.content)
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, stream=Controlled())

    def observe(item):
        if item["type"] == "thinking.preview":
            assert item["text"] == pieces[item["n"] - 1]
            gates[item["n"] - 1].set()

    with local_client(respond) as client:
        ids = client.post("/api/runs", json={"input": "题目"}, headers=headers).json()
        sid = ids["session_id"]
        rows = replay(client, sid, live=True, headers=headers, peer="127.0.0.1", on_frame=observe)
        kinds = [r["type"] for r in rows]
        assert kinds.count("thinking.preview") == 2
        assert kinds.index("stream.ready") < kinds.index("thinking.preview") < kinds.index("thinking.finished")
        assert kinds.index("thinking.started") < kinds.index("thinking.preview") < kinds.index("answer.delta")
        run = wait_run(client, ids["run_id"])
        assert run["answer"] == "答案" and run["thinking"][0]["text"] == "方法\n"
        assert "MARKER_" not in str((run, replay(client, sid), caplog.text, sent))
        assert "MARKER_" not in str(replay(client, sid, live=True, headers=headers, peer="127.0.0.1"))
        assert headers["X-Local-Preview"] not in str((rows, caplog.text))
        assert len(sent) == 1


@pytest.mark.parametrize("case", ["other", "foreign", "disabled", "public", "wrong_peer", "alternate", "limited"])
def test_ordinary_subscribers_never_get_preview(case):
    from dataclasses import replace
    from app.bootstrap import application
    from support.runs import read_marker

    class Controlled(httpx.AsyncByteStream):
        async def __aiter__(self):
            field = "reasoning" if case == "alternate" else "reasoning_content"
            yield model_stream({field: "LOCAL_PRIVATE_SAMPLE"}, None).content
            await asyncio.sleep(.12)
            yield model_stream({"content": "正常回答"}, "stop").content

    def respond(request):
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, stream=Controlled())

    headers = page()
    business = replace(application, local_tools=(read_marker,)) if case == "limited" else application
    with local_client(respond, business=business) as client:
        result = client.post("/api/runs", json={"input": "题", "thinking_enabled": case != "disabled"},
                             headers=headers).json()
        subscriber = page() if case == "other" else headers
        if case == "foreign":
            subscriber["Origin"] = "https://example.invalid"
        rows = replay(client, result["session_id"], live=case != "public", headers=subscriber,
                      peer="192.0.2.3" if case == "wrong_peer" else "127.0.0.1")
        assert rows[-1]["status"] == "completed"
        assert "LOCAL_PRIVATE_SAMPLE" not in str(rows)
        assert not any(row["type"] == "thinking.preview" for row in rows)


def test_oversized_pending_prefix_is_truncated_at_utf8_boundary():
    gate = asyncio.Event()
    headers = page()

    class Large(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield model_stream({"reasoning_content": "中" * 25000}, None).content
            await asyncio.wait_for(gate.wait(), 3)
            yield model_stream({"content": "仍能回答"}, "stop").content

    def respond(request):
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, stream=Large())

    def observe(item):
        if item.get("truncated"):
            gate.set()

    with local_client(respond) as client:
        result = client.post("/api/runs", json={"input": "题"}, headers=headers).json()
        cursors = []
        rows = replay(client, result["session_id"], live=True, headers=headers, peer="127.0.0.1",
                      cursors=cursors, on_frame=observe)
        frames = [r for r in rows if r["type"] == "thinking.preview"]
        assert frames and frames[-1]["truncated"] and len(frames) <= 128
        assert [r["n"] for r in frames] == list(range(1, len(frames) + 1))
        assert "".join(r["text"] for r in frames) == "中" * (65536 // 3)
        assert all(len(r["text"].encode()) <= 4096 for r in frames)
        assert rows[-1]["status"] == "completed"
        assert [int(c.split(":")[-1]) for c in cursors] == list(range(1, len(cursors) + 1))


def test_public_tools_each_have_a_separate_live_block():
    from dataclasses import replace
    from app.bootstrap import application
    from app.extensions import ReadOnly, report_tool_progress, tool_policy
    from support.runs import find_response

    gates = [asyncio.Event() for _ in range(3)]
    executed, requests = [], []

    @tool_policy(ReadOnly())
    async def read_page(number: int) -> str:
        """Read public sample data."""
        executed.append(number)
        await report_tool_progress("page", number)
        return f"page {number}"

    class Controlled(httpx.AsyncByteStream):
        def __init__(self, i):
            self.i = i

        async def __aiter__(self):
            i = self.i
            yield model_stream({"reasoning_content": f"sample-{i}"}, None).content
            await asyncio.wait_for(gates[i].wait(), 3)
            if i < 2:
                call = dict(index=0, id=f"call-{i}", type="function", function=dict(
                    name="read_page", arguments=json.dumps({"number": i + 1})))
                yield model_stream({"tool_calls": [call]}, "tool_calls").content
            else:
                yield model_stream({"content": "done"}, "stop").content

    def respond(request):
        requests.append(request.content)
        if len(requests) == 1:
            return find_response("read_page")
        return httpx.Response(200, headers={"content-type": "text/event-stream"},
                              stream=Controlled(len(requests) - 2))

    def observe(item):
        if item["type"] == "thinking.preview":
            i = len(executed)
            assert (item["n"], item["text"]) == (1, f"sample-{i}")
            gates[i].set()

    headers = page()
    business = replace(application, local_tools=(read_page,), public_outline_tools=(read_page,))
    with local_client(respond, business=business) as client:
        ids = client.post("/api/runs", headers=headers, json={"input": "pages"}).json()
        rows = replay(client, ids["session_id"], live=True, headers=headers, peer="127.0.0.1", on_frame=observe)
        assert rows[-1]["status"] == "completed" and executed == [1, 2] and len(requests) == 4
        assert [r["type"] for r in rows if r["type"] in ("thinking.preview", "tool.started", "tool.finished")] == [
            "thinking.preview", "tool.started", "tool.finished", "thinking.preview",
            "tool.started", "tool.finished", "thinking.preview"]
        assert not any(b"sample-" in req for req in requests)
        assert "sample-" not in str(replay(client, ids["session_id"]))


def test_late_subscription_never_replays_finished_reasoning():
    from support.runs import streamed_reply

    def respond(request):
        return streamed_reply({"reasoning_content": "early-secret"}, {"content": "done"})

    headers = page()
    with local_client(respond) as client:
        ids = client.post("/api/runs", headers=headers, json={"input": "late"}).json()
        assert wait_run(client, ids["run_id"])["answer"] == "done"
        rows = replay(client, ids["session_id"], live=True, headers=headers, peer="127.0.0.1")
        assert any(r["type"] == "thinking.finished" for r in rows)
        assert "early-secret" not in str(rows)


@pytest.mark.parametrize("cancel", [False, True])
def test_start_commit_gates_live_delivery_and_stop_drops_pending_prefix(monkeypatch, cancel):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event
    from app.framework.db.store import _OwnerStore

    started = Event()
    ready = Event()
    release = asyncio.Event()
    finish = asyncio.Event()
    append = _OwnerStore.append

    async def delayed(store, rid, kind, payload, **kwargs):
        if kind == "thinking.started":
            started.set()
            await asyncio.wait_for(release.wait(), 4)
        return await append(store, rid, kind, payload, **kwargs)

    monkeypatch.setattr(_OwnerStore, "append", delayed)

    class Delayed(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield model_stream({"reasoning_content": "HELD"}, None).content
            await asyncio.wait_for(finish.wait(), 5)
            yield model_stream({"content": "ok"}, "stop").content

    def respond(request):
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, stream=Delayed())

    seen = []

    def observe(item):
        seen.append(item["type"])
        if item["type"] == "thinking.preview":
            finish.set()

    headers = page()
    with local_client(respond) as client, ThreadPoolExecutor(1) as executor:
        ids = client.post("/api/runs", headers=headers, json={"input": "test"}).json()
        live = executor.submit(replay, client, ids["session_id"], live=True, peer="127.0.0.1",
                               headers=headers, opened=ready, on_frame=observe)
        try:
            assert ready.wait(3) and started.wait(3)
            assert "thinking.preview" not in seen
            if cancel:
                assert client.post("/api/runs/" + ids["run_id"] + "/stop").status_code == 202
        finally:
            client.portal.call(release.set)
        rows = live.result(timeout=6)
        if cancel:
            assert rows[-1]["status"] == "stopped" and "HELD" not in str(rows)
        else:
            assert rows[-1]["status"] == "completed"
            assert seen.index("thinking.started") < seen.index("thinking.preview") < seen.index("answer.delta")
