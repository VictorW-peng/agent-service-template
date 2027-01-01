"""The live stream must hand off from the durable cursor without losing a suffix."""
import asyncio
import json
import unittest
from contextlib import aclosing
from unittest.mock import AsyncMock, patch

from fastapi import Depends, FastAPI, Request

from app.framework.runtime.access import Access

from app.framework.api.events import api, encode_event
from app.framework.db.store import Store
from app.framework.runtime.events import Events
from app.framework.runtime.runs import Runs
from support.store_fixture import make_store_engine


def frame(row):
    data = encode_event(row, live=True)
    if row["type"] in {"stream.ready", "answer.preview"}:
        assert not any(line.startswith("id:") for line in data.splitlines())
    else:
        assert data.startswith(f"id: {row['session_id']}:{row['seq']}\n")
    return json.loads(data.split("data: ")[1])


class LiveStreamTests(unittest.IsolatedAsyncioTestCase):
    def test_only_public_fields_cross_sse_boundary(self):
        row = dict(type="answer.delta", seq=9, run_id="r", session_id="s", text="ok",
                   reply_id="private", block_index=0, source_entry_id="private", first=2, through=4)
        self.assertEqual(frame(row), dict(type="answer.delta", session_id="s", run_id="r",
                                          text="ok", first=2, through=4))
        self.assertNotIn("private", encode_event(row))
        row = dict(type="tool.output", seq=10, run_id="r", session_id="s", reply_id="a",
                   tool_call_id="tool", output={"public": "yes"}, arguments="private")
        self.assertNotIn("private", encode_event(row, live=True))
        self.assertEqual(frame(row)["output"], {"public": "yes"})
        row = dict(type="tool.finished", seq=11, run_id="r", session_id="s", reply_id="a",
                   tool_call_id="tool", name="lookup", source="local", status="success", output=[],
                   output_status="available", result_source="sdk", require_tool_start=True)
        data = frame(row)
        self.assertEqual((data["output_status"], data["output"]), ("available", []))
        self.assertNotIn("result_source", data)
        self.assertNotIn("require_tool_start", data)

    async def asyncSetUp(self):
        engine = await make_store_engine()
        self.addAsyncCleanup(engine.dispose)
        self.app_store = Store(engine, "test")
        self.store = self.app_store.for_owner(Access.development("test").owner)
        self.events = Events(self.store)
        ids = await self.store.accept("hello")
        self.sid, self.rid = ids["session_id"], ids["run_id"]

    async def test_restricted_previews_review_once_per_stream_then_at_commit(self):
        from types import SimpleNamespace

        self.enterContext(patch("app.framework.runtime.output.BATCH_SECONDS", 10))
        access = Access.development("test")
        run = SimpleNamespace(access=access, recheck=AsyncMock(), restricted=False, requires_reuse=True)
        events = self.events.for_store(self.store, access)
        async with events.record(self.sid, self.rid, access=run) as emit:
            await emit("run.started", {"_entry_id": "start"})
            run.restricted = True
            async with aclosing(events.subscribe(self.sid, 2, live=True)) as stream:
                self.assertEqual((await anext(stream))["type"], "stream.ready")
                for n in range(32):
                    await emit("answer.delta", {"text": "word"})
                    self.assertEqual((await anext(stream))["n"], n + 1)
                self.assertEqual(run.recheck.await_count, 2)
        self.assertEqual(run.recheck.await_count, 3)

    async def test_idle_and_live_subscriptions_recheck_and_discard_backlog(self):
        from app.framework.runtime.contracts import Permit

        for live in (False, True):
            with self.subTest(live=live):
                denied = asyncio.Event()
                detected = asyncio.Event()

                async def decide(login, target):
                    if denied.is_set():
                        detected.set()
                        return None
                    return Permit()

                manager = Runs(self.app_store, AsyncMock(), AsyncMock())
                self.addAsyncCleanup(manager.close)
                access = Access.development("test", decide=decide, recheck_seconds=0.03)
                runs = manager.for_access(access)
                async with asyncio.timeout(1), aclosing(runs.subscribe(self.sid, 0, live=live)) as stream:
                    self.assertEqual((await anext(stream))["type"], "run.accepted")
                    if live:
                        async with runs.events.record(self.sid, self.rid) as emit:
                            await emit("run.started", {"_entry_id": "start"})
                            await emit("answer.delta", dict(_entry_id=1, text="queued"))
                    denied.set()
                    await detected.wait()
                    control = await anext(stream)
                    self.assertEqual(encode_event(control, live=live),
                                     'event: access.closed\ndata: {"code": "access_denied"}\n\n')
                    self.assertIsNone(await anext(stream, None))
                self.assertFalse(manager.events.waiters)

    async def test_late_visibility_check_discards_the_ready_frame(self):
        import time
        checked = asyncio.Event()

        async def revision(sid):
            time.sleep(0.07)
            checked.set()
            return 1

        access = Access.development("test", timeout=0.04, recheck_seconds=0.1)
        events = self.events.for_store(self.store, access)
        with patch.object(self.store, "revision", revision):
            async with asyncio.timeout(2), aclosing(events.subscribe(self.sid, 0, live=True)) as stream:
                self.assertEqual((await anext(stream))["type"], "run.accepted")
                await checked.wait()
                self.assertEqual(await anext(stream), {"type": "access.closed", "code": "access_unavailable"})

    async def test_admission_timeout_closes_other_subscriptions_of_same_login(self):
        async def stall(login, target):
            await asyncio.Event().wait()

        manager = Runs(self.app_store, AsyncMock(), AsyncMock())
        self.addAsyncCleanup(manager.close)
        peer = manager.for_access(Access.development("test"))
        slow = manager.for_access(Access.development("test", decide=stall, timeout=0.05, recheck_seconds=0.1))
        async with asyncio.timeout(2), aclosing(peer.subscribe(self.sid, 0, live=True)) as other:
            await anext(other)
            async with aclosing(slow.subscribe(self.sid, 0)) as stream:
                control = {"type": "access.closed", "code": "access_unavailable"}
                async for row in stream:
                    if row["type"] == "access.closed":
                        self.assertEqual(row, control)
                        break
                self.assertEqual(await anext(other), control)

    async def test_slow_successful_reviews_allow_queued_delivery(self):
        from app.framework.runtime.contracts import Permit

        checking = asyncio.Event()

        async def decide(login, target):
            checking.set()
            await asyncio.sleep(0.04)
            return Permit()

        access = Access.development("test", decide=decide, recheck_seconds=0.03)
        events = self.events.for_store(self.store, access)
        async with asyncio.timeout(1), aclosing(events.subscribe(self.sid, 0, live=True)) as stream:
            self.assertEqual((await anext(stream))["type"], "run.accepted")
            await checking.wait()
            self.assertEqual((await anext(stream))["type"], "stream.ready")

    async def test_continuous_previews_do_not_postpone_review_or_override_its_result(self):
        from app.framework.runtime.contracts import Permit

        seen = asyncio.Event()
        done = asyncio.Event()

        async def decide(login, target):
            if seen.is_set():
                raise OSError("private failure")
            return Permit()

        manager = Runs(self.app_store, AsyncMock(), AsyncMock())
        self.addAsyncCleanup(manager.close)
        access = Access.development("test", decide=decide, recheck_seconds=0.05)
        runs = manager.for_access(access)
        async with asyncio.timeout(3), aclosing(runs.subscribe(self.sid, 0, live=True)) as stream:
            await anext(stream)
            self.assertEqual((await anext(stream))["type"], "stream.ready")
            async with runs.events.record(self.sid, self.rid) as emit:
                await emit("run.started", {"_entry_id": "start"})
                async def produce():
                    while not done.is_set():
                        await emit("answer.delta", {"text": "stream"})
                        await asyncio.sleep(0.002)

                producer = asyncio.create_task(produce())
                try:
                    async for event in stream:
                        if event["type"] == "answer.preview":
                            seen.set()
                        if event["type"] == "access.closed":
                            self.assertEqual(event["code"], "access_unavailable")
                            break
                    self.assertTrue(seen.is_set())
                    self.assertIsNone(await anext(stream, None))
                finally:
                    done.set()
                    await producer

    def stream_app(self, access=None):
        app = FastAPI()
        access = access or Access.development("test")

        async def identify(request: Request):
            request.state.access = access

        app.include_router(api, prefix="/api", dependencies=[Depends(identify)])
        app.state.runs = Runs(self.app_store, AsyncMock(), AsyncMock())
        return app, app.state.runs.for_access(access)

    async def test_revocation_interrupts_a_blocked_http_send(self):
        from app.framework.runtime.contracts import Permit
        blocked = asyncio.Event()

        async def decide(login, target):
            if not blocked.is_set():
                return Permit()

        app, runs = self.stream_app(Access.development("test", decide=decide, recheck_seconds=0.02))

        async def send(message):
            if message.get("body"):
                blocked.set()
                await asyncio.Event().wait()

        async with asyncio.timeout(1):
            await app({"type": "http", "method": "GET", "path": f"/api/sessions/{self.sid}/events",
                       "headers": [], "query_string": b""}, asyncio.Event().wait, send)
        self.assertTrue(blocked.is_set())
        self.assertFalse(runs.events.waiters)

    async def test_http_live_option_cursor_precedence_and_disconnect(self):
        self.enterContext(patch("app.framework.runtime.output.BATCH_SECONDS", 10))
        app, runs = self.stream_app()
        sid, rid = self.sid, self.rid
        path = f"/api/sessions/{sid}/events"

        async def read(option, cursor, stop):
            lines = []
            done = asyncio.Event()

            async def receive():
                await done.wait()
                return {"type": "http.disconnect"}

            async def send(message):
                if message["type"] == "http.response.start":
                    lines.append(message["status"])
                elif body := message.get("body"):
                    lines.append(body.decode())
                    if stop in lines[-1]:
                        done.set()

            await app({"type": "http", "method": "GET", "path": path, "headers": [
                (b"last-event-id", cursor.encode())], "query_string": f"after=bad&live={option}".encode()},
                receive, send)
            return lines

        async with asyncio.timeout(4):
            self.assertEqual((await read("true", f"{sid}:0", "detail"))[0], 422)
            self.assertIn("event: reset", (await read("1", f"{sid}:20", "reset"))[1])
            async with runs.events.record(sid, rid) as emit:
                await emit("run.started", {"_entry_id": "start"})
                await emit("answer.delta", {"text": "aa"})
                lines = await read("1", f"{sid}:2", "answer.preview")
                self.assertEqual(lines[0], 200)
                self.assertTrue(lines[1].startswith("event: stream.ready\n"))
                self.assertTrue(lines[2].startswith("event: answer.preview\n"))
            lines = await read("0", f"{sid}:2", "answer.delta")
            self.assertTrue(lines[1].startswith(f"id: {sid}:3\nevent: answer.delta\n"))
            self.assertNotIn("through", lines[1])
            self.assertNotIn(sid, runs.events.waiters)

    async def test_send_failure_releases_listener_before_response_exits(self):
        app, runs = self.stream_app()

        async def send(message):
            if message.get("body"):
                raise RuntimeError("socket closed")

        with self.assertRaisesRegex(RuntimeError, "socket closed"):
            await app({"type": "http", "method": "GET", "asgi": {"spec_version": "2.4"},
                       "path": f"/api/sessions/{self.sid}/events", "headers": [],
                       "query_string": b"live=1"}, AsyncMock(), send)
        self.assertNotIn(self.sid, runs.events.waiters)

    async def test_stalled_network_resets_only_the_slow_live_reader(self):
        app, runs = self.stream_app()
        events = runs.events
        sid, rid = self.sid, self.rid
        stalled, release = asyncio.Event(), asyncio.Event()
        received = []

        async def send(message):
            if body := message.get("body"):
                received.append(json.loads(body.split(b"data: ")[1])["type"])
                stalled.set()
                await release.wait()

        async with asyncio.timeout(5), asyncio.TaskGroup() as tasks:
            tasks.create_task(app({"type": "http", "method": "GET", "asgi": {"spec_version": "2.4"},
                                   "path": f"/api/sessions/{sid}/events", "headers": [],
                                   "query_string": f"live=1&after={sid}:1".encode()}, AsyncMock(), send))
            await stalled.wait()
            async with aclosing(events.subscribe(sid, 1, live=True)) as fast, events.record(sid, rid) as emit:
                await anext(fast)
                await emit("run.started", {"_entry_id": "start"})
                await anext(fast)
                with patch("app.framework.runtime.events.MAX_FRAMES", 2):
                    for n in range(1, 4):
                        await emit("answer.delta", dict(text=str(n)))
                        self.assertEqual(frame(await anext(fast))["n"], n)
                # The in-memory SQLite fixture shares one connection. Flush the
                # batch before the other write, keeping the slow client blocked.
                await emit("reply.saved", {})
                other = await self.store.accept("elsewhere")
                async with events.record(other["session_id"], other["run_id"]) as send_other:
                    await send_other("run.started", {"_entry_id": "other"})
                    await send_other("answer.delta", dict(text="elsewhere"))
                self.assertEqual((await self.store.events(other["session_id"], 2))[0]["text"], "elsewhere")
                release.set()
        self.assertEqual(received, ["stream.ready", "reset"])
        self.assertNotIn(sid, events.waiters)

    async def test_database_overtakes_receipt_during_reconnect(self):
        sid, rid = self.sid, self.rid
        committed, release = asyncio.Event(), asyncio.Event()
        append = self.store.append

        async def delayed_ack(target, kind, data, **source):
            result = await append(target, kind, data, **source)
            if kind == "answer.delta" and not committed.is_set():
                committed.set()
                await release.wait()
            return result

        async with asyncio.timeout(4), self.events.record(sid, rid) as emit:
            await emit("run.started", {"_entry_id": "start"})
            with patch.object(self.store, "append", delayed_ack):
                try:
                    await emit("answer.delta", dict(text="甲"))
                    await committed.wait()
                    await emit("answer.delta", dict(text="甲"))
                    async with aclosing(self.events.subscribe(sid, 3, live=True)) as current, \
                               aclosing(self.events.subscribe(sid, 2, live=True)) as behind:
                        self.assertEqual(frame(await anext(behind))["text"], "甲")
                        for stream in (current, behind):
                            self.assertEqual(frame(await anext(stream))["through"], 1)
                            self.assertEqual(frame(await anext(stream))["n"], 2)
                        release.set()
                        await emit("reply.saved", {})
                        for stream in (current, behind):
                            self.assertEqual(frame(await anext(stream))["first"], 2)
                finally:
                    release.set()

    async def test_replay_acceptance_uses_public_links_and_restarts_numbering(self):
        # Keep the preview uncommitted until record() exits. This in-memory
        # fixture shares one SQLite connection between replay and the writer.
        self.enterContext(patch("app.framework.runtime.output.BATCH_SECONDS", 10))
        sid, rid = self.sid, self.rid
        await self.store.append(rid, "answer.delta", {"text": "old"})
        await self.store.finish(rid, "completed", state={})
        next_id = (await self.store.accept("next", sid))["run_id"]
        await self.store.finish(next_id, "completed", state={})
        async with asyncio.timeout(3), aclosing(self.events.subscribe(sid, 0, live=True)) as stream:
            accepted = frame(await anext(stream))
            self.assertEqual(accepted, dict(type="run.accepted", run_id=rid, session_id=sid, input="hello",
                             base_run_id=None, original_run_id=rid, retry_of_run_id=None))
            self.assertEqual(frame(await anext(stream)), dict(type="answer.delta", session_id=sid,
                             run_id=rid, text="old"))
            for kind in ("run.ended", "run.accepted", "run.ended", "stream.ready"):
                self.assertEqual(frame(await anext(stream))["type"], kind)
            retry = (await self.store.retry(next_id))["run_id"]
            self.events.notify(sid)
            async with self.events.record(sid, retry) as emit:
                await emit("run.started", {"_entry_id": "start"})
                await emit("answer.delta", dict(text="新"))
                accepted = frame(await anext(stream))
                self.assertEqual(accepted, dict(type="run.accepted", run_id=retry, session_id=sid, input="next",
                                 base_run_id=rid, original_run_id=next_id, retry_of_run_id=next_id))
                self.assertEqual(frame(await anext(stream))["type"], "run.started")
                self.assertEqual(frame(await anext(stream))["n"], 1)
            self.assertNotIn("base_run_id", (await self.store.events(sid, 0))[0])

    async def test_preview_before_commit_and_join_after_first_piece(self):
        self.enterContext(patch("app.framework.runtime.output.BATCH_SECONDS", 10))
        sid, rid = self.sid, self.rid
        async with asyncio.timeout(3), aclosing(self.events.subscribe(sid, 1, live=True)) as first:
            self.assertEqual(frame(await anext(first)), dict(type="stream.ready", session_id=sid,
                             cursor=f"{sid}:1", active_run_id=rid, through=0))
            async with self.events.record(sid, rid) as emit:
                await emit("run.started", {"_entry_id": "start"})
                self.assertEqual(frame(await anext(first))["type"], "run.started")
                await emit("answer.delta", dict(text="甲", reply_id="a", block_index=0))
                async with aclosing(self.events.subscribe(sid, 2, live=True)) as late:
                    self.assertEqual(frame(await anext(late))["through"], 0)
                    await emit("answer.delta", dict(text="🧩", reply_id="a", block_index=0))
                    for stream in (first, late):
                        for n, text in enumerate(("甲", "🧩"), 1):
                            self.assertEqual(frame(await anext(stream)), dict(
                                type="answer.preview", session_id=sid, run_id=rid, n=n, text=text))
                    await emit("reply.saved", {})
                    for stream in (first, late):
                        row = await anext(stream)
                        self.assertEqual(frame(row), dict(type="answer.delta", session_id=sid, run_id=rid,
                                                         text="甲🧩", first=1, through=2))
                        self.assertNotIn("through", encode_event(row))

    def test_legacy_private_frame_only_advances_cursor(self):
        old = dict(type="thinking.delta", seq=5, run_id="r", session_id="s", reply_id="a",
                   block_index=0, text="private")
        self.assertEqual(frame(old)["text"], "")
        self.assertNotIn("private", encode_event(old))

    async def test_thinking_receipt_blocks_live_and_reconnected_preview(self):
        sid, rid = self.sid, self.rid
        blocked, release = asyncio.Event(), asyncio.Event()
        append = self.store.append

        async def hold(target, kind, data, **source):
            if kind == "thinking.finished":
                blocked.set()
                await release.wait()
            return await append(target, kind, data, **source)

        block = dict(reply_id="a", block_index=0)
        async with asyncio.timeout(4), self.events.record(sid, rid) as emit:
            await emit("run.started", {"_entry_id": "start"})
            with patch.object(self.store, "append", hold):
                await emit("thinking.started", block)
                await emit("thinking.finished", block)
                await blocked.wait()
                async with aclosing(self.events.subscribe(sid, 3, live=True)) as first:
                    self.assertEqual(frame(await anext(first))["through"], 0)
                    await emit("answer.delta", dict(block, text="甲"))
                    await emit("answer.delta", dict(block, text="乙"))
                    async with aclosing(self.events.subscribe(sid, 3, live=True)) as late:
                        self.assertEqual(frame(await anext(late))["through"], 0)
                        release.set()
                        await emit("reply.saved", {})
                        await emit("answer.delta", dict(block, text="丙"))
                        for stream in first, late:
                            self.assertEqual(frame(await anext(stream))["type"], "thinking.finished")
                            self.assertEqual(frame(await anext(stream))["through"], 2)
                            self.assertEqual(frame(await anext(stream))["n"], 3)
