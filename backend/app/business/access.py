"""Bind the current application's login to an Agent runtime, never to a client-supplied ID."""
import re
from dataclasses import dataclass
from typing import Protocol

from fastapi import HTTPException, Request

from app.extensions import AccessPolicy, AccessTarget, Login, Permit, Principal
from .foundation_client import TOOLING_SCOPE


_SOURCE = ("local", "app.business.tooling", "list_in_use_tooling")


class AccessClient(Protocol):
    @property
    def cookie_name(self) -> str: ...

    async def resolve(self, method: str, credentials: dict[str, str]) -> tuple[str, str]: ...

    async def decide(self, *, user_id: str, session_ref: str, target: dict) -> None: ...


@dataclass(frozen=True, kw_only=True)
class _ApplicationLogin(Login):
    runtime_id: str


class _ApplicationAccess(AccessPolicy):
    """Inbound MCP delegation has no application session. Exposed tools must supply authorize."""

    requires_session_ref = True


def _credentials(request: Request, cookie_name: str) -> dict[str, str] | None:
    # Request.cookies collapses duplicates. Select only the deployed application's cookie.
    cookies = []
    for line in request.headers.getlist("cookie"):
        for part in line.split(";"):
            name, _, value = part.strip().partition("=")
            if name.strip() == cookie_name:
                cookies.append(value)
    auth = request.headers.getlist("authorization")
    markers = request.headers.getlist("x-app-client")
    origins = request.headers.getlist("origin")
    if (len(cookies) > 1 or len(auth) > 1 or len(markers) > 1
            or auth and (cookies or markers or "," in auth[0])):
        raise HTTPException(400, "invalid_request")
    if len(origins) > 1:
        raise HTTPException(403, "origin_denied")
    if auth:
        if not re.fullmatch(r"Bearer [A-Za-z0-9._~-]+", auth[0]):
            return None
        headers = {"Authorization": auth[0]}
    elif cookies:
        if request.method in ("POST", "PUT", "PATCH", "DELETE") and (
                markers != ["browser"] or not origins or origins[0] in ("", "null")):
            raise HTTPException(403, "origin_denied")
        if not re.fullmatch(r"[A-Za-z0-9._~-]+", cookies[0]):
            return None
        headers = {"Cookie": f"{cookie_name}={cookies[0]}"}
        if markers:
            headers["X-App-Client"] = markers[0]
    else:
        return None
    if origins:
        headers["Origin"] = origins[0]
    return headers


def _target(target: AccessTarget) -> dict | None:
    if target.context is not None:
        return None
    if target.kind in ("app", "agent"):
        if target == AccessTarget(app_id=target.app_id, kind=target.kind):
            return {"kind": target.kind}
        return None
    if target.initiator != "model" or not target.run_id:
        return None
    if (target.kind == "tool" and target.source == _SOURCE and target.arguments == {}
            and target.scope_ref is None and target.origin_run_id is None):
        return {"kind": "tool", "source": _SOURCE, "initiator": "model", "arguments": {}, "run_id": target.run_id}
    if (target.kind == "reuse" and target.source == ("tool", *_SOURCE) and target.arguments is None
            and target.scope_ref == TOOLING_SCOPE and target.origin_run_id):
        return {"kind": "reuse", "source": target.source, "initiator": "model", "scope_ref": TOOLING_SCOPE,
                "run_id": target.run_id, "origin_run_id": target.origin_run_id}
    return None


def build_access(client: AccessClient) -> AccessPolicy:
    async def resolve(request: Request) -> Login | None:
        credentials = _credentials(request, client.cookie_name)
        if not credentials:
            return None
        try:
            user_id, ref = await client.resolve(request.method, credentials)
        except PermissionError:
            return None
        return _ApplicationLogin(principal=Principal(user_id=user_id), session_ref=ref,
                                 runtime_id=request.app.state.app_id)

    async def decide(login: Login, target: AccessTarget) -> Permit | None:
        if not isinstance(login, _ApplicationLogin) or login.runtime_id != target.app_id or not login.session_ref:
            return None
        payload = _target(target)
        if payload is None:
            return None
        try:
            await client.decide(user_id=login.principal.user_id, session_ref=login.session_ref, target=payload)
        except PermissionError:
            return None
        if target.kind == "tool":
            return Permit(scope_ref=TOOLING_SCOPE, delegation=login.session_ref)
        return Permit()

    return _ApplicationAccess(resolve=resolve, decide=decide)
