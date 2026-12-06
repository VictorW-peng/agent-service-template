"""Loopback-only browser test harness with a deterministic Chat Completions endpoint."""
import asyncio
import json
from pathlib import Path

from fastapi.responses import StreamingResponse
from fastapi.staticfiles import StaticFiles

from app.main import app


release = asyncio.Event()


def frame(delta, reason=None):
    choice = {"index": 0, "delta": delta, "finish_reason": reason}
    chunk = {"id": "browser-test", "object": "chat.completion.chunk", "created": 1,
             "model": "browser-test", "choices": [choice]}
    return f"data: {json.dumps(chunk)}\n\n"


@app.post("/model/release")
async def release_stream():
    release.set()


@app.post("/model/chat/completions")
async def completion(payload: dict):
    messages = payload["messages"]
    history = json.dumps(messages, ensure_ascii=False)

    async def chunks():
        if messages[-1]["role"] == "tool":
            answer = messages[-1]["content"]
        elif "现在的 UTC 时间是多少" in history:
            call = {"index": 0, "type": "function", "id": "clock",
                    "function": {"name": "get_current_time", "arguments": "{}"}}
            yield frame({"role": "assistant", "tool_calls": [call]}, "tool_calls")
            yield "data: [DONE]\n\n"
            return
        elif "TRUNCATE_STREAM" in history:
            yield frame({"content": "partial"})
            return
        elif "LONG_ANSWER" in history:
            answer = "continued" if "x" * 16001 in history else "x" * 16001
        elif "HOLD_STREAM" in history and not any(m["role"] == "assistant" for m in messages):
            release.clear()
            yield frame({"content": "first"})
            await asyncio.wait_for(release.wait(), timeout=15)
            answer = " second"
        else:
            answer = "remembered" if "HOLD_STREAM" in history else "fresh"
        yield frame({"content": answer}, "stop")
        yield "data: [DONE]\n\n"

    return StreamingResponse(chunks(), media_type="text/event-stream")


dist = Path(__file__).resolve().parents[2] / "frontend" / "dist"
app.mount("/", StaticFiles(directory=dist, html=True))
