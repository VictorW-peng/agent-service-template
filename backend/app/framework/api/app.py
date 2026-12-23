from fastapi import FastAPI, Request

from . import events, knowledge, runs, sessions
from .access import RequestAccess
from .errors import register_errors


def build_app(*, name, version, template_version, lifespan, business, output_types=(), output_type_names=(),
              api_prefix: str = "/api"):
    app = FastAPI(title=name, version=version, lifespan=lifespan)
    app.add_middleware(RequestAccess, api_prefix=api_prefix)
    public_output_types = tuple(dict(item) for item in output_types)

    @app.get(f"{api_prefix}/health")
    async def health(request: Request):
        return {"status": "ok", "app": name, "version": version,
                "model_configured": not request.app.state.missing, "template_version": template_version}

    @app.get(f"{api_prefix}/app")
    async def application(request: Request):
        state = request.app.state
        return {**state.branding, "viewer_key": request.state.viewer_key, "tools": await state.public_tools(),
                "output_types": [dict(item) for item in public_output_types]}

    register_errors(app)
    runs.register_runs(app, business.context, output_type_names, prefix=api_prefix)
    for router in (runs.api, sessions.api, events.api, knowledge.api):
        app.include_router(router, prefix=api_prefix)
    if business.router is not None:
        app.include_router(business.router, prefix=f"{api_prefix}/business")
    return app
