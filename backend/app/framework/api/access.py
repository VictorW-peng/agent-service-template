"""Resolve the login once, before the protected route reads any resource."""
import hmac
import logging
import secrets

from fastapi import HTTPException, Request
from starlette.datastructures import MutableHeaders
from starlette.routing import get_route_path

from ..runtime.access import Access, access_timeout
from ..runtime.contracts import AccessTarget, Login, Owner, Principal, canonical_json
from ..runtime.errors import AccessDenied, AccessUnavailable, valid_public_text
from .errors import InvalidLoginRequest, OriginDenied, Unauthenticated, ViewerChanged, access_failure

log = logging.getLogger(__name__)
_VIEWER_SECRET = secrets.token_bytes(32)


def _under(path: str, prefix: str) -> bool:
    return path == prefix or path.startswith(prefix + "/")


class RequestAccess:
    """Authenticate before body parsing and disallow caching, including for raw Starlette routes."""

    def __init__(self, app, *, api_prefix: str = "/api"):
        self.app = app
        self.api_prefix = api_prefix
        self.business_prefix = api_prefix + "/business"

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        path = get_route_path(scope)
        if path == self.api_prefix + "/health" or not _under(path, self.api_prefix):
            return await self.app(scope, receive, send)

        async def send_private(message):
            if message["type"] == "http.response.start":
                MutableHeaders(scope=message)["Cache-Control"] = "no-store"
            await send(message)

        request = Request(scope)
        try:
            try:
                if _under(path, self.business_prefix):
                    await _admit(request, assistant=False)
                else:
                    await require_agent(request)
            except (InvalidLoginRequest, OriginDenied, Unauthenticated, ViewerChanged,
                    AccessDenied, AccessUnavailable) as error:
                response = access_failure(error)
                return await response(scope, receive, send_private)
            await self.app(scope, receive, send_private)
        finally:
            state = scope.get("state", {})
            state.pop("access", None)
            state.pop("access_deadline", None)
            state.pop("viewer_key", None)


async def resolve(request: Request) -> Access:
    state = request.app.state
    policy = state.access_policy
    timeouts = state.timeouts
    if state.auth_mode == "development":
        return Access.development(state.app_id, decide=policy.decide if policy else None,
                                  read_knowledge=policy.knowledge_scope if policy else None,
                                  timeout=timeouts.access, recheck_seconds=timeouts.access_recheck)
    try:
        login = await policy.resolve(request)
    except HTTPException as exc:
        # Accept only the two public input errors. Never forward resolver details or headers.
        if exc.status_code == 400 and exc.detail == "invalid_request":
            raise InvalidLoginRequest from None
        if exc.status_code == 403 and exc.detail == "origin_denied":
            raise OriginDenied from None
        raise AccessUnavailable from None
    except PermissionError:
        login = None
    except Exception:
        raise AccessUnavailable from None
    if login is None:
        raise Unauthenticated
    if not isinstance(login, Login) or not isinstance(login.principal, Principal):
        raise AccessUnavailable
    user_id = login.principal.user_id
    if (not valid_public_text(user_id) or user_id != user_id.strip() or len(user_id) > 255
            or (login.session_ref is not None and not valid_public_text(login.session_ref))):
        raise AccessUnavailable
    return Access(owner=Owner(app_id=state.app_id, kind="user", user_id=user_id),
                  login=login, decide=policy.decide, read_knowledge=policy.knowledge_scope, timeout=timeouts.access,
                  recheck_seconds=timeouts.access_recheck)


async def _admit(request: Request, *, assistant: bool):
    stage = "resolve"
    try:
        async with access_timeout(request.app.state.timeouts.access) as deadline:
            access = await resolve(request)
            stage = "admit"
            if assistant:
                await access.admit()
            else:
                await access.require(AccessTarget(app_id=access.owner.app_id, kind="app"))
    except AccessDenied:
        request.app.state.runs.deny_login(access, AccessDenied)
        raise
    except Unauthenticated:
        log.warning("access stage=resolve result=unauthenticated")
        raise
    except AccessUnavailable:
        if stage == "resolve":
            log.warning("access stage=resolve result=access_unavailable")
        else:
            request.app.state.runs.deny_login(access, AccessUnavailable)
        raise
    except TimeoutError:
        if stage == "admit":
            request.app.state.runs.deny_login(access, AccessUnavailable)
        log.warning("access stage=%s result=access_unavailable", stage)
        raise AccessUnavailable from None
    request.state.access = access
    request.state.access_deadline = deadline


async def require_agent(request: Request):
    await _admit(request, assistant=True)
    access = request.state.access
    owner = access.owner
    identity = canonical_json([owner.app_id, owner.kind, owner.user_id, access.login.session_ref])
    key = hmac.digest(_VIEWER_SECRET, identity.encode(), "sha256").hex()
    request.state.viewer_key = key
    markers = request.headers.getlist("X-Chat-Viewer")
    if markers and markers != [key]:
        raise ViewerChanged
