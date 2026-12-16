"""Test-only paced model and storage controls for one browser sample at a time."""
import asyncio
from contextvars import ContextVar
from time import perf_counter
from uuid import uuid4

from sqlalchemy import event

subscription = ContextVar("subscription", default=False)


class ObserveRequests:
    def __init__(self, app, probe):
        self.app, self.probe = app, probe

    async def __call__(self, scope, receive, send):
        path = scope.get("path", "")
        if not path.startswith("/api/sessions/"):
            return await self.app(scope, receive, send)
        if not path.endswith("/events"):
            if self.probe.question and scope["method"] == "GET":
                self.probe.stats["snapshots"] += 1
            return await self.app(scope, receive, send)

        async def observe(message):
            if self.probe.question and message.get("body", b"").startswith(b":"):
                self.probe.stats["heartbeats"] += 1
            await send(message)

        token = subscription.set(True)
        try:
            await self.app(scope, receive, observe)
        finally:
            subscription.reset(token)


def now():
    return perf_counter() * 1000


class StreamProbe:
    question = None

    def __init__(self, app):
        self.app = app
        app.add_middleware(ObserveRequests, probe=self)
        app.get("/model/clock")(self.clock)
        app.get("/model/stream")(self.report)
        app.post("/model/stream")(self.configure)
        app.post("/model/stream/start")(self.start)
        app.post("/model/stream/blocked")(self.wait_for_write)
        app.post("/model/stream/next")(self.send_second)
        app.post("/model/stream/release")(self.release)

    async def clock(self):
        return now()

    def listen(self, engine):
        @event.listens_for(engine.sync_engine, "after_cursor_execute")
        def executed(conn, cursor, sql, params, context, many):
            if not self.question or "log_session_event" not in sql:
                return
            if context.isinsert:
                kind = context.compiled_parameters[0]["event_type"]
                conn.info["stream_tx"] = "bodyWrites" if kind == "answer.delta" else "controlWrites"
            elif subscription.get() and ".seq >" in sql:
                self.stats["eventReads"] += 1

        @event.listens_for(engine.sync_engine, "commit")
        def commit(conn):
            if kind := conn.info.pop("stream_tx", None):
                self.stats[kind] += 1
                if kind == "bodyWrites":
                    self.stats["bodyEventReads"] = self.stats["eventReads"] - self.initial_reads

        @event.listens_for(engine.sync_engine, "rollback")
        def rollback(conn):
            conn.info.pop("stream_tx", None)

    async def report(self):
        self.question = None
        return dict(stats=self.stats, produced=self.produced, sent=self.sent, start=self.start_time)

    async def configure(self, count: int, interval: int, delay: int = 0, pause: bool = False):
        if not hasattr(self, "append"):
            store = self.app.state.runs.store
            self.append = store.append
            store.append = self.write
        self.initial_reads = 0
        self.rid = None
        self.delay = delay
        self.stats = dict(bodyWrites=0, controlWrites=0, eventReads=0, snapshots=0, heartbeats=0)
        self.question = "STREAM_" + uuid4().hex
        self.count, self.interval = count, interval
        self.ready = asyncio.Event()
        self.pause = pause
        self.blocked = asyncio.Event()
        self.allow_second = asyncio.Event()
        self.sent_second = asyncio.Event()
        self.resume = asyncio.Event()
        self.produced, self.sent = [], []
        return self.question

    async def wait_for_write(self):
        await asyncio.wait_for(self.blocked.wait(), timeout=30)

    async def send_second(self):
        self.allow_second.set()
        await asyncio.wait_for(self.sent_second.wait(), timeout=30)
        return self.sent

    async def release(self):
        self.allow_second.set()
        self.resume.set()

    async def write(self, rid, event_type, payload, **kwargs):
        if rid == self.rid and event_type == "answer.delta":
            if self.pause and not self.blocked.is_set():
                self.blocked.set()
                await asyncio.wait_for(self.resume.wait(), timeout=45)
            if self.delay:
                await asyncio.sleep(self.delay / 1000)
        return await self.append(rid, event_type, payload, **kwargs)

    async def start(self, rid: str):
        self.rid = rid
        self.ready.set()

    async def chunks(self, frame):
        await asyncio.wait_for(self.ready.wait(), timeout=60)
        pending = asyncio.Queue()

        async def produce():
            self.start_time = now()
            for i in range(self.count):
                if self.pause and i == 1:
                    await self.allow_second.wait()
                due = self.start_time + self.interval * i
                await asyncio.sleep(max(0, (due - now()) / 1000))
                self.produced.append(now())
                pending.put_nowait(frame({"content": f"M{i + 1:04d}."}))

        async with asyncio.TaskGroup() as group:
            group.create_task(produce())
            for _ in range(self.count):
                chunk = await pending.get()
                if not self.sent:
                    self.initial_reads = self.stats["eventReads"]
                self.sent.append(now())
                yield chunk
                if len(self.sent) == 2:
                    self.sent_second.set()
        yield frame({}, "stop")
        yield "data: [DONE]\n\n"
