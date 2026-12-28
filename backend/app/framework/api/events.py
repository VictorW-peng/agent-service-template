import asyncio
import json
from contextlib import aclosing
from typing import Literal

from fastapi import APIRouter, Request
from fastapi.responses import StreamingResponse

from ..runtime.content import public_description, public_progress
from .local_preview import preview_page
from .schemas import public_confirmation

api = APIRouter()


class EventStream(StreamingResponse):
    sending = False
    revoked = False

    def interrupt(self):
        self.revoked = True
        if self.sending:
            self.deadline.reschedule(0)

    async def stream_response(self, send):
        async def guarded(message):
            # Once revoked, only attempt the final control frame if it can
            # be handed to the socket immediately. Never wait for capacity.
            self.sending = True
            if self.revoked:
                self.deadline.reschedule(0)
            try:
                await send(message)
            finally:
                self.sending = False
                if self.revoked and not self.deadline.expired():
                    self.deadline.reschedule(None)

        # A broken socket can abort send() while the generator is suspended
        # at yield. Release its subscription before returning to the server.
        async with aclosing(self.body_iterator):
            try:
                async with asyncio.timeout(None) as self.deadline:
                    await super().stream_response(guarded)
            except TimeoutError:
                if not self.deadline.expired():
                    raise


PUBLIC_FIELDS = {
    "confirmation.requested": ("confirmation",),
    "confirmation.resolved": ("confirmation",),
    "run.accepted": ("input",),
    "run.stopping": ("status",),
    "run.ended": ("status", "error"),
    "answer.delta": ("text",),
    "thinking.started": ("reply_id", "block_index", "kind"),
    "thinking.delta": ("reply_id", "block_index", "text"),
    "thinking.finished": ("reply_id", "block_index", "duration_ms"),
}
LIVE_FIELDS = {
    "run.accepted": ("base_run_id", "retry_of_run_id", "original_run_id"),
    "stream.ready": ("cursor", "active_run_id", "through"),
    "answer.preview": ("n", "text"),
    "thinking.preview": ("reply_id", "block_index", "n", "text", "truncated"),
    "answer.delta": ("first", "through"),
}
TOOL_FIELDS = ("invocation_id", "initiator", "reply_id", "tool_call_id", "name", "source", "status", "output",
               "output_status", "text")


def encode_event(event, *, live=False):
    kind = event["type"]
    if kind == "access.closed":
        return f"event: access.closed\ndata: {json.dumps({'code': event['code']})}\n\n"
    fields = TOOL_FIELDS if kind.startswith("tool.") else PUBLIC_FIELDS.get(kind, ())
    if live:
        fields += LIVE_FIELDS.get(kind, ())
    data = {k: event[k] for k in ("type", "session_id", "run_id", *fields) if k in event}
    if kind == "thinking.delta":
        data["text"] = public_description(event)
    if kind == "tool.output" and (progress := public_progress(event)):
        data["progress_text"] = progress
    if "confirmation" in data:
        data["confirmation"] = public_confirmation(data["confirmation"], resolved=kind == "confirmation.resolved")
    identity = "" if kind in {"stream.ready", "answer.preview", "thinking.preview"} else f"id: {event['session_id']}:{event['seq']}\n"
    return f"{identity}event: {kind}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


@api.get("/sessions/{sid}/events")
async def events(request: Request, sid: str, after: str | None = None, live: Literal["0", "1"] = "0"):
    runs = request.app.state.runs.for_access(request.state.access)
    await runs.revision(sid)
    if live == "1" and (page := preview_page(request)):
        runs.events.page = page
    cursor = request.headers.get("Last-Event-ID", after)
    seq = 0
    if cursor is not None:
        owner, _, value = cursor.rpartition(":")
        seq = int(value) if owner == sid and value.isascii() and value.isdigit() and len(value) <= 19 else -1

    async def stream():
        async with aclosing(runs.subscribe(sid, seq, live=live == "1", interrupt=response.interrupt)) as changes:
            async for row in changes:
                yield encode_event(row, live=live == "1") if row is not None else ": heartbeat\n\n"

    response = EventStream(stream(), media_type="text/event-stream",
                           headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})
    return response
