import asyncio
import json
import sqlite3
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager, closing
from pathlib import Path
from threading import Barrier, Event
from unittest.mock import patch

from agentscope.app.storage import AgentData
from sqlalchemy import event

from app.extensions import Branding, BusinessApp, ReadOnly, RunHooks, tool_policy
from app.framework.db.store import Store
from app.framework.runtime.errors import DatabaseUnavailable, Missing, StorageError
from support.store_fixture import development_store, instrument_development_runs
from support.http_fixture import sqlite_database
from support.runs import find_response, find_first, model_stream, replay, wait_run, with_model


class SQLiteConcurrencyTests(unittest.TestCase):
    def test_simultaneous_questions_share_one_admission(self):
        calls = []
        release = asyncio.Event()

        async def respond(request):
            calls.append(request)
            if len(calls) > 1:
                await release.wait()
            return model_stream({"content": "ok"}, "stop")

        with with_model(respond, default_storage=True) as client, ThreadPoolExecutor(2) as pool:
            seed = client.post("/api/runs", json={"input": "seed"}).json()
            sid = seed["session_id"]
            wait_run(client, seed["run_id"])
            cursor = client.get(f"/api/sessions/{sid}").json()["cursor"]
            start = Barrier(2, timeout=5)

            def ask(question):
                start.wait()
                return client.post("/api/runs", json={"input": question, "session_id": sid})

            try:
                responses = sorted(pool.map(ask, ("one", "two")), key=lambda r: r.status_code)
                self.assertEqual([r.status_code for r in responses], [202, 409])
                rid = responses[0].json()["run_id"]
                self.assertEqual(responses[1].json()["active_run_id"], rid)
            finally:
                client.portal.call(release.set)
            self.assertEqual(wait_run(client, rid)["status"], "completed")
            events = replay(client, sid, after=cursor)
            self.assertEqual([e["type"] for e in events].count("run.accepted"), 1)
            self.assertEqual(len(calls), 2)

    def test_external_writer_timeout_leaves_no_admission(self):
        calls = []

        def respond(request):
            calls.append(request)
            return model_stream({"content": "ok"}, "stop")

        with with_model(respond, default_storage=True) as client:
            path = client.app.state.runs.store.engine.url.database
            with closing(sqlite3.connect(path)) as writer:
                writer.execute("BEGIN IMMEDIATE")
                response = client.post("/api/runs", json={"input": "blocked"})
                self.assertEqual(response.status_code, 503)
                self.assertEqual(client.get("/api/sessions").json(), [])
                self.assertEqual(calls, [])
            ids = client.post("/api/runs", json={"input": "retry"}).json()
            self.assertEqual(wait_run(client, ids["run_id"])["status"], "completed")
            self.assertEqual(len(calls), 1)

    def test_finish_recovers_after_real_writer_timeout_without_replaying_work(self):
        messages, tools, archives = [], [], []
        saved, timed_out = Event(), Event()
        release = asyncio.Event()

        @tool_policy(ReadOnly())
        def lookup() -> str:
            """Look up a marker."""
            tools.append("lookup")
            return "orchid"

        @find_first("lookup")
        def respond(request):
            history = json.loads(request.content)["messages"]
            messages.append(history)
            if len(messages) == 1:
                call = {"index": 0, "id": "lookup", "type": "function",
                        "function": {"name": "lookup", "arguments": "{}"}}
                return model_stream({"role": "assistant", "tool_calls": [call]}, "tool_calls")
            return model_stream({"content": "saved orchid"}, "stop")

        def bind(run):
            async def archive(answer):
                archives.append(run.run_id)
                saved.set()
                await release.wait()
            return RunHooks(after_saved=archive)

        business = BusinessApp(AgentData(name="helper", system_prompt="Look up a marker."),
                               branding=Branding(), local_tools=(lookup,), bind=bind)
        with with_model(respond, business=business, default_storage=True) as client:
            engine = client.app.state.runs.store.engine

            @event.listens_for(engine.sync_engine, "handle_error")
            def observe_timeout(context):
                if getattr(context.original_exception, "sqlite_errorcode", None) == sqlite3.SQLITE_BUSY:
                    timed_out.set()

            ids = client.post("/api/runs", json={"input": "lookup"}).json()
            sid, rid = ids["session_id"], ids["run_id"]
            with closing(sqlite3.connect(engine.url.database)) as writer:
                try:
                    self.assertTrue(saved.wait(10))
                    writer.execute("BEGIN IMMEDIATE")
                finally:
                    client.portal.call(release.set)
                self.assertTrue(timed_out.wait(10))
            self.assertEqual(wait_run(client, rid)["status"], "completed")
            self.assertEqual([e["type"] for e in replay(client, sid)].count("run.ended"), 1)
            self.assertEqual((len(messages), tools, archives), (2, ["lookup"], [rid]))
            followup = client.post("/api/runs", json={"session_id": sid, "input": "continue"})
            self.assertEqual(followup.status_code, 202)
            reply = wait_run(client, followup.json()["run_id"])
            self.assertEqual((reply["status"], reply["base_run_id"]), ("completed", rid))
            self.assertIn("saved orchid", str(messages[-1]))

    def test_parallel_sessions_keep_independent_tools_answers_and_streams(self):
        keys = ("orchid", "maple")
        models = asyncio.Barrier(2)
        tools = []
        waiting = Event()
        release = asyncio.Event()
        messages = []

        @tool_policy(ReadOnly())
        async def echo(label: str) -> str:
            """Return the supplied label."""
            tools.append(label)
            if len(tools) == 2:
                waiting.set()
            await release.wait()
            return label

        async def respond(request):
            body = json.loads(request.content)
            if "echo" not in {t["function"]["name"] for t in body.get("tools", [])}:
                return find_response("echo")
            history = body["messages"]
            messages.append(str(history))
            key, = [key for key in keys if key in str(history)]
            if history[-1].get("tool_call_id") == "echo":
                return model_stream({"content": f"answer {key}"}, "stop")
            await asyncio.wait_for(models.wait(), timeout=5)
            call = {"index": 0, "id": "echo", "type": "function",
                    "function": {"name": "echo", "arguments": json.dumps({"label": key})}}
            return model_stream({"role": "assistant", "tool_calls": [call]}, "tool_calls")

        business = BusinessApp(AgentData(name="helper", system_prompt="Echo the input."),
                               branding=Branding(), local_tools=(echo,))
        with with_model(respond, business=business, default_storage=True) as client, ThreadPoolExecutor(4) as pool:
            store = instrument_development_runs(client.app.state.runs).store
            finish = store.finish
            attempts = []

            async def disconnect_once(*args, **kwargs):
                attempts.append(args)
                if len(attempts) == 1:
                    raise DatabaseUnavailable()
                return await finish(*args, **kwargs)

            self.enterContext(patch.object(store, "finish", disconnect_once))
            streams = {}
            try:
                for key in keys:
                    ids = client.post("/api/runs", json={"input": key}).json()
                    sid = ids["session_id"]
                    opened = Event()
                    stream = pool.submit(replay, client, sid, opened=opened)
                    self.assertTrue(opened.wait(5))
                    streams[key] = sid, ids["run_id"], stream
                self.assertTrue(waiting.wait(5))
                with closing(sqlite3.connect(client.app.state.runs.store.engine.url.database)) as writer:
                    writer.execute("BEGIN IMMEDIATE")
                suffixes = {}
                for key, (sid, rid, _) in streams.items():
                    view = client.get(f"/api/sessions/{sid}").json()
                    self.assertEqual(view["active_run_id"], rid)
                    cursor = view["cursor"]
                    suffixes[key] = int(cursor.split(":")[1]), pool.submit(replay, client, sid, after=cursor)
            finally:
                client.portal.call(release.set)
            for key, (sid, rid, stream) in streams.items():
                run = wait_run(client, rid)
                self.assertEqual((run["status"], run["answer"]), ("completed", f"answer {key}"))
                self.assertEqual([t["output"] for t in run["tools"]], [key])
                events = stream.result()
                self.assertEqual(events, replay(client, sid))
                offset, suffix = suffixes[key]
                self.assertEqual(suffix.result(), events[offset:])
                self.assertEqual({e["run_id"] for e in events}, {rid})
                self.assertEqual([e["type"] for e in events].count("tool.finished"), 1)
                committed = client.portal.call(development_store(client.app.state.runs.store).events, sid, 0)
                self.assertEqual([e["seq"] for e in committed], list(range(1, len(events) + 1)))
            self.assertEqual(len(attempts), 3)
            self.assertCountEqual(tools, keys)
            self.assertEqual(len(messages), 4)


class SQLiteViewTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        self.path = Path(directory) / "runs.db"
        engine, _ = await self.enterAsyncContext(sqlite_database(self.path)())
        self.store = development_store(Store(engine, "test"))
        self.engine = engine.sync_engine

    async def test_missing_table_is_not_a_retryable_lock_timeout(self):
        ids = await self.store.accept("question")
        with closing(sqlite3.connect(self.path)) as writer:
            writer.execute("DROP TABLE log_session_event")
        with self.assertRaises(StorageError) as error:
            await self.store.finish(ids["run_id"], "completed", state={})
        self.assertNotIsInstance(error.exception, DatabaseUnavailable)

    async def test_run_reads_keep_the_view_where_the_session_was_visible(self):
        # The WAL test fixture lets a second connection commit during a read.
        with closing(sqlite3.connect(self.path)) as writer:
            for read in (self.store.execution, self.store.run_snapshot):
                with self.subTest(read=read.__name__):
                    ids = await self.store.accept("question")

                    def hide_session(conn, cursor, statement, *args):
                        if statement.startswith("SELECT") and writer.total_changes == previous:
                            writer.execute("UPDATE t_session SET is_deleted=1 WHERE session_no=?",
                                           (ids["session_id"],))
                            writer.commit()

                    previous = writer.total_changes
                    event.listen(self.engine, "after_cursor_execute", hide_session)
                    try:
                        result = await read(ids["run_id"])
                    finally:
                        event.remove(self.engine, "after_cursor_execute", hide_session)
                    self.assertEqual((result[0] if isinstance(result, tuple) else result)["status"], "accepted")
                    with self.assertRaises(Missing):
                        await read(ids["run_id"])

    async def test_only_committed_writes_advance_the_view(self):
        ids = await self.store.accept("question")
        rid = ids["run_id"]
        engine = self.store.engine
        staged = asyncio.Event()
        release = asyncio.Event()

        class PausedCommit:
            @asynccontextmanager
            async def begin(self):
                async with engine.begin() as conn:
                    yield conn
                    staged.set()
                    await release.wait()

        writer = development_store(Store(PausedCommit(), "test"))
        async with asyncio.timeout(5):
            write = asyncio.create_task(writer.append(rid, "run.started", {}))
            await staged.wait()
            view, events = await self.store.run_snapshot(rid)
            self.assertEqual((view["status"], len(events)), ("accepted", 1))
            release.set()
            await write
            view, events = await self.store.run_snapshot(rid)
            self.assertEqual((view["status"], len(events)), ("running", 2))

            staged.clear()
            release.clear()
            write = asyncio.create_task(writer.stop(rid))
            await staged.wait()
            write.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await write
            await self.store.finish(rid, "completed", state={})
            view, events = await self.store.run_snapshot(rid)
            self.assertEqual((view["status"], len(events)), ("completed", 3))
