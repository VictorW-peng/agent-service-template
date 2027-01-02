"""A request or local check owns its credentials only for the duration of that call."""
import asyncio
import math
import re
import secrets
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import sqlalchemy as sa
from starlette.datastructures import Headers

from .db import audit, member, member_role, role, role_permission, sessions
from .schemas import PermissionUser
from .security import hash_password, token_hash, valid_hash, verify_password
from .settings import Settings

AGENT = "business:agent:use"
WILDCARD = "*:*:*"
NO_PASSWORD = "!xinjing"


class Denied(Exception):
    def __init__(self, status, code=None):
        self.status = status
        self.code = code


def now():
    return datetime.now(UTC)


def _utc(value):
    # PostgreSQL preserves the offset. The in-memory test dialect returns naive UTC.
    return value if value.tzinfo else value.replace(tzinfo=UTC)


def remaining(deadline):
    seconds = math.ceil((_utc(deadline) - now()).total_seconds())
    if seconds <= 0:
        raise Denied(401)
    return seconds


def application_cookies(headers, cookie_name):
    cookies = []
    for line in headers.getlist("cookie"):
        for part in line.split(";"):
            name, _, value = part.partition("=")
            if name.strip() == cookie_name:
                cookies.append(value.strip())
    return cookies


@dataclass
class Access:
    settings: Settings
    action: str
    request_id: str = field(default_factory=lambda: uuid4().hex)
    actor: int | None = None
    target: int | None = None
    browser: bool = False
    digest: str | None = field(default=None, repr=False)
    changes: dict | None = None
    run_id: str | None = None
    invocation_id: str | None = None

    def credentials(self, method: str, headers: Headers):
        login = self.action == "login"
        auth = headers.getlist("authorization")
        markers = headers.getlist("x-app-client")
        origins = headers.getlist("origin")
        cookies = application_cookies(headers, self.settings.cookie_name)
        if (len(cookies) > 1 or len(auth) > 1 or len(markers) > 1
                or auth and (login or cookies or markers or "," in auth[0])):
            raise Denied(400)
        self.browser = bool(cookies or markers or login and origins)
        if origins and (len(origins) != 1 or origins[0] not in self.settings.origins):
            raise Denied(403)
        if self.browser and method not in ("GET", "HEAD") and (markers != ["browser"] or not origins):
            raise Denied(403)
        if auth:
            match = re.fullmatch(r"Bearer ([A-Za-z0-9._~-]+)", auth[0])
            if not match:
                raise Denied(401)
            self.digest = token_hash(match[1])
        elif cookies:
            if not re.fullmatch(r"[A-Za-z0-9._~-]+", cookies[0]):
                raise Denied(401)
            self.digest = token_hash(cookies[0])
        elif not login:
            raise Denied(401)

    def record(self, conn, status=200):
        conn.execute(audit.insert().values(
            occurred_at=now(), request_id=self.request_id, action=self.action, status=status,
            app_id=self.settings.app_id, environment=self.settings.environment, actor_id=self.actor,
            target_id=self.target, changes=self.changes if status < 400 else None,
            run_id=self.run_id, invocation_id=self.invocation_id,
        ))

    def _active_login(self, *fields):
        s = sessions.c
        return sa.select(*fields).select_from(member.join(sessions, s.member_id == member.c.id)).where(
            s.app_id == self.settings.app_id, s.environment == self.settings.environment,
            member.c.enabled, member.c.session_version == s.session_version, s.revoked_at.is_(None),
        )

    def lookup(self, conn, *, reference=None, user_id=None, lock=False):
        s = sessions.c
        fields = [member.c.id, member.c.username, member.c.display_name, s.expires_at]
        if self.action == "changePassword" and lock:
            fields.extend((member.c.password_hash, member.c.session_version))
        if self.action == "agent:resolve":
            fields.append(s.session_ref)
        query = self._active_login(*fields)
        if reference is None:
            query = query.where(s.token_hash == self.digest, s.channel == ("browser" if self.browser else "api"))
        else:
            query = query.where(s.session_ref == reference)
        if lock:
            query = query.with_for_update()
        row = conn.execute(query).mappings().first()
        if not row or (reference is not None and user_id != str(row.id)):
            raise Denied(401)
        remaining(row.expires_at)
        self.actor = row.id
        return row

    def reference_profile(self, conn, row, reference):
        # READ COMMITTED can see a logout between lookup and this statement. Read
        # the exact login and its grants together, retaining logins with no roles.
        query = self._active_login(sessions.c.expires_at, role.c.key, role_permission.c.code).outerjoin(
            _grants(), member_role.c.member_id == member.c.id,
        ).where(sessions.c.session_ref == reference, member.c.id == row.id)
        rows = conn.execute(query.order_by(role.c.id, role_permission.c.code)).all()
        if not rows:
            raise Denied(401)
        remaining(rows[0].expires_at)
        return _profile(row, [(key, code) for _, key, code in rows if key is not None])


async def transaction(begin, operation, *args):
    async with begin() as conn:
        return await conn.run_sync(operation, *args)


async def rejected(begin, access, status):
    try:
        await transaction(begin, access.record, status)
    except Exception:
        # No request, SQL parameters or backend errors in logs if the audit store is unavailable.
        return False
    return True


def _grants():
    return member_role.join(role).outerjoin(role_permission)


def profile(conn, row):
    links = conn.execute(sa.select(role.c.key, role_permission.c.code).select_from(_grants()).where(
        member_role.c.member_id == row.id
    ).order_by(role.c.id, role_permission.c.code)).all()
    return _profile(row, links)


def _profile(row, links):
    roles = list(dict.fromkeys(key for key, _ in links))
    codes = sorted({code for key, code in links if code and (
        "*" not in code or (row.id == 1 and key == "admin" and code == WILDCARD)
    )})
    return PermissionUser(id=row.id, username=row.username, display_name=row.display_name, roles=roles, permissions=codes)


def require(user, *codes):
    if WILDCARD not in user.permissions and not set(codes).issubset(user.permissions):
        raise Denied(403)


def _admin(conn):
    row = conn.execute(sa.select(member).where(member.c.id == 1, member.c.enabled)).mappings().first()
    if (not row or not valid_hash(row.password_hash)
            or any(not value or value != value.strip() or value.lower() in ("placeholder", "change_me", "changeme")
                   or "<" in value or ">" in value for value in (row.username, row.display_name))):
        raise RuntimeError("Missing or invalid light application administrator")
    owners = conn.execute(sa.select(member_role.c.member_id).join(role).where(
        role.c.id == 1, role.c.key == "admin"
    )).scalars().all()
    if owners != [1] or WILDCARD not in profile(conn, row).permissions:
        raise RuntimeError("Invalid light application administrator binding")


async def verify_admin(begin):
    def check(conn):
        if conn.dialect.name == "postgresql":
            from .bootstrap_admin import _roles
            _roles(conn)
        _admin(conn)

    try:
        await transaction(begin, check)
    except Exception:
        raise RuntimeError("Light application administrator verification failed") from None


def local_allowed(settings, member_id):
    return settings.xinjing is None or settings.environment == "local" or member_id in settings.xinjing.local_member_ids


def _password_allowed(settings, row):
    return row.password_hash != NO_PASSWORD and local_allowed(settings, row.id)


def _candidate(conn, username, settings):
    row = conn.execute(sa.select(member).where(member.c.username == username).with_for_update()).mappings().first()
    if not row or not row.enabled or not _password_allowed(settings, row):
        raise Denied(401, "invalid_credentials")
    last = row.last_failure_at
    count = row.failed_attempts if last and now() < _utc(last) + timedelta(minutes=10) else 0
    if count >= 5:
        raise Denied(403, "account_locked")
    return row, count


def _issue(conn, access, candidate, digest):
    current, _ = _candidate(conn, candidate.username, access.settings)
    if any(current[k] != candidate[k] for k in ("id", "password_hash", "session_version")):
        raise Denied(401, "invalid_credentials")
    return issue_session(conn, access, current, digest)


def purge_expired(conn, table, settings, cutoff):
    keys = tuple(table.primary_key.columns)
    expired = sa.select(*keys).where(
        table.c.app_id == settings.app_id, table.c.environment == settings.environment,
        table.c.expires_at <= cutoff,
    ).order_by(table.c.expires_at).limit(128)
    if table is sessions:
        # Session lookups can hold row locks while issuing or revoking another login.
        expired = expired.with_for_update(skip_locked=True)
    conn.execute(table.delete().where(sa.tuple_(*keys).in_(expired)))


def issue_session(conn, access, current, digest):
    user = profile(conn, current)
    issued = now()
    deadline = issued + timedelta(minutes=access.settings.expire_minutes)
    purge_expired(conn, sessions, access.settings, issued)
    conn.execute(sessions.insert().values(
        token_hash=digest, session_ref=str(uuid4()), member_id=user.id, session_version=current.session_version,
        app_id=access.settings.app_id, environment=access.settings.environment,
        channel="browser" if access.browser else "api", created_at=issued, expires_at=deadline,
    ))
    access.record(conn)
    remaining(deadline)
    return user, deadline


def logout(conn, access):
    purge_expired(conn, sessions, access.settings, now())
    try:
        access.lookup(conn, lock=True)
    except Denied:
        return
    result = conn.execute(sessions.update().where(sessions.c.token_hash == access.digest).values(revoked_at=now()))
    if result.rowcount != 1:
        raise RuntimeError("Session revocation failed")
    access.record(conn, 204)


async def login(begin, access, body):
    # Commit failed counters and old-browser revocation independently of the new issue.
    async with begin() as conn:
        row, count = await conn.run_sync(_candidate, body.username, access.settings)
        valid = await asyncio.to_thread(verify_password, body.password, row.password_hash)
        if not valid or row.failed_attempts:
            await conn.execute(member.update().where(member.c.id == row.id).values(
                failed_attempts=0 if valid else count + 1, last_failure_at=None if valid else now(),
            ))
    if not valid:
        raise Denied(401, "invalid_credentials")
    return await issue(begin, access, row, _issue)


async def issue(begin, access, row, recheck_and_issue):
    if access.browser and access.digest:
        await transaction(begin, logout, replace(access, action="logout", actor=None, target=None))
    access.actor = row.id
    token = secrets.token_urlsafe(48)
    user, deadline = await transaction(begin, recheck_and_issue, access, row, token_hash(token))
    return token, user, remaining(deadline)


async def change_password(begin, access, body):
    async with begin() as conn:
        row = await conn.run_sync(access.lookup, lock=True)
        if not _password_allowed(access.settings, row) or not await asyncio.to_thread(
            verify_password, body.old_password, row.password_hash
        ):
            raise Denied(401, "invalid_credentials")
        encoded = await asyncio.to_thread(hash_password, body.new_password)
        remaining(row.expires_at)
        result = await conn.execute(member.update().where(
            member.c.id == row.id, member.c.enabled, member.c.password_hash == row.password_hash,
            member.c.session_version == row.session_version,
        ).values(password_hash=encoded))
        if result.rowcount != 1:
            raise Denied(401, "invalid_credentials")
        await conn.run_sync(access.record, 204)
