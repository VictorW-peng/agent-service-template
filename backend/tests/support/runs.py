import asyncio
import json
import os
import tempfile
import time
from contextlib import contextmanager, nullcontext
from functools import wraps
from inspect import isawaitable
from pathlib import Path
from unittest.mock import patch

import httpx2 as httpx
from fastapi.testclient import TestClient
from openai import DefaultAsyncHttpxClient

from app.extensions import ReadOnly, tool_policy
from app.main import create_app
from .http_fixture import sqlite_database
from .run_tasks import active_task

DEFAULT_WAIT_SECONDS = 15


def model_stream(delta, finish, *, usage=None):
    choice = {"index": 0, "delta": delta, "finish_reason": finish}
    chunk = {"id": "c", "object": "chat.completion.chunk", "created": 1,
             "model": "test-model", "choices": [choice]}
    if usage is not None:
        chunk["usage"] = usage
    terminal = "data: [DONE]\n\n" if finish else ""
    return httpx.Response(200, headers={"content-type": "text/event-stream"},
                          text=f"data: {json.dumps(chunk)}\n\n{terminal}")


def is_summary(body):
    return any(item["function"]["name"] == "generate_structured_output" for item in body.get("tools", []))


def summary_response(text="只分析 M1，待核温度", *, usage=None):
    value = dict.fromkeys(("task_overview", "current_state", "important_discoveries",
                           "next_steps", "context_to_preserve"), text)
    call = {"index": 0, "id": "same-id", "type": "function",
            "function": {"name": "generate_structured_output", "arguments": json.dumps(value)}}
    return model_stream({"role": "assistant", "tool_calls": [call]}, "tool_calls", usage=usage)


def streamed_reply(*deltas, finish="stop"):
    chunks = [model_stream(delta, None).content for delta in deltas[:-1]]
    chunks.append(model_stream(deltas[-1], finish).content)
    return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=b"".join(chunks))


def run_metrics(client, rid):
    """Read private evidence by public run number, outside the user API."""
    from sqlalchemy import select
    from app.framework.db.schema import observations, runs, steps

    async def read():
        run = select(runs.c.id).where(runs.c.run_no == rid).scalar_subquery()
        async with client.app.state.runs.store.engine.connect() as conn:
            summary = await conn.execute(select(observations).where(observations.c.run_id == run))
            details = await conn.execute(select(steps).where(steps.c.run_id == run).order_by(steps.c.seq))
            return summary.one(), details.all()

    return client.portal.call(read)


def find_response(*tools, skills=()):
    """One explicit model step requesting the named candidates from the service."""
    queries = [("tool", name) for name in tools] + [("skill", name) for name in skills]
    assert 1 <= len(queries) <= 3
    calls = [
        dict(index=i, id=f"find-{i}", type="function", function=dict(
            name="discover_capabilities", arguments=json.dumps(dict(mode="find", kind=kind, query=name))))
        for i, (kind, name) in enumerate(queries)
    ]
    return model_stream({"role": "assistant", "tool_calls": calls}, "tool_calls")


def find_first(*tools, skills=(), before=(1,)):
    """Insert real discovery before selected 1-based steps of a scripted model."""
    def decorate(respond):
        pending = set(before)
        step = 1

        @wraps(respond)
        def model(request):
            nonlocal step
            if step in pending:
                body = json.loads(request.content)
                names = {tool["function"]["name"] for tool in body.get("tools", ())}
                assert "discover_capabilities" in names
                pending.remove(step)
                return find_response(*tools, skills=skills)
            step += 1
            return respond(request)

        return model
    return decorate


def model_client(respond, *, connect=None, **kwargs):
    async def send(request):
        if connect is not None:
            await connect(request)
        await request.extensions["trace"]("http11.send_request_headers.started", {"request": request})
        response = respond(request)
        return await response if isawaitable(response) else response

    return DefaultAsyncHttpxClient(**kwargs, transport=httpx.MockTransport(send))


@contextmanager
def model_environment(respond, *, connect=None, loopback=False, data_id="", default_storage=False,
                      single_connection=False, **environment):
    def test_client(**kwargs):
        return model_client(respond, connect=connect, **kwargs)

    with tempfile.TemporaryDirectory() as directory:
        env = {"AGENT_AUTH_MODE": "development", "MODEL_GENERATION_PARAMS": "", "MODEL_MAX_TOKENS_FIELD": "",
               "OPENAI_MODEL": "test-model", "OPENAI_API_KEY": "test-only",
               "OPENAI_BASE_URL": "http://test.invalid/v1", "AGENT_WORKSPACE_DIR": directory,
               "AGENT_STATIC_MCP_FILE": "", "NACOS_MCP_POLICY_DATA_ID": data_id, **environment}
        transport = nullcontext() if loopback else patch(
            "app.framework.agentscope.model.DefaultAsyncHttpxClient", test_client)
        selected = patch("app.framework.config.settings.APP_ENV", env["APP_ENV"]) if "APP_ENV" in env else nullcontext()
        with patch.dict(os.environ, env), transport, selected:
            if default_storage:
                os.environ.pop("POSTGRESQL_DATABASE_URL", None)
                yield None
            else:
                yield sqlite_database(Path(directory) / "test.db", single_connection=single_connection)


@contextmanager
def with_model(respond, *, connect=None, loopback=False, data_id="", catalog_factory=None, business=None,
               default_storage=False, debug_model_requests=False, **environment):
    options = {"catalog_factory": catalog_factory} if catalog_factory else {}
    if business is not None:
        options["business"] = business
    with model_environment(respond, connect=connect, loopback=loopback, data_id=data_id,
                           default_storage=default_storage, **environment) as database:
        if database is not None:
            options["database"] = database
        app = create_app(debug_model_requests=debug_model_requests, **options)
        with TestClient(app) as client:
            yield client


def wait_run(client, rid, *, timeout=DEFAULT_WAIT_SECONDS, prefix="/api"):
    deadline = time.monotonic() + timeout

    async def wait_active():
        task = active_task(client.app.state.runs, rid, required=False)
        if task is not None:
            # A waiter timing out must not cancel the run or consume its outcome.
            await asyncio.wait({task}, timeout=deadline - time.monotonic())

    client.portal.call(wait_active)
    # A lost admission acknowledgement can leave reconciliation running without a task in active.
    return poll_run(client, rid, deadline=deadline, prefix=prefix)


def poll_run(client, rid, *, deadline=None, prefix="/api"):
    """Observe the public terminal state even if the run task is still active."""
    if deadline is None:
        deadline = time.monotonic() + DEFAULT_WAIT_SECONDS
    while time.monotonic() < deadline:
        response = client.get(f"{prefix}/runs/{rid}")
        response.raise_for_status()
        run = response.json()
        if run["status"] not in ("accepted", "running", "stopping"):
            return run
        time.sleep(min(0.02, max(0, deadline - time.monotonic())))
    raise AssertionError(f"Run {rid} did not terminate")


def replay(client, sid, *, after=None, last_id=None, opened=None, cursors=None, live=False, headers=None,
           prefix="/api", peer="testclient", on_frame=None):
    """Run a streaming HTTP request until a terminal or reset frame, then disconnect."""
    async def consume():
        path = f"{prefix}/sessions/{sid}/events"
        query = ("live=1&" if live else "") + "after=" + (after or f"{sid}:0")
        scope = {"type": "http", "asgi": {"version": "3.0", "spec_version": "2.3"},
                 "http_version": "1.1", "scheme": "http", "method": "GET", "path": path,
                 "raw_path": path.encode(), "query_string": query.encode(),
                 "headers": [(b"last-event-id", last_id.encode())] if last_id else [],
                 "client": (peer, 1), "server": ("testserver", 80)}
        scope["headers"].extend((key.lower().encode(), value.encode()) for key, value in (headers or {}).items())
        done = asyncio.Event()
        events = []

        async def send(message):
            if message["type"] == "http.response.start":
                assert message["status"] == 200
                if opened and not live:
                    opened.set()
                return
            lines = message.get("body", b"").decode().splitlines()
            if not lines or lines[0].startswith(":"):
                return
            name, data = lines[-3:-1]
            item = json.loads(data.removeprefix("data: "))
            assert name == "event: " + item["type"]
            if live and item["type"] in {"stream.ready", "answer.preview", "thinking.preview"}:
                assert lines[0] == name
                if opened and item["type"] == "stream.ready":
                    opened.set()
            else:
                assert lines[0].startswith(f"id: {sid}:")
                if cursors is not None:
                    cursors.append(lines[0].removeprefix("id: "))
            events.append(item)
            if on_frame:
                on_frame(item)
            if item["type"] in ("run.ended", "reset", "session.deleted"):
                done.set()

        async def receive():
            await done.wait()
            return {"type": "http.disconnect"}

        # On a remote test database the SSE catch-up can span multiple round trips.
        async with asyncio.timeout(45 if os.getenv("POSTGRESQL_DATABASE_URL") else 5):
            await client.app(scope, receive, send)
        return events
    return client.portal.call(consume)


@tool_policy(ReadOnly())
def read_marker() -> str:
    """Return a fixed marker for local tool calls."""
    return "sample-marker"


def structured_call(arguments, call_id="structured-1"):
    return {"index": 0, "id": call_id, "type": "function",
            "function": {"name": "GenerateStructuredOutput", "arguments": json.dumps(arguments)}}


def wait_confirmation(client, rid, *, previous=None, timeout=10):
    """Follow the public snapshot, even when no SSE subscriber is online."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        response = client.get(f"/api/runs/{rid}")
        response.raise_for_status()
        view = response.json()
        if pending := view["pending_confirmation"]:
            if pending["confirmation_id"] != previous:
                assert view["status"] == "running"
                return pending
        if view["status"] not in ("accepted", "running"):
            raise AssertionError(f"Run ended before requesting confirmation: {view['status']}")
        time.sleep(0.02)
    raise AssertionError("No new confirmation")
