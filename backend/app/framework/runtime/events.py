import asyncio
import json
from collections import defaultdict, deque
from contextlib import asynccontextmanager
from uuid import uuid4

from .content import tool_identity, tool_key
from .errors import Missing
from .output import RunOutput, UnconfirmedOutput

PAGE_SIZE = 128
HEARTBEAT = 15
MAX_FRAMES = 2048
MAX_BYTES = 512 * 1024


class Subscription:
    def __init__(self, sid, seq):
        self.sid = sid
        self.seq = seq
        self.starts = {}
        self.signal = asyncio.Event()
        self.ending = None
        self.pending = deque()
        self.size = 0

    def end(self, reason):
        self.ending = reason
        self.pending.clear()
        self.size = 0
        self.signal.set()

    def enqueue(self, row, size=0):
        if self.ending or (row is None and self.pending and self.pending[-1][0] is None):
            return
        if len(self.pending) >= MAX_FRAMES or self.size + size > MAX_BYTES:
            self.end("reset")
            return
        self.pending.append((row, size))
        self.size += size
        self.signal.set()

    async def online(self):
        while not self.ending:
            if not self.pending:
                self.signal.clear()
                try:
                    await asyncio.wait_for(self.signal.wait(), timeout=HEARTBEAT)
                except TimeoutError:
                    yield None
                    return
                continue
            row, size = self.pending.popleft()
            self.size -= size
            if row is None or row["seq"] > self.seq + 1:
                return  # A control notification or gap requires a fresh read.
            if row["seq"] > self.seq:
                yield self.deliver(row)

    def deliver(self, row):
        self.seq = row["seq"]
        if row["type"].startswith("tool."):
            key = tool_key(row)
            if row["type"] == "tool.started":
                self.starts[key] = tool_identity(row)
            else:
                return {**row, **self.starts.get(key, {})}
        elif row["type"] == "run.ended":
            self.starts.clear()
        return row

    async def replay(self, store, through):
        while self.seq < through:
            rows = await store.event_page(self.sid, self.seq, through, PAGE_SIZE)
            if not rows:
                return
            for row in rows:
                if self.ending:
                    return
                if row["seq"] != self.seq + 1:
                    return
                yield self.deliver(row)


class Events:
    def __init__(self, store):
        self.store = store
        self.waiters = defaultdict(set)
        self.boot_id = uuid4().hex
        self.outputs = {}

    def publish(self, row):
        sid = row["session_id"]
        if listeners := self.waiters.get(sid):
            size = len(json.dumps(row, ensure_ascii=False).encode())
            if size > MAX_BYTES and row["type"].startswith("tool."):
                self.notify(sid)
                return
            for sub in listeners:
                sub.enqueue(row, size)

    @asynccontextmanager
    async def record(self, sid, rid):
        key = sid, rid
        if key in self.outputs:
            raise RuntimeError("Run already recording")
        output = self.outputs[key] = RunOutput(self.store, sid, rid, self.boot_id, self.publish)
        try:
            yield output.emit
        finally:
            try:
                await output.close()
            except UnconfirmedOutput:
                for sub in self.waiters.get(sid, ()):
                    sub.end("close")
                raise
            finally:
                del self.outputs[key]

    def close(self):
        for output in self.outputs.values():
            output.stop()
            output.writer.cancel()
        for listeners in self.waiters.values():
            for sub in listeners:
                sub.end("close")

    def stop(self, sid, rid):
        if output := self.outputs.get((sid, rid)):
            output.stop()

    def notify(self, sid):
        for sub in self.waiters.get(sid, ()):
            sub.enqueue(None)

    def deleted(self, sid):
        for sub in self.waiters.get(sid, ()):
            sub.end("session.deleted")

    async def subscribe(self, sid, seq):
        sub = Subscription(sid, seq)
        self.waiters[sid].add(sub)
        try:
            head = await self.store.stream_head(sid)
            if 0 < seq <= head.seq:
                for start in await self.store.tool_starts_at_cursor(sid, seq):
                    sub.starts[tool_key(start)] = tool_identity(start)
            while True:
                if 0 <= sub.seq <= head.seq:
                    async for row in sub.replay(self.store, head.seq):
                        yield row
                if sub.ending:
                    break
                if sub.seq != head.seq:
                    sub.end("reset")
                    break
                async for row in sub.online():
                    yield row
                if sub.ending:
                    break
                head = await self.store.stream_head(sid)
            if sub.ending == "session.deleted":
                raise Missing(sid)
            if sub.ending == "reset":
                yield {"type": "reset", "session_id": sid, "seq": head.seq}
        except Missing:
            yield {"type": "session.deleted", "session_id": sid, "seq": sub.seq + 1}
        finally:
            self.waiters[sid].discard(sub)
            if not self.waiters[sid]:
                del self.waiters[sid]
