import os

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from starlette.responses import PlainTextResponse
from starlette.routing import Route

from ..config import settings
from ..mcp_service import MCPSecurityMiddleware
from . import events, knowledge, runs, sessions
from .access import RequestAccess
from .errors import register_errors


class _MCPDispatchASGI:
    """Exact-path ASGI dispatcher forwarding /mcp to the active MCPServiceHandle."""

    async def __call__(self, scope, receive, send):
        app_obj = scope.get("app")
        state = getattr(app_obj, "state", None)
        mcp_service = getattr(state, "mcp_service", None)
        if mcp_service is None:
            response = PlainTextResponse("MCP service unavailable", status_code=503)
            await response(scope, receive, send)
            return
        await mcp_service.asgi_app(scope, receive, send)


def build_app(*, name, version, template_version, lifespan, business, output_types=(), output_type_names=(),
              api_prefix: str = "/api", mcp_enabled: bool = False):
    app = FastAPI(title=name, version=version, lifespan=lifespan)
    app.add_middleware(RequestAccess, api_prefix=api_prefix)
    if mcp_enabled:
        app.add_middleware(MCPSecurityMiddleware)
    public_output_types = tuple(dict(item) for item in output_types)

    @app.get(f"{api_prefix}/health")
    async def health(request: Request):
        state = request.app.state
        resources = getattr(state, "resources", None)
        statuses = resources.statuses() if resources is not None else {}
        shutting_down = bool(getattr(state, "shutting_down", False))
        mcp_service = getattr(state, "mcp_service", None)
        mcp_enabled_state = bool(getattr(state, "mcp_service_enabled", mcp_enabled))
        if mcp_service is not None:
            mcp_health = mcp_service.health_status()
        else:
            mcp_health = {
                "enabled": mcp_enabled_state,
                "ready": False,
                "nacos_status": "disabled",
            }
        mcp_ready = (not mcp_enabled_state) or bool(mcp_health["ready"])
        ready = (not shutting_down) and (resources.ready() if resources is not None else True) and mcp_ready
        payload = {
            "status": "ok" if ready else "unavailable",
            "app": name,
            "version": version,
            "model_configured": not state.missing,
            "template_version": template_version,
            "resources": statuses,
            "mcp_service": mcp_health,
        }
        headers = {}
        if settings.APP_ENV in {"local", "test"}:
            headers = {"X-App-Project": os.environ["PROJECT_ID"], "X-App-Env": settings.APP_ENV,
                       "X-App-Service": "agent"}
        return JSONResponse(payload, status_code=200 if ready else 503, headers=headers)

    @app.get(f"{api_prefix}/app")
    async def application(request: Request):
        state = request.app.state
        return {**state.branding, "viewer_key": request.state.viewer_key, "model_configured": not state.missing,
                "tools": await state.public_tools(),
                "output_types": [dict(item) for item in public_output_types]}

    register_errors(app)
    runs.register_runs(app, business.context, output_type_names, prefix=api_prefix)
    for router in (runs.api, sessions.api, events.api, knowledge.api):
        app.include_router(router, prefix=api_prefix)
    if business.router is not None:
        app.include_router(business.router, prefix=f"{api_prefix}/business")
    if mcp_enabled:
        app.router.routes.append(
            Route("/mcp", endpoint=_MCPDispatchASGI(), methods=["GET", "POST", "DELETE"], include_in_schema=False)
        )
    return app
