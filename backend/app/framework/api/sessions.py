from fastapi import APIRouter, Request
from fastapi.responses import Response

from .schemas import public_run

api = APIRouter(prefix="/api")


@api.get("/sessions")
async def sessions(request: Request):
    return await request.app.state.runs.for_access(request.state.access).history.sessions()


@api.get("/sessions/{sid}")
async def session(request: Request, sid: str):
    view = await request.app.state.runs.for_access(request.state.access).history.session(sid)
    view["cursor"] = f"{sid}:{view['cursor']}"
    view["runs"] = [public_run(run) for run in view["runs"]]
    return view


@api.delete("/sessions/{sid}", status_code=204)
async def delete_session(request: Request, sid: str):
    await request.app.state.runs.for_access(request.state.access).delete(sid)
    return Response(status_code=204)
