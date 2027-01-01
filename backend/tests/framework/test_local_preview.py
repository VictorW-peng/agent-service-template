"""Loopback HTTP and SSE with the real SDK, replacing only the upstream network."""
import asyncio
import json
import httpx2 as httpx
import pytest
from support.runs import model_stream, replay, with_model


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
        if kind == "thinking.delta":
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
        if item["type"] == "thinking.delta":
            finish.set()

    headers = {"X-Local-Preview": "obsolete"}
    with with_model(respond, MODEL_THINKING_PARAM="thinking.type") as client, ThreadPoolExecutor(1) as executor:
        ids = client.post("/api/runs", headers=headers, json={"input": "test"}).json()
        live = executor.submit(replay, client, ids["session_id"], live=True, peer="127.0.0.1",
                               headers=headers, opened=ready, on_frame=observe)
        try:
            assert ready.wait(3) and started.wait(3)
            assert "thinking.delta" not in seen
            if cancel:
                assert client.post("/api/runs/" + ids["run_id"] + "/stop").status_code == 202
        finally:
            client.portal.call(release.set)
        rows = live.result(timeout=6)
        if cancel:
            assert rows[-1]["status"] == "stopped" and "HELD" not in str(rows)
        else:
            assert rows[-1]["status"] == "completed"
            assert seen.index("thinking.started") < seen.index("thinking.delta") < seen.index("answer.delta")
