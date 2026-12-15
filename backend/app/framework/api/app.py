from fastapi import FastAPI, Request

from . import events, runs, sessions
from .errors import register_errors
from .site import AgentSite


def build_app(*, name, version, template_version, lifespan, business, site):
    app = FastAPI(title=name, version=version, lifespan=lifespan)

    @app.get("/api/health")
    async def health(request: Request):
        return {"status": "ok", "app": name, "version": version,
                "model_configured": not request.app.state.missing, "template_version": template_version}

    @app.get("/api/app")
    async def application(request: Request):
        state = request.app.state
        return {**state.branding, "tools": await state.catalog.public_tools()}

    register_errors(app)
    runs.register_runs(app, business.context)
    for router in (runs.api, sessions.api, events.api):
        app.include_router(router)
    if business.router is not None:
        app.include_router(business.router, prefix="/api/business")
    if site:
        app.mount("/", AgentSite(directory=site, html=True))
    return app
