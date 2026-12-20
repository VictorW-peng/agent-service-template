import json
from contextlib import aclosing
from typing import Literal

from fastapi import APIRouter, Request
from fastapi.responses import StreamingResponse

api = APIRouter(prefix="/api")


class EventStream(StreamingResponse):
    async def stream_response(self, send):
        # A broken socket can abort send() while the generator is suspended
        # at yield. Release its subscription before returning to the server.
        async with aclosing(self.body_iterator):
            await super().stream_response(send)


PUBLIC_FIELDS = {
    "run.accepted": ("input",),
    "run.stopping": ("status",),
    "run.ended": ("status", "error"),
    "answer.delta": ("text",),
}
LIVE_FIELDS = {
    "run.accepted": ("base_run_id", "retry_of_run_id", "original_run_id"),
    "stream.ready": ("cursor", "active_run_id", "through"),
    "answer.preview": ("n", "text"),
    "answer.delta": ("first", "through"),
}
TOOL_FIELDS = ("invocation_id", "initiator", "reply_id", "tool_call_id", "name", "source", "status", "output",
               "output_status", "text")


def encode_event(event, *, live=False):
    kind = event["type"]
    fields = TOOL_FIELDS if kind.startswith("tool.") else PUBLIC_FIELDS.get(kind, ())
    if live:
        fields += LIVE_FIELDS.get(kind, ())
    data = {k: event[k] for k in ("type", "session_id", "run_id", *fields) if k in event}
    identity = "" if kind in {"stream.ready", "answer.preview"} else f"id: {event['session_id']}:{event['seq']}\n"
    return f"{identity}event: {kind}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


@api.get("/sessions/{sid}/events")
async def events(request: Request, sid: str, after: str | None = None, live: Literal["0", "1"] = "0"):
    runs = request.app.state.runs.for_access(request.state.access)
    await runs.revision(sid)
    cursor = request.headers.get("Last-Event-ID", after)
    seq = 0
    if cursor is not None:
        owner, _, value = cursor.rpartition(":")
        seq = int(value) if owner == sid and value.isascii() and value.isdigit() and len(value) <= 19 else -1

    async def stream():
        async with aclosing(runs.subscribe(sid, seq, live=live == "1")) as changes:
            async for row in changes:
                yield encode_event(row, live=live == "1") if row is not None else ": heartbeat\n\n"

    return EventStream(stream(), media_type="text/event-stream",
                       headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})
