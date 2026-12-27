"""In-process equivalent of the three trusted application access v1 operations."""
import re

from fastapi import HTTPException
from starlette.datastructures import Headers

from ..foundation_client import TOOLING_SCOPE
from . import ledger
from .service import AGENT, QUERY, Access, Denied, rejected, remaining, require, transaction

SOURCE = ("local", "app.business.tooling", "list_in_use_tooling")


def _correlation(value, reference):
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9._:-]{1,128}", value) or reference in value:
        raise Denied(403)
    return value


def _decide(user, target, access, reference):
    if target == {"kind": "app"}:
        return
    require(user, AGENT)
    if target == {"kind": "agent"}:
        return
    require(user, QUERY)
    if not isinstance(target, dict):
        raise Denied(403)
    run = access.run_id = _correlation(target.get("run_id"), reference)
    source = target.get("source")
    if isinstance(source, list):
        target = {**target, "source": tuple(source)}
    if target == dict(kind="tool", source=SOURCE, initiator="model", arguments={}, run_id=run):
        return
    origin = _correlation(target.get("origin_run_id"), reference)
    if target != dict(kind="reuse", source=("tool", *SOURCE), initiator="model",
                      scope_ref=TOOLING_SCOPE, run_id=run, origin_run_id=origin):
        raise Denied(403)


class LocalClient:
    def __init__(self, settings, begin):
        self.settings = settings
        self.cookie_name = settings.cookie_name
        self.begin = begin

    async def _check(self, access, operation):
        try:
            return await transaction(self.begin, operation)
        except Denied as exc:
            if await rejected(self.begin, access, exc.status):
                if access.action == "agent:resolve" and exc.status in (400, 403):
                    raise HTTPException(exc.status, "invalid_request" if exc.status == 400 else "origin_denied") from None
                raise PermissionError("Application access denied") from None
        except Exception:
            await rejected(self.begin, access, 500)
        raise RuntimeError("Application unavailable") from None

    async def resolve(self, method: str, credentials: dict[str, str]) -> tuple[str, str]:
        access = Access(self.settings, "agent:resolve")

        def read(conn):
            if method not in ("GET", "POST", "PUT", "PATCH", "DELETE", "HEAD"):
                raise Denied(400)
            access.credentials(method, Headers(credentials))
            row = access.lookup(conn)
            access.record(conn)
            remaining(row.expires_at)
            return str(row.id), row.session_ref

        return await self._check(access, read)

    async def decide(self, *, user_id: str, session_ref: str, target: dict) -> None:
        access = Access(self.settings, "agent:decide")

        def check(conn):
            row = access.lookup(conn, reference=session_ref, user_id=user_id)
            _decide(access.reference_profile(conn, row, session_ref), target, access, session_ref)
            access.record(conn)
            remaining(row.expires_at)

        await self._check(access, check)

    async def in_use(self, *, user_id: str, session_ref: str, run_id: str, invocation_id: str) -> list[dict]:
        access = Access(self.settings, "agent:tooling/in-use")

        def read(conn):
            row = access.lookup(conn, reference=session_ref, user_id=user_id)
            access.run_id = _correlation(run_id, session_ref)
            access.invocation_id = _correlation(invocation_id, session_ref)
            require(access.reference_profile(conn, row, session_ref), AGENT, QUERY)
            items = [{"id": t.id, "name": t.name} for t in ledger.ledger() if t.status == "在用"]
            access.record(conn)
            remaining(row.expires_at)
            return items

        return await self._check(access, read)
