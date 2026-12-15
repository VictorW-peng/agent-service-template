import json
from contextlib import aclosing

from fastapi import APIRouter, Request
from fastapi.responses import StreamingResponse

api = APIRouter(prefix="/api")


def encode_event(event):
    event = event.copy()
    seq = event.pop("seq")
    if not event["type"].startswith("tool."):
        event.pop("reply_id", None)
    for internal in ("block_index", "error_code"):
        event.pop(internal, None)
    return (f"id: {event['session_id']}:{seq}\nevent: {event['type']}\n"
            f"data: {json.dumps(event, ensure_ascii=False)}\n\n")


@api.get("/sessions/{sid}/events")
async def events(request: Request, sid: str, after: str | None = None):
    runs = request.app.state.runs
    revision = await runs.revision(sid)
    cursor = request.headers.get("Last-Event-ID", after)
    seq = 0
    if cursor is not None:
        owner, _, value = cursor.rpartition(":")
        seq = int(value) if owner == sid and value.isascii() and value.isdigit() and len(value) <= 19 else -1

    async def stream():
        if not 0 <= seq <= revision:
            yield encode_event({"session_id": sid, "type": "reset", "seq": revision})
            return
        async with aclosing(runs.subscribe(sid, seq)) as changes:
            async for row in changes:
                yield encode_event(row) if row is not None else ": heartbeat\n\n"

    return StreamingResponse(stream(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})
