"""Serialize one run's input while a separate task commits its sealed batches."""
import asyncio
from collections import deque
from typing import NamedTuple

from .errors import AccessDenied, AccessUnavailable, AgentStopped, valid_public_text
from .recovery import commit_with_retry

BATCH_SECONDS = 0.1
BATCH_BYTES = 4096
BATCH_PARTS = 64
MAX_PENDING_BYTES = 256 * 1024
MAX_PENDING_PARTS = 1024


class Fragment(NamedTuple):
    n: int
    text: str
    size: int
    run_id: str
    restricted: bool = False


def split_text(text):
    if not valid_public_text(text, allow_blank=True):
        raise ValueError("Invalid answer text")
    raw = text.encode()
    offset = 0
    while offset < len(raw):
        end = min(offset + BATCH_BYTES, len(raw))
        while end < len(raw) and raw[end] & 0xC0 == 0x80:
            end -= 1
        yield raw[offset:end].decode(), end - offset
        offset = end


class UnconfirmedOutput(Exception):
    """Execution cannot be finalized without a confirmed answer prefix."""


class RunOutput:
    def __init__(self, store, sid, rid, boot_id, publish, preview, checks=None, *, access=None):
        self.access = access
        self.checks = checks
        self.revoked = False
        self.store = store
        self.sid = sid
        self.rid = rid
        self.boot_id = boot_id
        self.publish = publish
        self.preview = preview
        self.lock = asyncio.Lock()
        self.started = False
        self.preview_started = False
        self.queue_item_id = None
        self.closed = False
        self.number = 0
        self.pending = deque()
        self.pending_bytes = 0
        self.progress = asyncio.Event()
        self.batch = []
        self.batch_bytes = 0
        self.batches = asyncio.Queue()
        self.owner = asyncio.current_task()
        self.writer = asyncio.create_task(self.write())

    def check_access(self):
        if self.revoked:
            raise AgentStopped()

    @property
    def restricted(self):
        return self.access is not None and self.access.restricted

    async def review_delivery(self):
        if self.restricted:
            await self.access.recheck()

    async def _persist(self, rid, kind, payload, source):
        # Each retry may follow a long storage outage. Review outside the
        # transaction, then fence the commit against concurrent revocation.
        if payload.get("restricted_delivery"):
            await self.review_delivery()
        guarded = kind.startswith("tool.") or payload.get("restricted_delivery")
        return await self.store.append(rid, kind, payload, boot_id=self.boot_id, source_entry_id=source,
                                       check_active=self.check_access if guarded else None)

    async def append(self, kind, payload, source):
        if self.restricted:
            payload = dict(payload, restricted_delivery=True, requires_reuse=self.access.requires_reuse)
        row = await commit_with_retry(self._persist, self.rid, kind, payload, source)
        if row is None:
            raise AgentStopped()
        if self.checks:
            await self.checks.ready()
        if not self.revoked:
            self.publish(row)

    def revoke(self):
        self.revoked = True
        self.stop()

    def stop(self):
        self.closed = True
        self.progress.set()

    def abort(self):
        self.stop()
        self.writer.cancel()

    def replay_pending(self, enqueue):
        if self.revoked:
            return
        for fragment in self.pending:
            enqueue(fragment, fragment.size)

    async def wait_for_progress(self):
        if self.closed:
            raise AgentStopped()
        self.progress.clear()
        await self.progress.wait()
        await self.ready()

    async def ready(self):
        if self.checks:
            await self.checks.ready()
        if self.closed:
            raise AgentStopped()

    async def emit(self, kind, data):
        # The SDK may acknowledge an already committed claim while the worker
        # holds the input lock waiting for capacity. Do not block withdrawal.
        if kind == "queue.bound" and data["queue_item_id"] == self.queue_item_id:
            return
        async with self.lock:
            await self.ready()
            data = data.copy()
            entry = data.pop("_entry_id", None)
            if kind == "queue.bound":
                await self.store.bind(self.rid, **data)
                self.queue_item_id = data["queue_item_id"]
                return
            if kind == "answer.delta":
                if not self.started:
                    raise RuntimeError("Answer arrived before run.started")
                # Check the first protected answer after a model/tool boundary.
                # Subsequent fragments share the periodic latch and batch checks.
                if self.restricted and not self.preview_started:
                    await self.review_delivery()
                    self.preview_started = True
                await self.accept_text(data)
                return
            self.preview_started = False
            await self.drain()
            if kind == "reply.saved":
                await self.review_delivery()
                if data:
                    await commit_with_retry(self.store.stage_output, self.rid,
                                            data["reply_id"], data["value"], check_active=self.check_access)
                return
            if kind == "reply.bound":
                await self.store.bind(self.rid, **data)
            else:
                await self.append(kind, data, entry)
                if kind == "run.started":
                    self.started = True

    async def drain(self):
        self.seal()
        while self.pending:
            await self.wait_for_progress()

    async def open_confirmation(self, cid, **kwargs):
        async with self.lock:
            await self.ready()
            await self.drain()
            return await self.store.open_confirmation(self.rid, cid, **kwargs)

    async def accept_text(self, data):
        text = data.pop("text")
        for part, size in split_text(text):
            while len(self.pending) >= MAX_PENDING_PARTS or self.pending_bytes + size > MAX_PENDING_BYTES:
                await self.wait_for_progress()
            await self.ready()
            if self.batch and (data != self.block or self.batch_bytes + size > BATCH_BYTES):
                self.seal()
            if not self.batch:
                self.timer = asyncio.get_running_loop().call_later(BATCH_SECONDS, self.seal)
                self.block = data
            self.number += 1
            self.pending_bytes += size
            fragment = Fragment(self.number, part, size, self.rid, self.restricted)
            self.pending.append(fragment)
            self.preview(self.sid, fragment)
            self.batch.append(part)
            self.batch_bytes += size
            if len(self.batch) == BATCH_PARTS or self.batch_bytes == BATCH_BYTES:
                self.seal()

    def seal(self):
        if not self.batch:
            return
        self.timer.cancel()
        first = self.number - len(self.batch) + 1
        self.batches.put_nowait(dict(self.block, text="".join(self.batch), first=first, through=self.number))
        self.batch.clear()
        self.batch_bytes = 0

    async def write(self):
        try:
            while batch := await self.batches.get():
                await self.append("answer.delta", batch, f"text/{self.rid}/{batch['first']}")
                while self.pending and self.pending[0].n <= batch["through"]:
                    self.pending_bytes -= self.pending.popleft().size
                self.progress.set()
        except Exception as exc:
            if self.revoked and isinstance(exc, (AccessDenied, AccessUnavailable, AgentStopped)):
                # A denied batch has no deliverable suffix. Let execute() record
                # the authorization failure, not an ambiguous storage failure.
                return
            # Abort even if the executor is waiting for the model, outside emit().
            if not self.closed:
                self.stop()
                self.owner.cancel()
            raise UnconfirmedOutput() from exc

    async def close(self):
        self.stop()
        self.seal()
        self.batches.put_nowait(None)
        await self.writer
