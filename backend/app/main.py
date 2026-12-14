import json
import os
from contextlib import aclosing, asynccontextmanager
from typing import Annotated

from fastapi import APIRouter, FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse
from pydantic import BaseModel, ConfigDict, StringConstraints, TypeAdapter, field_validator
from sqlalchemy.exc import SQLAlchemyError

from .agent import open_agent_service
from .bootstrap import application as default_business, validate_business
from .db.startup import postgres_database
from .extensions import BusinessApp
from .runs import Runs, public_run
from .settings import PROJECT, TEMPLATE_VERSION, missing_settings
from .site import AgentSite
from .store import Busy, DatabaseUnavailable, Missing, Store
from .tools.catalog import open_catalog


class RunRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    input: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=16000)]
    session_id: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)] | None = None

    @field_validator("session_id")
    @classmethod
    def non_null(cls, value):
        if value is None:
            raise ValueError("session_id must be a non-empty string when supplied")
        return value


api = APIRouter(prefix="/api")


@api.get("/health")
async def health(request: Request):
    return {"status": "ok", "app": PROJECT["name"], "version": PROJECT["version"],
            "model_configured": not request.app.state.missing, "template_version": TEMPLATE_VERSION}


@api.get("/app")
async def application(request: Request):
    state = request.app.state
    return {**state.branding, "tools": await state.catalog.public_tools()}


def require_model(request):
    if missing := request.app.state.missing:
        raise HTTPException(503, "后端缺少模型配置：" + "、".join(missing))


@api.post("/runs", status_code=202)
async def create_run(request: Request, body: RunRequest):
    require_model(request)
    runs = request.app.state.runs
    return await runs.admit(runs.store.accept(body.input, body.session_id))


@api.get("/runs/{rid}")
async def read_run(request: Request, rid: str):
    return public_run(await request.app.state.runs.store.run(rid))


@api.post("/runs/{rid}/retry", status_code=202)
async def retry_run(request: Request, rid: str):
    require_model(request)
    runs = request.app.state.runs
    return await runs.admit(runs.store.retry(rid))


@api.post("/runs/{rid}/stop")
async def stop_run(request: Request, rid: str):
    status = await request.app.state.runs.stop(rid)
    return JSONResponse({"run_id": rid, "status": status}, status_code=202 if status == "stopping" else 200)


@api.get("/sessions")
async def sessions(request: Request):
    return await request.app.state.runs.store.sessions()


@api.get("/sessions/{sid}")
async def session(request: Request, sid: str):
    view = await request.app.state.runs.store.session(sid)
    view["cursor"] = f"{sid}:{view['cursor']}"
    view["runs"] = [public_run(run) for run in view["runs"]]
    return view


@api.delete("/sessions/{sid}", status_code=204)
async def delete_session(request: Request, sid: str):
    runs = request.app.state.runs
    await runs.store.delete(sid)
    runs.notify(sid)
    await runs.purge(sid)
    return Response(status_code=204)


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
    revision = await runs.store.revision(sid)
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


def create_app(*, business: BusinessApp = default_business, database=None, catalog_factory=None):
    validate_business(business)

    @asynccontextmanager
    async def lifespan(app):
        app.state.missing = missing_settings()
        branding = business.branding
        suggestions = os.getenv("AGENT_SUGGESTIONS")
        app.state.branding = {
            "name": os.getenv("AGENT_DISPLAY_NAME") or branding.name or PROJECT["name"],
            "welcome": os.getenv("AGENT_WELCOME", branding.welcome),
            "suggestions": (TypeAdapter(list[str]).validate_json(suggestions, strict=True)
                            if suggestions is not None else branding.suggestions),
        }
        tools = catalog_factory() if catalog_factory else open_catalog(local_tools=business.local_tools)
        db = database() if database else postgres_database(business.database)
        async with db as (engine, url), tools as catalog:
            app.state.catalog = catalog
            async with open_agent_service(engine, url, catalog, business) as service:
                store = Store(engine, service.agent_id, read_replies=service.read_replies, title=service.title)
                runs = app.state.runs = Runs(store, service)
                await runs.restore()
                try:
                    yield
                finally:
                    await runs.close()

    app = FastAPI(title=PROJECT["name"], version=PROJECT["version"], lifespan=lifespan)

    @app.exception_handler(Missing)
    async def not_found(request, error):
        return JSONResponse({"detail": "会话或运行不存在。"}, status_code=404)

    @app.exception_handler(Busy)
    async def busy(request, error):
        return JSONResponse({"detail": "会话已有活动运行。", "active_run_id": error.active_run_id}, status_code=409)

    @app.exception_handler(DatabaseUnavailable)
    @app.exception_handler(SQLAlchemyError)
    async def unavailable(request, error):
        return JSONResponse({"detail": "数据库暂时不可用。"}, status_code=503)

    app.include_router(api)
    if business.router is not None:
        app.include_router(business.router, prefix="/api/business")
    if site := os.getenv("AGENT_SITE"):
        app.mount("/", AgentSite(directory=site, html=True))
    return app


app = create_app()
