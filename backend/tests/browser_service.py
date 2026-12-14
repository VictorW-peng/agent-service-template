"""Loopback HTTP test service with the real Agent Service and a deterministic model."""
import asyncio
import json
import os
import tempfile
from contextlib import asynccontextmanager
from functools import partial
from pathlib import Path

from fastapi.responses import StreamingResponse

from app.main import create_app, postgres_database
from app.site import AgentSite
from app.tools.catalog import open_catalog
from http_fixture import sqlite_database


@asynccontextmanager
async def browser_database():
    results = Path(__file__).resolve().parents[2] / "frontend" / "test-results"
    results.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="browser-", dir=results) as directory:
        os.environ["AGENT_PRINCIPAL_ID"] = Path(directory).name
        os.environ["AGENT_WORKSPACE_DIR"] = directory
        database = sqlite_database(Path(directory) / "browser.db")
        if url := os.environ.get("BROWSER_TEST_POSTGRESQL_URL"):
            os.environ["POSTGRESQL_DATABASE_URL"] = url
            database = postgres_database
        async with database() as db:
            yield db


async def lookup(key: str) -> str:
    """Return a test value for the supplied identifier."""
    if key == "amber":
        await asyncio.wait_for(release.wait(), timeout=45)
    return key.upper()


app = create_app(database=browser_database, catalog_factory=partial(open_catalog, local_tools=[lookup]))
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
    questions = [message["content"] for message in messages if message["role"] == "user"]
    # The SDK may represent text as a list of typed content parts.
    questions = [q if isinstance(q, str) else "".join(p["text"] for p in q if p["type"] == "text")
                 for q in questions]
    questions = [q for q in questions if not q.startswith("<system-reminder>")]
    question = questions[-1]

    async def chunks():
        if question == "LOOKUP_PAIR" and any(m["role"] == "tool" for m in messages):
            answer = "tools finished"
        elif question == "LOOKUP_PAIR":
            release.clear()
            calls = [{"index": i, "id": key, "type": "function",
                      "function": {"name": "lookup", "arguments": json.dumps({"key": key})}}
                     for i, key in enumerate(("amber", "jade"))]
            yield frame({"role": "assistant", "tool_calls": calls}, "tool_calls")
            yield "data: [DONE]\n\n"
            return
        elif question == "TRUNCATE_STREAM":
            yield frame({"content": "partial"})
            return
        elif question == "LONG_ANSWER":
            answer = "x" * 16001
        elif question == "continue":
            answer = "continued" if "x" * 16001 in json.dumps(messages) else "missing"
        elif question == "HOLD_STREAM":
            release.clear()
            yield frame({"content": "first"})
            await asyncio.wait_for(release.wait(), timeout=45)
            answer = " second"
        elif question == "recall":
            answer = " / ".join(questions[:-1]) or "fresh"
        else:
            answer = "received " + question
        yield frame({"content": answer}, "stop")
        yield "data: [DONE]\n\n"
    return StreamingResponse(chunks(), media_type="text/event-stream")


dist = Path(__file__).resolve().parents[2] / "frontend" / "dist"
app.mount("/", AgentSite(directory=dist, html=True))
