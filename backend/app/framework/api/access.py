"""Resolve the login once, before the protected route reads any resource."""
import asyncio
import logging

from fastapi import Request

from ..runtime.access import Access
from ..runtime.contracts import AccessTarget, Login, Owner, Principal
from ..runtime.errors import AccessUnavailable, valid_public_text

log = logging.getLogger(__name__)


class Unauthenticated(Exception):
    pass


async def resolve(request: Request) -> Access:
    state = request.app.state
    policy = state.access_policy
    timeouts = state.timeouts
    if state.auth_mode == "development":
        return Access.development(state.app_id, decide=policy.decide if policy else None,
                                  timeout=timeouts.access, recheck_seconds=timeouts.access_recheck)
    try:
        login = await policy.resolve(request)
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
                  login=login, decide=policy.decide, timeout=timeouts.access,
                  recheck_seconds=timeouts.access_recheck)


async def _admit(request: Request, *, assistant: bool):
    try:
        async with asyncio.timeout(request.app.state.timeouts.access):
            access = await resolve(request)
            if assistant:
                await access.admit()
            else:
                await access.require(AccessTarget(app_id=access.owner.app_id, kind="app"))
    except TimeoutError:
        raise AccessUnavailable from None
    request.state.access = access


async def require_app(request: Request):
    await _admit(request, assistant=False)


async def require_agent(request: Request):
    await _admit(request, assistant=True)
