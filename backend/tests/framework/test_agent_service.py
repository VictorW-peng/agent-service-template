import asyncio
import json
import os
import tempfile
from contextlib import asynccontextmanager, contextmanager, nullcontext
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, patch

import httpx2 as httpx
from openai import APITimeoutError, PermissionDeniedError
from sqlalchemy import event
from sqlalchemy.ext.asyncio import create_async_engine
from agentscope.app.storage import AsyncSQLAlchemyStorage

from app.extensions import ReadOnly, tool_policy
from app.framework.runtime.access import Access
from app.framework.runtime.contracts import AcceptedRun
from app.framework.runtime.errors import AgentStopped, IncompleteModelReply, ModelAccessDenied
from app.framework.runtime.run_access import for_run
from app.framework.agentscope.events import Attempt
from app.framework.agentscope.service import open_agent_service
from app.bootstrap import application
from app.framework.tools.audit import Invocation
from app.framework.tools.runtime import RunTools
from app.framework.tools.catalog import open_catalog
from support.runs import find_first, model_client, model_stream


SID = "a" * 32


@contextmanager
def capture_sql(service):
    statements = []
    engine = service.engine.sync_engine

    @event.listens_for(engine, "before_cursor_execute")
    def capture(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement)

    try:
        yield statements
    finally:
        event.remove(engine, "before_cursor_execute", capture)


class AgentServiceTests(IsolatedAsyncioTestCase):
    @asynccontextmanager
    async def service(self, respond, local_tools=()):
        clients = []

        def client(**kwargs):
            transport = model_client(respond, **kwargs)
            clients.append(transport)
            return transport

        url = "sqlite+aiosqlite://"
        engine = create_async_engine(url)
        self.addAsyncCleanup(engine.dispose)
        async with AsyncSQLAlchemyStorage(url, engine=engine):
            pass
        with tempfile.TemporaryDirectory() as workspace, patch.dict(os.environ, {
            "AGENT_WORKSPACE_DIR": workspace, "OPENAI_MODEL": "test", "OPENAI_API_KEY": "test",
            "OPENAI_BASE_URL": "http://test.invalid/v1",
        }), patch("app.framework.agentscope.model.DefaultAsyncHttpxClient", client):
            async with open_catalog(local_tools=local_tools, registry=nullcontext(SimpleNamespace(configured=False))) as catalog:
                business = replace(application, local_tools=tuple(local_tools))
                async with open_agent_service(engine, url, catalog, business, transaction=engine.begin) as service:
                    yield service
        self.assertTrue(all(client.is_closed for client in clients))

    async def test_queue_persists_stream_and_restorable_state_without_builtin_tools(self):
        requests = []
        def respond(request):
            requests.append(json.loads(request.content))
            chunk = {"id": "c", "object": "chat.completion.chunk", "created": 1, "model": "test",
                     "choices": [{"index": 0, "delta": {"role": "assistant", "content": "ok"}, "finish_reason": "stop"}]}
            return httpx.Response(200, headers={"content-type": "text/event-stream"},
                                  text=f"data: {json.dumps(chunk)}\n\ndata: [DONE]\n\n")

        async with self.service(respond) as service:
            emit = AsyncMock()
            async with asyncio.timeout(12):
                state = await service.execute(SID, "run1", "marker A", "input1", None, emit)
            self.assertTrue(state)
            self.assertFalse(requests[0].get("tools"))
            reply_id = next(c.args[1]["reply_id"] for c in emit.await_args_list if c.args[0] == "reply.bound")
            blocks = await service.read_replies(SID, [reply_id])
            self.assertEqual([b["text"] for b in blocks], ["ok"])
            await service.execute(SID, "run2", "follow up", "input2", state.snapshot, AsyncMock())
            self.assertIn("marker A", str(requests[-1]["messages"]))
            await service.delete_session(SID)
            self.assertIsNone(await service.title(SID))
            self.assertEqual(await service.read_replies(SID, [reply_id]), [])

    async def test_session_list_projects_sdk_titles_in_one_read_without_session_state(self):
        from app.framework.runtime.sessions import Sessions

        async with self.service(lambda _: model_stream({"content": "ok"}, "stop")) as service:
            other, absent = "b" * 32, "c" * 32
            await service.execute(SID, "r", "question", "input", None, AsyncMock())
            record = await service.storage.get_session(service.user, service.agent_id, SID)
            record.config.name = "custom title"
            record.config.workspace_id = "session-" + other
            await service.storage.upsert_session(service.user, service.agent_id, record.config, record.state, other)
            store = AsyncMock()
            store.sessions.return_value = [dict(session_id=sid, title="fallback") for sid in (other, SID, absent)]
            store.visible_sessions.return_value = {other, SID, absent}
            with capture_sql(service) as statements, patch.object(
                service.storage, "get_session", side_effect=AssertionError("full session read")
            ):
                summaries = await Sessions(store, title=service.title).sessions()
            self.assertEqual([row["title"] for row in summaries], ["custom title", "question", "fallback"])
            self.assertEqual(len(statements), 1)

    async def test_reply_batch_preserves_request_order_and_session_binding(self):
        from agentscope.message import AssistantMsg

        async with self.service(None) as service:
            first, second = AssistantMsg("assistant", "one"), AssistantMsg("assistant", "two")
            await service.storage.upsert_message(service.user, SID, first)
            await service.storage.upsert_message(service.user, SID, second)
            other = AssistantMsg("assistant", "private")
            await service.storage.upsert_message(service.user, "other", other)
            with capture_sql(service) as statements:
                blocks = await service.read_replies(SID, [second.id, other.id, first.id, second.id])
            self.assertEqual(len(statements), 1)
            self.assertEqual([block["text"] for block in blocks], ["two", "one", "two"])

    async def test_legacy_output_follows_base_object_but_cannot_grant_other_history(self):
        from agentscope.message import AssistantMsg, UserMsg
        from agentscope.state import AgentState
        from app.framework.runtime.errors import StorageError
        from pydantic import BaseModel

        class Device(BaseModel):
            device: str | int | bool

        requests = []

        def respond(request):
            requests.append(json.loads(request.content)["messages"])
            return model_stream({"content": "ok"}, "stop")

        reply = AssistantMsg("assistant", "legacy-analysis")
        old = AgentState(session_id=SID, context=[UserMsg("user", "ordinary-history"), reply])
        old.reply_id = reply.id
        old.reply_context.structured_output = {"id": "legacy-evidence"}
        base = old.model_dump(mode="json")
        async with self.service(respond) as service:
            for i, device in enumerate((1, True, "1")):
                accepted = AcceptedRun("seed", None, Device(device=device), base_context={"device": True},
                                       base_run_id="seed")
                result = await service.execute(SID, f"r{i}", "follow", f"i{i}", base, AsyncMock(), accepted=accepted)
                base = result.snapshot
                self.assertIn("ordinary-history", str(requests[-1]))
                for marker in ("legacy-evidence", "legacy-analysis"):
                    self.assertEqual(str(requests[-1]).count(marker), int(device is True))
            for bad in ({"version": 2}, {"version": 1}, {"session_id": "foreign"}):
                with self.assertRaises(StorageError):
                    await service.execute(SID, "r", "follow", "i", bad, AsyncMock())
            self.assertEqual(len(requests), 3)

    async def test_message_cleanup_limits_sdk_cascade_and_scopes_duplicate_ids(self):
        from datetime import datetime
        from sqlalchemy import select
        from agentscope.app.storage._sql._tables import MessageRow

        async with self.service(None) as service:
            messages = MessageRow.__table__
            async with service.engine.begin() as conn:
                for start in range(0, 2001, 1000):
                    await conn.execute(messages.insert(), [
                        dict(session_id="target", msg_id=str(i), created_at=datetime.now(), payload={})
                        for i in range(start, min(start + 1000, 2001))
                    ])
                await conn.execute(messages.insert().values(
                    session_id="other", msg_id="999", created_at=datetime.now(), payload={}))
            sizes = []

            @event.listens_for(service.engine.sync_engine, "after_cursor_execute")
            def observe(conn, cursor, statement, parameters, context, many):
                if context.isdelete:
                    sizes.append(cursor.rowcount)

            await service._trim_message_batches("target")
            self.assertEqual(sizes, [1000, 1])
            async with service.engine.connect() as conn:
                remaining = (await conn.scalars(select(messages.c.session_id))).all()
            self.assertEqual(remaining.count("target"), 1000)
            self.assertEqual(remaining.count("other"), 1)

    async def test_queue_item_is_bound_before_claim_and_targeted_by_stop(self):
        bound = asyncio.Event()
        async def emit(kind, data):
            if kind == "queue.bound" and data["queue_item_id"] == "queued":
                bound.set()

        async with self.service(None) as service:
            with patch("app.framework.agentscope.service.enqueue_chat_input", AsyncMock(return_value={"id": "queued"})), \
                 patch("app.framework.agentscope.service.delete_chat_input", new_callable=AsyncMock) as remove:
                run = asyncio.create_task(service.execute(SID, "r", "q", "input", None, emit))
                try:
                    await asyncio.wait_for(bound.wait(), 1)
                    await service.stop("r")
                    with self.assertRaises(AgentStopped):
                        await run
                    self.assertEqual(remove.await_args.args[-1], "queued")
                finally:
                    if not run.done():
                        run.cancel()
                        await asyncio.gather(run, return_exceptions=True)

    async def test_claim_can_precede_enqueue_receipt_and_stop_drains_worker(self):
        from app.framework.agentscope.service import enqueue_chat_input
        claimed, receipt = asyncio.Event(), asyncio.Event()
        bindings = []

        async def delayed_receipt(*args):
            item = await enqueue_chat_input(*args)
            await receipt.wait()
            return item

        async def emit(kind, payload):
            if kind == "queue.bound":
                bindings.append(payload["queue_item_id"])
            if kind == "run.started":
                claimed.set()

        async def held_model(request):
            await asyncio.Event().wait()

        async with self.service(held_model) as service:
            with patch("app.framework.agentscope.service.enqueue_chat_input", delayed_receipt):
                run = asyncio.create_task(service.execute(SID, "r", "q", "input", None, emit))
                try:
                    async with asyncio.timeout(5):
                        await claimed.wait()
                        await service.stop("r")
                        receipt.set()
                        with self.assertRaises(AgentStopped):
                            await run
                finally:
                    receipt.set()
                    if not run.done():
                        run.cancel()
                        await asyncio.gather(run, return_exceptions=True)
                self.assertEqual(len(bindings), 2)
                self.assertEqual(bindings[0], bindings[1])

    async def test_mismatched_sdk_workspace_and_message_binding_never_reused(self):
        from app.framework.runtime.errors import StorageError

        async with self.service(lambda _: model_stream({"content": "ok"}, "stop")) as service:
            emit = AsyncMock()
            state = await service.execute(SID, "r", "q", "input", None, emit)
            reply = next(c.args[1]["reply_id"] for c in emit.await_args_list if c.args[0] == "reply.bound")
            message = await service.storage.get_message(service.user, SID, reply)
            with patch.object(service.storage, "get_message", return_value=message):
                with self.assertRaises(StorageError):
                    await service.read_replies(SID, ["another-reply"])
            record = await service.storage.get_session(service.user, service.agent_id, SID)
            record.config.workspace_id = "session-" + "b" * 32
            await service.storage.upsert_session(service.user, service.agent_id, record.config, record.state, SID)
            with self.assertRaises(StorageError):
                await service.title(SID)
            with self.assertRaises(StorageError):
                await service.execute(SID, "retry", "q", "input2", state.snapshot, AsyncMock())

    async def test_workspace_isolated_by_app_and_session_across_cache_releases(self):
        async with self.service(None) as service:
            manager, user, app = service.workspace, service.user, service.agent_id
            root = Path(os.environ["AGENT_WORKSPACE_DIR"]).resolve()
            ws = await manager.get_workspace(user, app, SID)
            expected = root / "sessions" / app / SID
            self.assertEqual(Path(ws.workdir), expected)
            self.assertEqual(ws.workspace_id, "session-" + SID)
            self.assertIs(await manager.get_workspace(user, app, SID, ws.workspace_id), ws)
            for invalid in ("../s", "", SID.upper()):
                with self.assertRaises(ValueError):
                    await manager.get_workspace(user, app, invalid)
            with self.assertRaises(ValueError):
                await manager.get_workspace(user, app, "b" * 32, ws.workspace_id)
            await manager.close_all()
            other = await manager.get_workspace(user, app, "b" * 32)
            reopened = await manager.get_workspace(user, app, SID)
            self.assertEqual(Path(reopened.workdir), expected)
            self.assertNotEqual(other.workdir, reopened.workdir)
            await service.delete_session(SID)
            self.assertFalse(expected.exists())
            self.assertTrue(Path(other.workdir).is_dir())

    async def test_legacy_tombstone_removes_only_old_session_offloads(self):
        async with self.service(None) as service:
            root = Path(os.environ["AGENT_WORKSPACE_DIR"]) / service.agent_id / "sessions"
            target, peer = root / SID, root / ("b" * 32)
            target.mkdir(parents=True)
            peer.mkdir()
            await service.delete_session(SID, legacy=True)
            self.assertFalse(target.exists())
            self.assertTrue(peer.exists())

    async def test_workspace_cleanup_can_resume_after_sdk_record_is_gone(self):
        async with self.service(None) as service:
            ws = await service.workspace.get_workspace(service.user, service.agent_id, SID)
            root = Path(ws.workdir) / "sessions"
            target, other = root / SID, Path(ws.workdir).parent / ("b" * 32)
            target.mkdir(parents=True)
            other.mkdir()
            with patch.object(ws.get_backend(), "delete_path", side_effect=OSError("locked")):
                with self.assertRaises(OSError):
                    await service.delete_session(SID)
            self.assertTrue(target.is_dir())
            await service.delete_session(SID)
            self.assertFalse(target.exists())
            self.assertTrue(other.is_dir())

    async def test_waiting_for_output_capacity_does_not_consume_model_idle_time(self):
        def respond(request):
            frames = model_stream({"content": "first"}, None).text + model_stream({"content": "last"}, "stop").text
            return httpx.Response(200, headers={"content-type": "text/event-stream"}, text=frames)

        received = []

        async def slow_sink(kind, data):
            if kind == "answer.delta":
                received.append(data["text"])
                if len(received) == 1:
                    await asyncio.sleep(0.3)

        with patch.dict(os.environ, MODEL_STREAM_IDLE_TIMEOUT_SECONDS="0.1"):
            async with self.service(respond) as service:
                await service.execute(SID, "r", "test", "i", None, slow_sink)
        self.assertEqual(received, ["first", "last"])

    async def test_model_truncation_propagates_to_run(self):
        def respond(request):
            return httpx.Response(200, headers={"content-type": "text/event-stream"}, text="data: [DONE]\n\n")
        async with self.service(respond) as service:
            with self.assertRaises(IncompleteModelReply):
                await service.execute(SID, "r", "test", "i", None, AsyncMock())

    async def test_stop_interrupts_only_the_bound_task_and_closes_client(self):
        reached, released = asyncio.Event(), asyncio.Event()

        async def respond(request):
            reached.set()
            try:
                await asyncio.Event().wait()
            finally:
                released.set()

        async with self.service(respond) as service:
            run = asyncio.create_task(service.execute(SID, "r", "test", "i", None, AsyncMock()))
            async with asyncio.timeout(8):
                await reached.wait()
                await service.stop("old")
                self.assertFalse(released.is_set())
                await service.stop("r")
                with self.assertRaises(AgentStopped):
                    await run
                self.assertTrue(released.is_set())

    async def test_multiple_calls_to_same_local_function_keep_each_result(self):
        @tool_policy(ReadOnly())
        def lookup(key: str) -> str:
            """Look up a test identifier."""
            return key.upper()

        requests = []
        @find_first("lookup")
        def respond(request):
            body = json.loads(request.content)
            requests.append(body)
            if len(requests) == 1:
                calls = [{"index": i, "id": key, "type": "function",
                          "function": {"name": "lookup", "arguments": json.dumps({"key": key})}}
                         for i, key in enumerate(("one", "two"))]
                delta, finish = {"role": "assistant", "tool_calls": calls}, "tool_calls"
            else:
                delta, finish = {"role": "assistant", "content": "done"}, "stop"
            chunk = {"id": "c", "model": "test", "object": "chat.completion.chunk", "created": 1,
                     "choices": [{"index": 0, "delta": delta, "finish_reason": finish}]}
            return httpx.Response(200, headers={"content-type": "text/event-stream"},
                                  text=f"data: {json.dumps(chunk)}\n\ndata: [DONE]\n\n")

        async with self.service(respond, [lookup]) as service:
            emit = AsyncMock()
            access = for_run(Access.development("test"), session_id=SID, run_id="r", context=None, permit=None)
            from app.framework.runtime.observation import RunObservation
            from app.framework.runtime.operations import RunOperations
            from time import monotonic
            store = AsyncMock()
            obs = RunObservation(store, app_name="test", app_version=None, template_version=None,
                                 agent_id="test", session_id=SID, run_id="r")
            operations = RunOperations(store, access, "r", "r", None, monotonic() + 60, 10, 5, 1,
                                       lambda: False, lambda: None, store.open_confirmation)
            accepted = AcceptedRun("r", None, None, access=access, observation=obs, operations=operations)
            await service.execute(SID, "r", "test", "i", None, emit, accepted=accepted)
            await obs.end("completed")
            self.assertEqual([t["function"]["name"] for t in requests[0]["tools"]], ["lookup", "discover_capabilities"])
            replies = [c.args[1]["reply_id"] for c in emit.await_args_list if c.args[0] == "reply.bound"]
            blocks = await service.read_replies(SID, replies)
            # Raw SDK blocks include private discovery. Only the business calls emit public events.
            self.assertEqual({b["tool_call_id"]: b["output"] for b in blocks if b["type"] == "tool"},
                             {"find-0": '{"status":"matched"}', "one": "ONE", "two": "TWO"})
            self.assertEqual({c.args[1]["tool_call_id"] for c in emit.await_args_list if c.args[0] == "tool.finished"},
                             {"one", "two"})

    async def test_sdk_results_keep_their_reply_tool_name_and_source(self):
        emit = AsyncMock()
        attempt = Attempt("run", "input", emit)
        attempt.tools = RunTools(SimpleNamespace(unavailable=list, services={}, local_tools={}), "run")
        attempt.tools.remote_model_names = {"search"}
        attempt.tools.model_invocation = lambda name: Invocation(
            "run", name, "model", "mcp" if name == "search" else "local"
        )
        events = [
            ("first", "TOOL_RESULT_START", {"tool_call_name": "lookup"}),
            ("second", "TOOL_RESULT_START", {"tool_call_name": "search"}),
            ("first", "TOOL_RESULT_TEXT_DELTA", {"delta": "A"}),
            ("second", "TOOL_RESULT_END", {"state": "error", "metadata": {}}),
            ("first", "TOOL_RESULT_END", {"state": "success", "metadata": {}}),
        ]
        for entry, (reply, kind, fields) in enumerate(events):
            await attempt.event({"_entry_id": str(entry), "type": kind, "reply_id": reply,
                                 "tool_call_id": "call_1", **fields})
        ids = [call.args[1]["invocation_id"] for call in emit.await_args_list]
        self.assertNotEqual(ids[0], ids[1])
        self.assertEqual(ids[2:], [ids[0], ids[1], ids[0]])
        self.assertEqual(
            [(kind, data["reply_id"], data["tool_call_id"], data["name"], data["source"])
             for kind, data in (call.args for call in emit.await_args_list)],
            [("tool.started", "first", "call_1", "lookup", "local"),
             ("tool.started", "second", "call_1", "search", "mcp"),
             ("tool.output", "first", "call_1", "lookup", "local"),
             ("tool.finished", "second", "call_1", "search", "mcp"),
             ("tool.finished", "first", "call_1", "lookup", "local")],
        )

    async def test_model_errors_keep_the_upstream_cause(self):
        def denied(request):
            return httpx.Response(403, json={"error": {"message": "forbidden"}})

        def timed_out(request):
            raise httpx.ReadTimeout("timeout", request=request)

        for responder, expected, cause in (
            (denied, ModelAccessDenied, PermissionDeniedError), (timed_out, TimeoutError, APITimeoutError),
        ):
            with self.subTest(expected=expected):
                async with self.service(responder) as service:
                    with self.assertRaises(expected) as raised:
                        await service.execute(SID, "r", "question", "i", None, AsyncMock())
                    self.assertIsInstance(raised.exception.__cause__, cause)

    async def test_history_translates_sdk_database_errors(self):
        from sqlalchemy.exc import OperationalError
        from app.framework.runtime.errors import StorageError

        async with self.service(None) as service:
            error = OperationalError(None, None, RuntimeError("private"))
            with patch.object(service.storage, "get_session", side_effect=error):
                with self.assertRaises(StorageError) as raised:
                    await service.title(SID)
                self.assertIs(raised.exception.__cause__, error)
