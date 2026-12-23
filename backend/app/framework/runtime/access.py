"""Identity and authorization shared by HTTP, subscriptions and running work."""
import asyncio
import logging
from collections.abc import Awaitable, Callable
from contextlib import asynccontextmanager
from copy import deepcopy
from dataclasses import dataclass, field

from .contracts import AccessTarget, Login, Owner, Permit, Principal
from .contracts import Documents, KnowledgeScope, KnowledgeTarget, WholeLibrary
from .errors import AccessDenied, AccessUnavailable, valid_public_text

log = logging.getLogger(__name__)


@asynccontextmanager
async def access_timeout(seconds, *, deadline=None):
    """Enforce the monotonic deadline even if a callback blocks or swallows cancellation."""
    loop = asyncio.get_running_loop()
    if deadline is None:
        deadline = loop.time() + seconds
    elif loop.time() >= deadline:
        raise TimeoutError
    timer = asyncio.timeout_at(deadline)
    async with timer:
        try:
            yield deadline
        except asyncio.CancelledError:
            raise
        except Exception:
            if timer.expired() or loop.time() >= deadline:
                raise TimeoutError from None
            raise
        if timer.expired() or loop.time() >= deadline:
            raise TimeoutError


def covers_knowledge(current: WholeLibrary | Documents | None, used: WholeLibrary | Documents) -> bool:
    return isinstance(current, WholeLibrary) or (
        isinstance(current, Documents) and isinstance(used, Documents) and used.ids <= current.ids
    )


def _check_permit(permit, kind):
    if permit is None:
        raise AccessDenied
    if not isinstance(permit, Permit) or type(permit.public) is not bool:
        raise AccessUnavailable
    ref = permit.scope_ref
    if ref is not None and (not valid_public_text(ref) or permit.public):
        raise AccessUnavailable
    if permit.delegation is not None and (
        kind not in ("data", "tool") or ref is None or not valid_public_text(permit.delegation)
    ):
        raise AccessUnavailable
    if kind in ("object", "data", "tool") and not permit.public and ref is None:
        raise AccessDenied
    return permit


@dataclass(frozen=True, kw_only=True)
class Access:
    owner: Owner
    login: Login = field(repr=False)
    decide: Callable[[Login, AccessTarget], Awaitable[Permit | None]] | None = field(repr=False)
    timeout: float
    recheck_seconds: float
    read_knowledge: KnowledgeScope | None = field(default=None, repr=False)

    @classmethod
    def development(cls, app_id, *, decide=None, timeout=5, recheck_seconds=15, read_knowledge=None):
        return cls(owner=Owner(app_id=app_id, kind="development", user_id="local"),
                   login=Login(principal=Principal(user_id="local")), decide=decide,
                   timeout=timeout, recheck_seconds=recheck_seconds, read_knowledge=read_knowledge)

    async def knowledge_scope(self, library_id, name, context=None) -> WholeLibrary | Documents | None:
        if self.read_knowledge is None:
            return None
        target = KnowledgeTarget(app_id=self.owner.app_id, library_id=library_id, name=name,
                                 context=deepcopy(context))
        try:
            async with access_timeout(self.timeout):
                scope = await self.read_knowledge(self.login, target)
        except PermissionError:
            return None
        except Exception:
            raise AccessUnavailable from None
        if scope is None or type(scope) is WholeLibrary:
            return scope
        if (type(scope) is Documents and type(scope.ids) is frozenset
                and all(valid_public_text(doc) and doc.strip() == doc for doc in scope.ids)):
            return scope if scope.ids else None
        raise AccessUnavailable

    @property
    def principal(self) -> Principal:
        return self.login.principal

    def same_login(self, other: "Access") -> bool:
        return self.owner == other.owner and self.login == other.login

    async def admit(self):
        try:
            async with access_timeout(self.timeout):
                await self.require(AccessTarget(app_id=self.owner.app_id, kind="app"))
                await self.require(AccessTarget(app_id=self.owner.app_id, kind="agent"))
        except TimeoutError:
            raise AccessUnavailable from None

    async def require(self, target: AccessTarget) -> Permit:
        if target.app_id != self.owner.app_id:
            raise AccessDenied
        if self.decide is None:
            if self.owner.kind != "development" or target.kind == "knowledge_manage":
                raise AccessDenied
            return Permit(public=True)
        try:
            async with access_timeout(self.timeout):
                decision = await self.decide(self.login, deepcopy(target))
        except PermissionError:
            decision = None
        except Exception:
            log.warning("access kind=%s result=access_unavailable", target.kind)
            raise AccessUnavailable from None
        try:
            return _check_permit(decision, target.kind)
        except (AccessDenied, AccessUnavailable) as error:
            log.warning("access kind=%s result=%s", target.kind, error.code)
            raise
