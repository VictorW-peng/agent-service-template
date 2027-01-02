"""Serialize one run's input while a separate task commits its sealed batches."""
import asyncio
import json
from collections import deque
from typing import NamedTuple

from .contracts import ApprovedBatch, ApprovedProgress, thinking_identity
from .errors import AccessDenied, AccessUnavailable, AgentStopped, valid_public_text
from .recovery import commit_with_retry

BATCH_SECONDS = 0.1
BATCH_BYTES = 4096
BATCH_PARTS = 64
MAX_PENDING_BYTES = 256 * 1024
MAX_PENDING_PARTS = 1024


class Batch(NamedTuple):
    kind: str
    payload: dict
    source: str
    parts: int
    size: int
    thinking_through: int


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
        self.invalidated = False
        self.on_invalidate = None
        self.numbers = {}
        self.thinking_proofs = {}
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
        self.batches = asyncio.Queue(maxsize=MAX_PENDING_PARTS + 1)
        self.pending_parts = 0
        self.thinking_number = 0
        self.confirmed_thinking = 0
        self.suppressed_until = 0
        self.active_blocks = set()
        self.progress_sources = {}
        self.early_progress = {}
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
        if payload.get("restricted_delivery") or kind == "thinking.delta":
            await self.review_delivery()
        guarded = kind.startswith(("tool.", "thinking.")) or payload.get("restricted_delivery")
        return await self.store.append(rid, kind, payload, boot_id=self.boot_id, source_entry_id=source,
                                       check_active=self.check_thinking if kind.startswith("thinking.") else self.check_access if guarded else None)

    async def append(self, kind, payload, source):
        if self.restricted and kind != "thinking.delta":
            # Preserve the writer's approval marker while adding access metadata.
            payload_type = type(payload) if isinstance(payload, (ApprovedBatch, ApprovedProgress)) else dict
            payload = payload_type(payload, restricted_delivery=True, requires_reuse=self.access.requires_reuse)
        row = await commit_with_retry(self._persist, self.rid, kind, payload, source)
        if row is None:
            raise AgentStopped()
        if self.checks:
            await self.checks.ready()
        if not self.revoked:
            self.publish(row)

    def invalidate(self):
        if not self.invalidated and self.on_invalidate:
            self.on_invalidate()
        self.invalidated = True
        if self.batch and self.block[0] == "thinking.delta":
            self.timer.cancel()
            self.batch.clear()
            self.batch_bytes = 0
        self.stop()

    def check_thinking(self):
        self.check_access()
        if self.invalidated:
            raise AgentStopped()

    def revoke(self):
        self.revoked = True
        self.invalidate()

    def stop(self):
        self.closed = True
        self.progress.set()

    def abort(self):
        self.invalidate()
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
            if kind.startswith("thinking."):
                if not self.started:
                    raise RuntimeError("Thinking arrived before run.started")
                await self.accept_thinking(kind, data)
                return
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
                if "progress_text" in data and kind.startswith("tool."):
                    return
                await self.append(kind, data, entry)
                invocation = data.get("invocation_id")
                if invocation and kind == "tool.started" and data.get("result_source") == "sdk":
                    self.progress_sources[invocation] = (
                        {k: data[k] for k in ("invocation_id", "tool_call_id", "reply_id", "name", "source", "initiator")
                         if k in data}, set())
                    for text in self.early_progress.pop(invocation, {}):
                        await self._append_progress(invocation, text)
                elif invocation and kind == "tool.finished":
                    self.progress_sources.pop(invocation, None)
                    self.early_progress.pop(invocation, None)
                if kind == "run.started":
                    self.started = True

    async def drain(self):
        self.seal()
        while self.pending_parts:
            await self.wait_for_progress()

    async def open_confirmation(self, cid, **kwargs):
        async with self.lock:
            await self.ready()
            await self.drain()
            return await self.store.open_confirmation(self.rid, cid, **kwargs)

    async def reserve(self, kind, size):
        if size > MAX_PENDING_BYTES:
            raise ValueError("Oversized pending fragment")
        await self.ready()
        while self.pending_parts >= MAX_PENDING_PARTS or self.pending_bytes + size > MAX_PENDING_BYTES:
            self.seal()
            await self.wait_for_progress()
        # Answers share emit()'s first-frame review and the periodic latch.
        # Thinking still requires a fresh review for each reserved fragment.
        if kind != "answer.delta":
            await self.review_delivery()
        self.pending_parts += 1
        self.pending_bytes += size

    async def publish_progress(self, invocation, text):
        async with self.lock:
            await self.ready()
            if not valid_public_text(text) or len(text.encode()) > 1024:
                return
            if invocation not in self.progress_sources:
                # Parallel SDK workers can run before the bus delivers their own start.
                # Only dispatch-bound reporters reach here. Never publish before that start.
                early = self.early_progress.setdefault(invocation, {})
                if len(early) < 64:
                    early[text] = None
                return
            await self.drain()
            await self._append_progress(invocation, text)

    async def _append_progress(self, invocation, text):
        identity, seen = self.progress_sources[invocation]
        if len(seen) >= 64 or text in seen:
            return
        await self.ready()
        await self.append("tool.output", ApprovedProgress(identity, progress_text=text),
                          f"progress/{invocation}/{len(seen)}")
        seen.add(text)

    async def publish_thinking(self, reply_id, block_index, text, proof):
        """Private run-bound channel. Generic events cannot supply or claim a description."""
        async with self.lock:
            await self.ready()
            if self.invalidated or not self.started:
                raise AgentStopped()
            key = reply_id, block_index
            if self.access is not None and not self.access.allows_thinking(reply_id, proof):
                raise AgentStopped()
            if key in self.active_blocks and self.thinking_proofs.get(key) != proof:
                raise AgentStopped()
            if key not in self.numbers:
                self.thinking_proofs[key] = proof
                self.numbers[key] = 0
                self.active_blocks.add(key)
            if key not in self.active_blocks:
                raise AgentStopped()
            await self.accept_text(dict(reply_id=reply_id, block_index=block_index, text=text, proof=proof), "thinking.delta")

    async def accept_thinking(self, kind, data):
        key = thinking_identity(data)
        if key is None:
            return
        block = dict(reply_id=key[0], block_index=key[1])
        if kind == "thinking.started" and key not in self.active_blocks:
            self.active_blocks.add(key)
            if data.get("kind") == "outline":
                block["kind"] = "outline"
        elif kind == "thinking.finished" and key in self.active_blocks:
            self.active_blocks.remove(key)
            self.thinking_proofs.pop(key, None)
            duration = data.get("duration_ms")
            if type(duration) is int and 0 < duration < 2**53:
                block["duration_ms"] = duration
        else:
            return
        self.seal()
        size = len(json.dumps(block, ensure_ascii=False).encode())
        await self.reserve(kind, size)
        self.thinking_number += 1
        code = "s" if kind == "thinking.started" else "f"
        source = f"think/{self.rid}/{code}/{self.thinking_number}"
        self.batches.put_nowait(Batch(kind, block, source, 1, size, self.thinking_number))

    async def accept_text(self, data, kind="answer.delta"):
        text = data.pop("text")
        for part, size in split_text(text):
            await self.reserve(kind, size)
            if self.batch and ((kind, data) != self.block or self.batch_bytes + size > BATCH_BYTES):
                self.seal()
            if not self.batch:
                self.timer = asyncio.get_running_loop().call_later(BATCH_SECONDS, self.seal)
                self.block = kind, data
            if kind == "answer.delta":
                self.number += 1
                if self.confirmed_thinking < self.thinking_number or self.suppressed_until:
                    # Only previewable fragments enter the reconnect buffer.
                    self.suppressed_until = self.number
                else:
                    fragment = Fragment(self.number, part, size, self.rid, self.restricted)
                    self.pending.append(fragment)
                    self.preview(self.sid, fragment)
            else:
                self.thinking_number += 1
            self.batch.append(part)
            self.batch_bytes += size
            if (len(self.batch) == BATCH_PARTS or self.batch_bytes == BATCH_BYTES
                    or kind == "thinking.delta" and not self.numbers[data["reply_id"], data["block_index"]]):
                self.seal()

    def seal(self):
        if not self.batch:
            return
        self.timer.cancel()
        kind, data = self.block
        count = len(self.batch)
        text = "".join(self.batch)
        if kind == "answer.delta":
            first = self.number - count + 1
            source = f"text/{self.rid}/{first}"
            payload = dict(data, text=text, first=first, through=self.number)
        else:
            key = data["reply_id"], data["block_index"]
            self.numbers[key] += 1
            n = self.numbers[key]
            source = f"think/{self.rid}/d/{self.thinking_number - count + 1}"
            payload = ApprovedBatch(data, text=text, n=n)
        self.batches.put_nowait(Batch(kind, payload, source, count, self.batch_bytes, self.thinking_number))
        self.batch.clear()
        self.batch_bytes = 0

    async def write(self):
        try:
            while item := await self.batches.get():
                if (self.invalidated or self.revoked) and item.kind.startswith("thinking."):
                    continue
                try:
                    await self.append(item.kind, item.payload, item.source)
                except AgentStopped:
                    if (self.invalidated or self.revoked) and item.kind.startswith("thinking."):
                        continue
                    raise
                if item.kind == "answer.delta":
                    through = item.payload["through"]
                    while self.pending and self.pending[0].n <= through:
                        self.pending.popleft()
                    if through >= self.suppressed_until:
                        self.suppressed_until = 0
                else:
                    self.confirmed_thinking = item.thinking_through
                self.pending_parts -= item.parts
                self.pending_bytes -= item.size
                self.progress.set()
        except Exception as exc:
            if self.revoked and isinstance(exc, (AccessDenied, AccessUnavailable, AgentStopped)):
                # A denied batch has no deliverable suffix. Let execute() record
                # the authorization failure, not an ambiguous storage failure.
                return
            # Abort even if the executor is waiting for the model, outside emit().
            cancel_owner = not self.closed
            self.invalidate()
            if cancel_owner:
                self.owner.cancel()
            raise UnconfirmedOutput() from exc

    async def close(self):
        self.stop()
        self.seal()
        self.batches.put_nowait(None)
        await self.writer
