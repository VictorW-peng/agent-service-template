from fastapi import APIRouter, Depends, FastAPI, Request

from . import events, runs, sessions
from .access import require_agent, require_app
from .errors import register_errors
from .site import AgentSite


def build_app(*, name, version, template_version, lifespan, business, site, output_types=(), output_type_names=()):
    app = FastAPI(title=name, version=version, lifespan=lifespan)
    public_output_types = tuple(dict(item) for item in output_types)

    @app.get("/api/health")
    async def health(request: Request):
        return {"status": "ok", "app": name, "version": version,
                "model_configured": not request.app.state.missing, "template_version": template_version}

    assistant = APIRouter(dependencies=[Depends(require_agent)])

    @assistant.get("/api/app")
    async def application(request: Request):
        state = request.app.state
        return {**state.branding, "tools": await state.public_tools(),
                "output_types": [dict(item) for item in public_output_types]}

    register_errors(app)
    runs.register_runs(assistant, business.context, output_type_names)
    for router in (runs.api, sessions.api, events.api):
        assistant.include_router(router)
    app.include_router(assistant)
    if business.router is not None:
        app.include_router(business.router, prefix="/api/business", dependencies=[Depends(require_app)])
    if site:
        app.mount("/", AgentSite(directory=site, html=True))
    return app
