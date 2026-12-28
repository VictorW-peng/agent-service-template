import asyncio
import json
from collections import defaultdict, deque
from contextlib import asynccontextmanager, contextmanager
from uuid import uuid4

from .access import access_timeout
from .content import tool_identity, tool_key
from .errors import AccessDenied, AccessUnavailable, AgentStopped, Missing
from .rechecks import Rechecks
from .local_preview import LocalPreview, PreviewFrame
from .output import Fragment, RunOutput, UnconfirmedOutput

PAGE_SIZE = 128
HEARTBEAT = 15
MAX_FRAMES = 2048
MAX_BYTES = 512 * 1024


ACCESS_ENDS = {"access_denied", "access_revoked", "access_unavailable"}


class Subscription:
    def __init__(self, sid, seq, live, access, interrupt):
        self.interrupt = interrupt
        self.access = access
        self.sid = sid
        self.seq = seq
        self.live = live
        self.page = None
        self.online_ready = False
        self.channels = set()
        self.active = None
        self.seen = 0
        self.starts = {}
        self.signal = asyncio.Event()
        self.ending = None
        self.delivering = None
        self.pending = deque()
        self.size = 0

    @contextmanager
    def delivery(self, row):
        # The generator stays suspended at yield until the ASGI send returns.
        # Keep that send revocable even for a different login of the owner.
        if row and row.get("restricted_delivery"):
            self.delivering = row["run_id"]
        try:
            yield row
        finally:
            self.delivering = None

    def end(self, reason):
        if self.ending in ACCESS_ENDS:
            return
        self.ending = reason
        if reason in ACCESS_ENDS and self.interrupt:
            self.interrupt()
        for channel in tuple(self.channels):
            channel.detach()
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

    async def initialize(self, store):
        head = await store.stream_head(self.sid)
        if not 0 <= self.seq <= head.seq:
            # A client-supplied cursor is not delivery progress until validated.
            self.seq = head.seq
            if not self.ending:
                self.end("reset")
        elif self.seq:
            for start in await store.tool_starts_at_cursor(self.sid, self.seq):
                self.starts[tool_key(start)] = tool_identity(start)
        return head

    def ready(self, head):
        self.active, self.seen = head.active_run_id, head.through
        return dict(type="stream.ready", session_id=self.sid, cursor=f"{self.sid}:{head.seq}",
                    active_run_id=self.active, through=self.seen)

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
            if isinstance(row, PreviewFrame):
                yield row
                continue
            if isinstance(row, Fragment):
                # run.started always precedes a preview. A newer read may
                # already include its commit, or even a later run.
                if row.run_id != self.active or row.n <= self.seen:
                    continue
                if row.n != self.seen + 1:
                    self.end("reset")
                    return
                self.seen = row.n
                preview = dict(type="answer.preview", session_id=self.sid, run_id=row.run_id, n=row.n, text=row.text)
                if row.restricted:
                    preview["restricted_delivery"] = True
                yield preview
                continue
            if row is None or row["seq"] > self.seq + 1:
                return  # A control notification or gap requires a fresh read.
            if row["seq"] > self.seq:
                yield self.deliver(row)

    def deliver(self, row):
        self.seq = row["seq"]
        if row["type"] == "run.accepted":
            self.active, self.seen = row["run_id"], 0
        elif row["type"] == "answer.delta":
            self.seen = max(self.seen, row.get("through", 0))
        elif row["type"].startswith("tool."):
            key = tool_key(row)
            if row["type"] == "tool.started":
                self.starts[key] = tool_identity(row)
            else:
                return {**row, **self.starts.get(key, {})}
        elif row["type"] == "run.ended":
            self.active = None
            self.starts.clear()
        return row

    async def replay(self, store, through):
        while self.seq < through:
            rows = await store.event_page(self.sid, self.seq, through, PAGE_SIZE, live=self.live)
            if not rows:
                return
            for row in rows:
                if self.ending:
                    return
                if row["seq"] != self.seq + 1:
                    return
                yield self.deliver(row)


class Events:
    def __init__(self, store, on_denial=None):
        self.access = None
        self.on_denial = on_denial
        self.store = store
        self.page = None
        self.channels = {}
        self.waiters = defaultdict(set)
        self.boot_id = uuid4().hex
        self.outputs = {}
        self.shutdown = asyncio.Event()

    def for_store(self, store, access):
        bound = Events(store, self.on_denial)
        bound.access = access
        bound.channels = self.channels
        bound.waiters = self.waiters
        bound.outputs = self.outputs
        bound.boot_id = self.boot_id
        bound.shutdown = self.shutdown
        return bound

    def bind_page(self, sid, rid, new_session):
        if not self.page:
            return
        channel = LocalPreview(self.page, rid, self.access)
        for sub in self.waiters.get(sid, ()):
            if sub.online_ready:
                channel.bind(sub)
        if channel.bound or new_session:
            self.channels[sid, rid] = channel

    def release_page(self, sid, rid, status):
        if channel := self.channels.pop((sid, rid), None):
            channel.finish(status)

    def close_login(self, access, reason):
        for listeners in self.waiters.values():
            for sub in listeners:
                if sub.access and sub.access.same_login(access):
                    sub.end(reason.code)

    def close_run(self, sid, rid, reason):
        self.release_page(sid, rid, "revoked")
        if output := self.outputs.get((sid, rid)):
            output.revoke()
        for sub in self.waiters.get(sid, ()):
            if (sub.delivering != rid and self.access and sub.access
                    and not sub.access.same_login(self.access)):
                continue
            sub.end("access_revoked" if reason is AccessDenied else reason.code)

    def publish(self, row):
        sid = row["session_id"]
        if listeners := self.waiters.get(sid):
            size = len(json.dumps(row, ensure_ascii=False).encode())
            if size > MAX_BYTES and row["type"].startswith("tool."):
                self.notify(sid)
                return
            for sub in listeners:
                sub.enqueue(row, size)
        if row["type"] == "thinking.started" and (channel := self.channels.get((sid, row["run_id"]))):
            channel.committed(row)

    def preview(self, sid, fragment):
        for sub in self.waiters.get(sid, ()):
            if sub.live:
                sub.enqueue(fragment, fragment.size)

    @asynccontextmanager
    async def record(self, sid, rid, *, checks=None, access=None):
        key = sid, rid
        if key in self.outputs:
            raise RuntimeError("Run already recording")
        output = self.outputs[key] = RunOutput(self.store, sid, rid, self.boot_id, self.publish, self.preview, checks,
                                               access=access)
        output.local_preview = self.channels.get(key)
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
        self.shutdown.set()
        for output in self.outputs.values():
            output.abort()
        for listeners in self.waiters.values():
            for sub in listeners:
                sub.end("close")

    def stop(self, sid, rid):
        self.release_page(sid, rid, "stopped")
        if output := self.outputs.get((sid, rid)):
            output.stop()

    def notify(self, sid):
        for sub in self.waiters.get(sid, ()):
            sub.enqueue(None)

    def deleted(self, sid):
        for sub in self.waiters.get(sid, ()):
            sub.end("session.deleted")

    async def subscribe(self, sid, seq, *, live=False, interrupt=None):
        # The endpoint may still be awaiting its revision check at shutdown.
        if self.shutdown.is_set():
            return
        sub = Subscription(sid, seq, live, self.access, interrupt)

        async def admit():
            try:
                await self.access.admit()
            except (AccessDenied, AccessUnavailable) as exc:
                (self.on_denial or self.close_login)(self.access, type(exc))

        async def review():
            if sub.ending:
                return
            deadline = asyncio.get_running_loop().time() + self.access.timeout
            await admit()
            if sub.ending:
                return
            try:
                async with access_timeout(self.access.timeout, deadline=deadline):
                    await self.store.revision(sid)
            except Missing:
                sub.end("session.deleted")
            except Exception:
                sub.end("access_unavailable")

        checks = None

        async def permitted(row=None):
            if checks:
                await checks.ready()
            if sub.ending or not row:
                return not sub.ending
            if isinstance(row, PreviewFrame):
                await admit()
                if not sub.ending and (output := self.outputs.get((sid, row.channel.rid))):
                    try:
                        await output.access.recheck()
                    except (AccessDenied, AccessUnavailable) as exc:
                        sub.end("access_revoked" if isinstance(exc, AccessDenied) else exc.code)
                    except AgentStopped:
                        row.channel.detach()
                return not sub.ending
            if not row.get("restricted_delivery"):
                return True
            if row["type"] not in ("answer.preview", "answer.delta", "thinking.delta", "tool.output", "tool.finished"):
                return not sub.ending
            output = self.outputs.get((sid, row["run_id"]))
            if output:
                same = self.access is not None and output.access.access.same_login(self.access)
                try:
                    await output.review_delivery()
                except (AccessDenied, AccessUnavailable) as exc:
                    if same:
                        sub.end("access_revoked" if isinstance(exc, AccessDenied) else exc.code)
                if same or sub.ending:
                    return not sub.ending
            # Committed history needs current admission, not renewed authority
            # to query its source. Never substitute this login for the run's.
            if self.access:
                await admit()
            return not sub.ending

        self.waiters[sid].add(sub)
        if live and self.page:
            sub.page = self.page
            for (owner, _), channel in self.channels.items():
                if owner == sid:
                    channel.bind(sub)
        try:
            # Capture the tail before yielding, then close the gap between
            # the HTTP admission and registration with close_login().
            if live:
                for (owner, _), output in self.outputs.items():
                    if owner == sid:
                        output.replay_pending(sub.enqueue)
            if self.access:
                await admit()
                if sub.ending in ACCESS_ENDS:
                    yield {"type": "access.closed", "code": sub.ending}
                    return
                checks = Rechecks(self.access.recheck_seconds, review)
            head = await sub.initialize(self.store)
            initial = True
            while True:
                async for row in sub.replay(self.store, head.seq):
                    if not await permitted(row):
                        break
                    with sub.delivery(row):
                        yield row
                if sub.ending:
                    break
                if sub.seq != head.seq:
                    sub.end("reset")
                    break
                if live and initial and await permitted():
                    initial = False
                    yield sub.ready(head)
                    sub.online_ready = True
                    for channel in tuple(sub.channels):
                        channel.flush()
                async for row in sub.online():
                    if not await permitted(row):
                        break
                    if isinstance(row, PreviewFrame):
                        row = row.take(sub)
                        if not row:
                            continue
                    if row and row["type"] == "answer.preview" and row.get("restricted_delivery"):
                        output = self.outputs.get((sid, row["run_id"]))
                        if not output or output.revoked:
                            continue
                    with sub.delivery(row):
                        yield row
                if sub.ending:
                    break
                head = await self.store.stream_head(sid)
            if sub.ending in ACCESS_ENDS:
                yield {"type": "access.closed", "code": sub.ending}
            if sub.ending == "session.deleted":
                raise Missing(sid)
            if sub.ending == "reset":
                # Direct receipts can advance the cursor beyond the last read.
                yield {"type": "reset", "session_id": sid, "seq": max(head.seq, sub.seq)}
        except Missing:
            yield {"type": "session.deleted", "session_id": sid, "seq": sub.seq + 1}
        finally:
            for channel in tuple(sub.channels):
                channel.detach()
            self.waiters[sid].discard(sub)
            if not self.waiters[sid]:
                del self.waiters[sid]
            if checks:
                await checks.close()
