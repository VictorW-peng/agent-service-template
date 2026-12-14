import asyncio
import json
import os
import tempfile
import time
import unittest
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from unittest.mock import AsyncMock, patch

import httpx
from fastapi.testclient import TestClient
from openai import AsyncOpenAI

from app.bootstrap import application
from app.extensions import RunHooks
from app.main import create_app
from http_fixture import sqlite_database


def model_stream(delta, finish):
    choice = {"index": 0, "delta": delta, "finish_reason": finish}
    chunk = {"id": "c", "object": "chat.completion.chunk", "created": 1,
             "model": "test-model", "choices": [choice]}
    terminal = "data: [DONE]\n\n" if finish else ""
    return httpx.Response(200, headers={"content-type": "text/event-stream"},
                          text=f"data: {json.dumps(chunk)}\n\n{terminal}")


@contextmanager
def with_model(respond, *, data_id="", catalog_factory=None, business=None, **environment):
    def test_client(**kwargs):
        return AsyncOpenAI(**kwargs, http_client=httpx.AsyncClient(transport=httpx.MockTransport(respond)))

    with tempfile.TemporaryDirectory() as directory:
        env = {"OPENAI_MODEL": "test-model", "OPENAI_API_KEY": "test-only",
               "OPENAI_BASE_URL": "http://test.invalid/v1", "AGENT_WORKSPACE_DIR": directory,
               "NACOS_MCP_POLICY_DATA_ID": data_id, **environment}
        options = {"catalog_factory": catalog_factory} if catalog_factory else {}
        if business is not None:
            options["business"] = business
        with patch.dict(os.environ, env), patch("openai.AsyncClient", test_client):
            app = create_app(database=sqlite_database(Path(directory) / "test.db"), **options)
            with TestClient(app) as client:
                yield client


def wait_run(client, rid):
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        response = client.get(f"/api/runs/{rid}")
        response.raise_for_status()
        run = response.json()
        if run["status"] not in ("accepted", "running", "stopping"):
            return run
        time.sleep(0.02)
    raise AssertionError(f"Run {rid} did not terminate")


def replay(client, sid, *, after=None, last_id=None, opened=None):
    """Run a streaming HTTP request until a terminal or reset frame, then disconnect."""
    async def consume():
        path = f"/api/sessions/{sid}/events"
        scope = {"type": "http", "asgi": {"version": "3.0", "spec_version": "2.3"},
                 "http_version": "1.1", "scheme": "http", "method": "GET", "path": path,
                 "raw_path": path.encode(), "query_string": ("after=" + (after or f"{sid}:0")).encode(),
                 "headers": [(b"last-event-id", last_id.encode())] if last_id else [],
                 "client": ("testclient", 1), "server": ("testserver", 80)}
        done = asyncio.Event()
        events = []

        async def send(message):
            if message["type"] == "http.response.start":
                assert message["status"] == 200
                if opened:
                    opened.set()
                return
            lines = message.get("body", b"").decode().splitlines()
            if not lines or lines[0].startswith(":"):
                return
            key, name, data = lines[:3]
            item = json.loads(data.removeprefix("data: "))
            assert name == "event: " + item["type"]
            assert key.startswith(f"id: {sid}:")
            events.append(item)
            if item["type"] in ("run.ended", "reset", "session.deleted"):
                done.set()

        async def receive():
            await done.wait()
            return {"type": "http.disconnect"}

        async with asyncio.timeout(5):
            await client.app(scope, receive, send)
        return events
    return client.portal.call(consume)


class RunTests(unittest.TestCase):
    def test_invalid_business_definition_identifies_the_entry_and_field(self):
        from agentscope.app.storage import AgentData
        from app.extensions import Branding, BusinessApp
        from examples.clock import get_current_time

        for field, business in (
            ("agent", BusinessApp(None, branding=Branding())),
            ("branding", BusinessApp(AgentData(name="helper"), branding=Branding(suggestions="bad"))),
            ("local_tools", BusinessApp(AgentData(name="helper"), branding=Branding(),
                                        local_tools=(get_current_time, get_current_time))),
        ):
            with self.subTest(field=field), self.assertRaisesRegex(ValueError, "app.business.application." + field):
                create_app(business=business)

    def test_business_prompt_and_explicit_example_tool(self):
        from agentscope.app.storage import AgentData
        from app.extensions import Branding, BusinessApp
        from examples.clock import get_current_time

        requests = []

        def respond(request):
            requests.append(json.loads(request.content))
            if len(requests) == 1:
                call = {"index": 0, "id": "time", "type": "function",
                        "function": {"name": "get_current_time", "arguments": "{}"}}
                return model_stream({"role": "assistant", "tool_calls": [call]}, "tool_calls")
            return model_stream({"content": "ok"}, "stop")

        agent = AgentData(name="clock", system_prompt="Check UTC before responding.")
        original = agent.model_dump()
        business = BusinessApp(agent, branding=Branding(), local_tools=(get_current_time,))
        with with_model(respond, business=business) as client:
            rid = client.post("/api/runs", json={"input": "time?"}).json()["run_id"]
            run = wait_run(client, rid)
            self.assertEqual(run["status"], "completed")
            self.assertIn("Check UTC before responding.", str(requests[0]["messages"]))
            self.assertEqual([t["function"]["name"] for t in requests[0]["tools"]], ["get_current_time"])
            self.assertEqual(run["tools"][0]["source"], "local")
            self.assertIn("+00:00", str(run["tools"][0]["output"]))
            self.assertEqual(agent.model_dump(), original)

    def test_reused_sdk_call_id_in_one_reply_keeps_each_result_and_audit(self):
        executed, requests = [], []

        def lookup(key: str) -> str:
            """Return the supplied key."""
            executed.append(key)
            return key.upper()

        keys = iter(("one", "two", None))

        def respond(request):
            requests.append(json.loads(request.content)["messages"])
            key = next(keys)
            if key is None:
                return model_stream({"content": "ok"}, "stop")
            call = {"index": 0, "id": "same", "type": "function",
                    "function": {"name": "lookup", "arguments": '{"key":'}}
            first = model_stream({"role": "assistant", "tool_calls": [call]}, None)
            call["function"] = {"arguments": json.dumps(key) + "}"}
            last = model_stream({"tool_calls": [call]}, "tool_calls")
            return httpx.Response(200, headers={"content-type": "text/event-stream"}, text=first.text + last.text)

        business = replace(application, local_tools=(lookup,))
        with with_model(respond, business=business) as client, self.assertLogs("uvicorn.error.mcp_audit") as audit:
            ids = client.post("/api/runs", json={"input": "test"}).json()
            run = wait_run(client, ids["run_id"])
            self.assertEqual(run["status"], "completed")
            tools = run["tools"]
            self.assertEqual(executed, ["one", "two"])
            self.assertEqual([tool["output"] for tool in tools], ["ONE", "TWO"])
            self.assertEqual(tools[0]["tool_call_id"], "same")
            history = [m for m in requests[-1] if m["role"] == "tool"]
            self.assertEqual([m["tool_call_id"] for m in history], [t["tool_call_id"] for t in tools])
            finishes = [e for e in replay(client, ids["session_id"]) if e["type"] == "tool.finished"]
            self.assertEqual([e["invocation_id"] for e in finishes], [t["invocation_id"] for t in tools])
            self.assertEqual(len({tool["reply_id"] for tool in tools}), 1)
            self.assertEqual(len({tool["invocation_id"] for tool in tools}), 2)
            for tool in tools:
                records = [line for line in audit.output if tool["invocation_id"] in line]
                self.assertEqual(len(records), 2)
                self.assertIn("status=success", records[-1])

    def test_business_branding_and_environment_overrides(self):
        from agentscope.app.storage import AgentData
        from app.extensions import Branding, BusinessApp

        business = BusinessApp(AgentData(name="helper"), branding=Branding(
            name="研发", welcome="欢迎", suggestions=("查询",)))
        with patch.dict(os.environ):
            for key in ("AGENT_DISPLAY_NAME", "AGENT_WELCOME", "AGENT_SUGGESTIONS"):
                os.environ.pop(key, None)
            with with_model(None, business=business) as client:
                self.assertEqual(client.get("/api/app").json(), {
                    "name": "研发", "welcome": "欢迎", "suggestions": ["查询"], "tools": [],
                })
                health = client.get("/api/health").json()
            with with_model(None, business=business, AGENT_DISPLAY_NAME="新名称",
                            AGENT_WELCOME="新欢迎", AGENT_SUGGESTIONS="[]") as client:
                self.assertEqual(client.get("/api/app").json(), {
                    "name": "新名称", "welcome": "新欢迎", "suggestions": [], "tools": [],
                })
                self.assertEqual(client.get("/api/health").json(), health)

    def test_lost_admission_commit_ack_releases_session_without_replaying_input(self):
        from unittest.mock import Mock
        from sqlalchemy.ext.asyncio import AsyncTransaction
        model = Mock(side_effect=lambda req: model_stream({"content": "ok"}, "stop"))
        with with_model(model) as client:
            original = AsyncTransaction.__aexit__
            path = "/api/runs"
            for attempt in range(2):
                lost = False

                async def drop_ack(tx, *args):
                    nonlocal lost
                    result = await original(tx, *args)
                    if not lost and args[0] is None:
                        lost = True
                        raise ConnectionResetError()
                    return result

                before = model.call_count
                store = client.app.state.runs.store
                finish = store.finish
                failures = 4 if attempt else 0

                async def reconnect(*args, **kwargs):
                    nonlocal failures
                    if failures:
                        failures -= 1
                        raise ConnectionRefusedError()
                    return await finish(*args, **kwargs)

                with patch.object(AsyncTransaction, "__aexit__", drop_ack), patch.object(store, "finish", reconnect):
                    response = client.post(path) if attempt else client.post(path, json={"input": "uncertain"})
                    self.assertEqual(response.status_code, 503)
                    self.assertEqual(failures, 0)
                sid = client.get("/api/sessions").json()[0]["session_id"]
                history = client.get("/api/sessions/" + sid).json()
                rid = history["runs"][-1]["run_id"]
                self.assertEqual(wait_run(client, rid)["status"], "interrupted")
                self.assertEqual(model.call_count, before)
                response = client.post("/api/runs", json={"session_id": sid, "input": "next"})
                self.assertEqual(response.status_code, 202)
                completed = wait_run(client, response.json()["run_id"])
                self.assertEqual(completed["status"], "completed")
                path = f"/api/runs/{completed['run_id']}/retry"

    def test_reused_call_id_is_scoped_to_each_reply_in_snapshots_and_replay(self):
        from agentscope.message import AssistantMsg, ToolResultBlock

        with with_model(lambda _: self.fail("Reading history called the model")) as client:
            runs = client.app.state.runs
            store, service = runs.store, runs.service
            ids = client.portal.call(store.accept, "inspect")
            sid, rid = ids["session_id"], ids["run_id"]

            async def record_tools():
                for reply, name, source in (("A", "lookup", "local"), ("B", "search", "mcp")):
                    await store.bind(rid, reply_id=reply)
                    await store.append(rid, "tool.started", dict(reply_id=reply, tool_call_id="call_1",
                                                                  name=name, source=source))
                for reply, output in (("B", "second"), ("A", "first")):
                    # The previous SDK adapter stamped B's metadata onto A's later events.
                    await store.append(rid, "tool.output", dict(reply_id=reply, tool_call_id="call_1", output=output,
                                                               name="search", source="mcp"))
                await store.append(rid, "tool.finished", dict(reply_id="A", tool_call_id="call_1", status="success",
                                                             name="search", source="mcp"))
                await store.append(rid, "tool.finished", dict(reply_id="B", tool_call_id="call_1", status="error"))

            client.portal.call(record_tools)
            first = dict(reply_id="A", tool_call_id="call_1", name="lookup", source="local",
                         output="first", status="success")
            second = dict(reply_id="B", tool_call_id="call_1", name="search", source="mcp",
                          output="second", status="error")
            self.assertEqual(client.get(f"/api/runs/{rid}").json()["tools"], [first, second])

            async def finish():
                result = ToolResultBlock(id="call_1", name="sdk-label", output="final", state="success")
                await service.storage.upsert_message(service.user, sid, AssistantMsg("assistant", [result], id="A"))
                await store.finish(rid, "completed", state={})

            client.portal.call(finish)
            first.update(output="final", status="success")
            self.assertEqual(client.get(f"/api/runs/{rid}").json()["tools"], [first, second])
            self.assertEqual(client.get(f"/api/sessions/{sid}").json()["runs"][0]["tools"], [first, second])
            events = [e for e in replay(client, sid) if e["type"].startswith("tool.")]
            self.assertEqual([(e["type"], e["run_id"], e["reply_id"], e["tool_call_id"]) for e in events],
                             [(kind, rid, reply, "call_1") for kind, reply in [
                                 ("tool.started", "A"), ("tool.started", "B"), ("tool.output", "B"),
                                 ("tool.output", "A"), ("tool.finished", "A"), ("tool.finished", "B")]])
            # Cursor 3 is immediately after the two starts.
            for cursor in (0, 3):
                a = [e for e in replay(client, sid, after=f"{sid}:{cursor}")
                     if e["type"] in ("tool.output", "tool.finished") and e["reply_id"] == "A"]
                self.assertEqual([(e["name"], e["source"]) for e in a], [("lookup", "local")] * 2)

    def test_create_and_read(self):
        with with_model(lambda req: model_stream({"content": "hello"}, "stop")) as client:
            response = client.post("/api/runs", json={"input": " hi "})
            self.assertEqual(response.status_code, 202)
            ids = response.json()
            result = wait_run(client, ids["run_id"])
            self.assertEqual((result["input"], result["answer"], result["status"]), ("hi", "hello", "completed"))
            session = client.get("/api/sessions/" + ids["session_id"]).json()
            self.assertEqual(session["runs"], [result])
            self.assertTrue(session["cursor"].startswith(ids["session_id"] + ":"))

    def test_terminal_connection_loss_retries_commit_without_replaying_model(self):
        from unittest.mock import Mock
        from asyncpg.exceptions import CannotConnectNowError, TooManyConnectionsError
        from sqlalchemy.exc import OperationalError
        model = Mock(side_effect=lambda req: model_stream({"content": "once"}, "stop"))
        archive = AsyncMock()
        app = replace(application, bind=lambda run: RunHooks(after_saved=archive))
        with with_model(model, business=app) as client:
            store = client.app.state.runs.store
            finish = store.finish
            attempts = []

            async def disconnect(*args, **kwargs):
                attempts.append(args)
                if len(attempts) == 1:
                    raise ConnectionRefusedError()
                if len(attempts) == 2:
                    raise CannotConnectNowError("database is starting")
                if len(attempts) == 3:
                    raise OSError("Multiple exceptions: connect failed on IPv4 and IPv6")
                if len(attempts) == 4:
                    raise TooManyConnectionsError()
                result = await finish(*args, **kwargs)
                if len(attempts) == 5:
                    raise OperationalError(None, None, ConnectionResetError(), connection_invalidated=True)
                return result

            with patch.object(store, "finish", disconnect):
                ids = client.post("/api/runs", json={"input": "first"}).json()
                self.assertEqual(wait_run(client, ids["run_id"])["status"], "completed")
                deadline = time.monotonic() + 4
                while len(attempts) < 6 and time.monotonic() < deadline:
                    time.sleep(.02)
                self.assertEqual(len(attempts), 6)
                archive.assert_awaited_once_with("once")
                self.assertEqual(model.call_count, 1)
                events = replay(client, ids["session_id"])
                self.assertEqual(sum(e["type"] == "run.ended" for e in events), 1)

    def test_shutdown_cancels_finalization_during_database_outage(self):
        from threading import Event
        reached = Event()
        async def offline(*args, **kwargs):
            reached.set()
            raise ConnectionRefusedError()

        archive = AsyncMock()
        app = replace(application, bind=lambda run: RunHooks(after_saved=archive))
        with with_model(lambda req: model_stream({"content": "ok"}, "stop"), business=app) as client:
            runs = client.app.state.runs
            with patch.object(runs.store, "finish", offline):
                ids = client.post("/api/runs", json={"input": "offline"}).json()
                self.assertTrue(reached.wait(3))
                client.portal.call(runs.close)
            self.assertFalse(runs.active)
            client.portal.call(runs.restore)
            recovered = wait_run(client, ids["run_id"])
            self.assertEqual((recovered["status"], recovered["answer"]), ("interrupted", "ok"))
            archive.assert_awaited_once_with("ok")

    def test_contract_and_missing_model(self):
        with with_model(None, OPENAI_API_KEY="", AGENT_DISPLAY_NAME="研发助手", AGENT_SUGGESTIONS="[]") as client:
            self.assertFalse(client.get("/api/health").json()["model_configured"])
            info = client.get("/api/app").json()
            self.assertEqual((info["name"], info["tools"], info["suggestions"]), ("研发助手", [], []))
            for body in ({}, {"input": " "}, {"input": 1}, {"input": "x" * 16001}, {"messages": []},
                         {"input": "x", "messages": []}, {"input": "x", "session_id": ""},
                         {"input": "x", "session_id": None}, {"input": "x", "model": "anything"}):
                with self.subTest(body=str(body)[:80]):
                    self.assertEqual(client.post("/api/runs", json=body).status_code, 422)
            self.assertEqual(client.post("/api/runs", json={"input": "hi"}).status_code, 503)
            self.assertEqual(client.get("/api/sessions").json(), [])

    def test_retry_chain_and_new_identical_question_have_distinct_origins(self):
        with with_model(lambda _: model_stream({"role": "assistant", "content": "ok"}, "stop")) as client:
            def submit(path, **kwargs):
                response = client.post(path, **kwargs)
                self.assertEqual(response.status_code, 202)
                self.assertEqual(set(response.json()), {"run_id", "session_id"})
                run = wait_run(client, response.json()["run_id"])
                self.assertEqual(run["status"], "completed")
                return run

            first = submit("/api/runs", json={"input": "inspect"})
            sid = first["session_id"]
            second = submit(f"/api/runs/{first['run_id']}/retry")
            third = submit(f"/api/runs/{second['run_id']}/retry")
            fresh = submit("/api/runs", json={"input": "inspect", "session_id": sid})
            history = client.get(f"/api/sessions/{sid}").json()["runs"]
            self.assertEqual(history, [first, second, third, fresh])
            a, b, c, d = [run["run_id"] for run in history]
            self.assertEqual(len({a, b, c, d}), 4)
            self.assertEqual([run["retry_of_run_id"] for run in history], [None, a, b, None])
            self.assertEqual([run["original_run_id"] for run in history], [a, a, a, d])
            self.assertEqual([run["base_run_id"] for run in history], [None, None, None, c])

    def test_old_retry_restores_original_context_and_sets_new_head(self):
        requests = []

        def respond(request):
            requests.append(json.loads(request.content)["messages"])
            return model_stream({"role": "assistant", "content": f"reply-{len(requests)}"}, "stop")

        with with_model(respond) as client:
            def submit(question, sid=None):
                body = {"input": question}
                if sid:
                    body["session_id"] = sid
                response = client.post("/api/runs", json=body)
                self.assertEqual(response.status_code, 202)
                return wait_run(client, response.json()["run_id"])
            a = submit("question-A")
            sid = a["session_id"]
            b, c = submit("question-B", sid), submit("question-C", sid)
            retry = client.post(f"/api/runs/{b['run_id']}/retry")
            self.assertEqual(retry.status_code, 202)
            again = wait_run(client, retry.json()["run_id"])
            self.assertEqual((again["base_run_id"], again["retry_of_run_id"]), (a["run_id"], b["run_id"]))
            self.assertIn("reply-1", str(requests[3]))
            self.assertNotIn("reply-2", str(requests[3]))
            self.assertNotIn("question-C", str(requests[3]))
            next_run = submit("continue", sid)
            self.assertEqual(next_run["base_run_id"], again["run_id"])
            self.assertNotIn("question-C", str(requests[-1]))
            view = client.get(f"/api/sessions/{sid}").json()
            self.assertEqual(view["runs"], [a, b, c, again, next_run])
            self.assertEqual(view["context_head_run_id"], next_run["run_id"])
            self.assertEqual(client.delete(f"/api/sessions/{sid}").status_code, 204)
            for method, path in ((client.get, f"/api/sessions/{sid}"), (client.get, f"/api/sessions/{sid}/events"),
                                 (client.get, f"/api/runs/{b['run_id']}"), (client.post, f"/api/runs/{b['run_id']}/retry"),
                                 (client.post, f"/api/runs/{b['run_id']}/stop")):
                self.assertEqual(method(path).status_code, 404)
            self.assertEqual(client.post("/api/runs", json={"input": "x", "session_id": sid}).status_code, 404)
            self.assertEqual(client.get("/api/sessions").json(), [])
            self.assertEqual(len(requests), 5)

    def test_failed_and_stopped_old_retries_preserve_original_context(self):
        from threading import Event

        for outcome in ("failed", "stopped"):
            with self.subTest(outcome=outcome):
                received = []
                waiting = Event()

                async def model(request):
                    received.append(json.loads(request.content)["messages"])
                    if len(received) == 4:
                        if outcome == "failed":
                            return model_stream({"content": "unfinished"}, "length")
                        waiting.set()
                        await asyncio.Event().wait()
                    return model_stream({"content": f"reply-{len(received)}"}, "stop")

                with with_model(model) as client:
                    sid = None
                    history = []
                    for question in ("marker-A", "marker-B", "marker-C"):
                        body = {"input": question}
                        if sid:
                            body["session_id"] = sid
                        ids = client.post("/api/runs", json=body).json()
                        sid = ids["session_id"]
                        history.append(wait_run(client, ids["run_id"]))
                    retry = client.post("/api/runs/" + history[1]["run_id"] + "/retry").json()["run_id"]
                    if outcome == "stopped":
                        self.assertTrue(waiting.wait(10))
                        self.assertEqual(client.post("/api/runs/" + retry + "/stop").status_code, 202)
                    self.assertEqual(wait_run(client, retry)["status"], outcome)
                    self.assertNotIn("marker-C", str(received[3]))
                    ids = client.post("/api/runs", json={"session_id": sid, "input": "continue"}).json()
                    self.assertEqual(wait_run(client, ids["run_id"])["base_run_id"], history[2]["run_id"])
                    self.assertIn("marker-C", str(received[-1]))
                    first = client.post("/api/runs/" + history[0]["run_id"] + "/retry").json()
                    self.assertIsNone(wait_run(client, first["run_id"])["base_run_id"])
                    self.assertNotIn("marker-B", str(received[-1]))
                    self.assertNotIn("reply-1", str(received[-1]))

    def test_conflict_stop_and_late_stop_are_scoped_to_run(self):
        from threading import Event
        reached = Event()

        async def respond(request):
            if not reached.is_set():
                reached.set()
                await asyncio.Event().wait()
            return model_stream({"content": "ok"}, "stop")

        with with_model(respond) as client:
            result = client.post("/api/runs", json={"input": "block"}).json()
            rid, sid = result["run_id"], result["session_id"]
            self.assertTrue(reached.wait(5))
            busy = client.post("/api/runs", json={"input": "next", "session_id": sid})
            self.assertEqual((busy.status_code, busy.json()["active_run_id"]), (409, rid))
            self.assertEqual(client.delete(f"/api/sessions/{sid}").status_code, 409)
            self.assertEqual(client.post(f"/api/runs/{rid}/retry").status_code, 409)
            other = client.post("/api/runs", json={"input": "other"}).json()
            self.assertEqual(wait_run(client, other["run_id"])["answer"], "ok")
            self.assertEqual(client.post(f"/api/runs/{rid}/stop").status_code, 202)
            self.assertEqual(wait_run(client, rid)["status"], "stopped")
            retried = client.post(f"/api/runs/{rid}/retry").json()
            late = client.post(f"/api/runs/{rid}/stop")
            self.assertEqual((late.status_code, late.json()["status"]), (200, "stopped"))
            self.assertEqual(wait_run(client, retried["run_id"])["answer"], "ok")

    def test_stream_replay_reset_and_last_event_id(self):
        requests = []
        def respond(request):
            requests.append(request)
            return model_stream({"content": "hello"}, "stop")
        with with_model(respond) as client:
            ids = client.post("/api/runs", json={"input": "hi"}).json()
            sid = ids["session_id"]
            wait_run(client, ids["run_id"])
            events = replay(client, sid)
            self.assertEqual([e["type"] for e in events], ["run.accepted", "run.started", "answer.delta", "run.ended"])
            self.assertEqual(events[2]["text"], "hello")
            self.assertEqual(replay(client, sid, after="other:0", last_id=f"{sid}:2"), events[2:])
            for cursor in ("other:0", f"{sid}:x", f"{sid}:99999"):
                self.assertEqual(replay(client, sid, after=cursor)[0]["type"], "reset")
            self.assertEqual(len(requests), 1)

    def test_model_failure_persisted_without_upstream_secrets(self):
        for responder, expected in (
            (lambda _: httpx.Response(403, json={"error": {"message": "private upstream detail"}}), "API Key"),
            (lambda _: model_stream({"content": "partial"}, "length"), "未完整"),
            (lambda _: model_stream({"content": "partial"}, None), "未完整"),
            (lambda _: model_stream({"content": "partial"}, "content_filter"), "未完整"),
        ):
            with self.subTest(expected=expected), with_model(responder) as client:
                ids = client.post("/api/runs", json={"input": "test"}).json()
                run = wait_run(client, ids["run_id"])
                self.assertEqual(run["status"], "failed")
                self.assertIn(expected, run["error"])
                self.assertNotIn("private upstream detail", run["error"])

    def test_deletion_notifies_existing_idle_event_stream(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Event
        with with_model(lambda _: model_stream({"content": "answer"}, "stop")) as client:
            ids = client.post("/api/runs", json={"input": "x"}).json()
            wait_run(client, ids["run_id"])
            sid = ids["session_id"]
            cursor = client.get(f"/api/sessions/{sid}").json()["cursor"]
            opened = Event()
            with ThreadPoolExecutor(max_workers=1) as pool:
                reading = pool.submit(replay, client, sid, after=cursor, opened=opened)
                self.assertTrue(opened.wait(3))
                self.assertEqual(client.delete(f"/api/sessions/{sid}").status_code, 204)
                self.assertEqual(reading.result(timeout=3), [{"session_id": sid, "type": "session.deleted"}])
            self.assertEqual(client.get(f"/api/sessions/{sid}/events").status_code, 404)

    def test_unwritable_database_rejects_acceptance_atomically(self):
        from sqlalchemy import event
        from sqlalchemy.exc import OperationalError
        with with_model(lambda _: self.fail("model reached")) as client:
            engine = client.app.state.runs.store.engine.sync_engine
            def reject_insert(conn, cursor, statement, parameters, context, executemany):
                if statement.startswith("INSERT INTO main.t_run "):
                    raise OperationalError(statement, parameters, Exception("fixture"))
            event.listen(engine, "before_cursor_execute", reject_insert)
            try:
                response = client.post("/api/runs", json={"input": "no writes"})
                self.assertEqual(response.status_code, 503)
                self.assertEqual(client.get("/api/sessions").json(), [])
            finally:
                event.remove(engine, "before_cursor_execute", reject_insert)

    def test_database_connection_failure_rejects_input_without_dispatch_or_records(self):
        from asyncpg.exceptions import CannotConnectNowError
        from sqlalchemy import event, func, select
        from app.db.schema import events, runs, sessions

        with with_model(lambda _: self.fail("model reached")) as client:
            coordinator = client.app.state.runs
            engine = coordinator.store.engine
            client.portal.call(engine.dispose)

            async def record_counts():
                async with engine.connect() as conn:
                    return [await conn.scalar(select(func.count()).select_from(table))
                            for table in (sessions, runs, events)]

            for error in (ConnectionRefusedError(), TimeoutError(), CannotConnectNowError("starting"),
                          OSError("Multiple exceptions: connection refused on both addresses")):
                with self.subTest(error=type(error).__name__):
                    def reject_connection(*args):
                        raise error

                    event.listen(engine.sync_engine, "do_connect", reject_connection)
                    try:
                        with patch.object(coordinator, "dispatch", wraps=coordinator.dispatch) as dispatch:
                            response = client.post("/api/runs", json={"input": "offline"})
                            self.assertEqual(response.status_code, 503)
                            self.assertEqual(response.json(), {"detail": "数据库暂时不可用。"})
                            dispatch.assert_not_called()
                    finally:
                        event.remove(engine.sync_engine, "do_connect", reject_connection)
                    self.assertEqual(client.portal.call(record_counts), [0, 0, 0])
                    client.portal.call(engine.dispose)

    def test_run_deadline_includes_tool_discovery(self):
        from contextlib import asynccontextmanager
        from types import SimpleNamespace
        async def stalled(run_id):
            await asyncio.Event().wait()

        @asynccontextmanager
        async def catalog():
            yield SimpleNamespace(for_run=stalled)

        with patch("app.runs.RUN_TIMEOUT_SECONDS", 0.15):
            with with_model(lambda _: self.fail("model reached"), catalog_factory=catalog) as client:
                ids = client.post("/api/runs", json={"input": "hi"}).json()
                run = wait_run(client, ids["run_id"])
                self.assertEqual(run["status"], "failed")
                self.assertIn("超时", run["error"])

    def test_direct_page_read_and_unknown_api_do_not_dispatch(self):
        requests = []
        def respond(request):
            requests.append(request)
            return model_stream({"content": "ok"}, "stop")
        with tempfile.TemporaryDirectory() as site:
            Path(site, "index.html").write_text("<html>site</html>", encoding="utf-8")
            with with_model(respond, AGENT_SITE=site) as client:
                ids = client.post("/api/runs", json={"input": "hi"}).json()
                wait_run(client, ids["run_id"])
                self.assertEqual(client.get("/chat/" + ids["session_id"]).text, "<html>site</html>")
                self.assertEqual(client.get("/api/unknown").status_code, 404)
                self.assertEqual(len(client.get("/api/sessions/" + ids["session_id"]).json()["runs"]), 1)
                self.assertEqual(len(requests), 1)
