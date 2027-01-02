"""Admission and member linking within the current light application database."""
from dataclasses import replace
from datetime import UTC
from functools import partial
from uuid import uuid4

import jwt
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert

from . import management, service, xinjing_schemas as s, xinjing_ticket
from .db import identities, member, member_role, role, role_permission, ticket_jtis
from .schemas import MemberResponse
from .service import NO_PASSWORD, Denied, transaction

ISSUER = "xinjing"


async def verify_xinjing_admin(begin, settings):
    # The normal startup check already verified the designated, enabled administrator.
    if service.local_allowed(settings, 1):
        return

    def check(conn):
        value = conn.scalar(sa.select(identities.c.subject).where(
            identities.c.issuer == ISSUER, identities.c.member_id == 1,
        ))
        if not settings.xinjing.entry_enabled or not value:
            raise ValueError
        xinjing_ticket.subject(value)

    try:
        await transaction(begin, check)
    except Exception:
        raise RuntimeError("Light application administrator has no login channel") from None


def _hint(subject):
    return "****" + (subject[-4:] if len(subject) > 4 else "")


def page(conn, access, number, size, ids):
    management.authorize(conn, access)
    if ids is None:
        pending = sa.select(identities).where(identities.c.issuer == ISSUER, identities.c.member_id.is_(None))
        total = conn.scalar(sa.select(sa.func.count()).select_from(pending.subquery()))
        rows = conn.execute(pending.order_by(identities.c.id).offset((number - 1) * size).limit(size))
        result = s.PendingPage(code=200, msg="OK", total=total, rows=[
            s.PendingIdentity(id=r.id, subject_hint=_hint(r.subject),
                              first_seen_at=service._utc(r.first_seen_at).astimezone(UTC))
            for r in rows
        ])
    else:
        if len(set(ids)) != len(ids):
            raise Denied(400)
        sources = sa.select(
            member.c.id, member.c.password_hash == NO_PASSWORD, identities.c.subject
        ).select_from(member.outerjoin(identities, sa.and_(
            identities.c.member_id == member.c.id, identities.c.issuer == ISSUER,
        ))).where(member.c.id.in_(ids)).order_by(member.c.id)
        rows = []
        for mid, external, subject in conn.execute(sources):
            source = ("xinjing" if external else "both") if subject else "local"
            rows.append(s.MemberSource(member_id=mid, source=source, subject_hint=_hint(subject) if subject else None))
        result = s.SourcePage(code=200, msg="OK", total=len(rows), rows=rows)
    access.record(conn)
    return result


def _ordinary(conn, ids):
    roles = [management._option(r) for r in conn.execute(
        sa.select(role).where(role.c.id.in_(ids)).order_by(role.c.id).with_for_update()
    )]
    if len(roles) != len(ids):
        raise Denied(400)
    if any(r.id == 1 or r.key in management.BUILT_INS for r in roles):
        raise Denied(403)
    codes = conn.scalars(sa.select(role_permission.c.code).where(role_permission.c.role_id.in_(ids)))
    if any(code.startswith("system:") or "*" in code for code in codes):
        raise Denied(403)
    return roles


def _register(conn, subject):
    # After a competing insert commits, the next SELECT FOR UPDATE sees its completed state.
    return conn.scalar(insert(identities).values(
        issuer=ISSUER, subject=subject, first_seen_at=service.now(),
    ).on_conflict_do_nothing(index_elements=["issuer", "subject"]).returning(identities.c.id))


def _identity(conn, condition):
    return conn.execute(sa.select(identities).where(
        identities.c.issuer == ISSUER, condition,
    ).with_for_update()).first()


def _member(conn, mid):
    return conn.execute(sa.select(member).where(member.c.id == mid).with_for_update()).first()


def _bind(conn, access, identity_id, mid):
    # All writers lock the member before this check. The unique FK is the final safeguard.
    if conn.scalar(sa.select(identities.c.id).where(identities.c.member_id == mid)):
        raise Denied(409)
    updated = management._unique_write(conn, identities.update().where(
        identities.c.id == identity_id, identities.c.member_id.is_(None),
    ).values(member_id=mid))
    if updated.rowcount != 1:
        raise Denied(409)
    # Keep the verified, pre-existing target on the request if this transaction rolls back.
    replace(access, target=mid, changes={"identity_id": identity_id}).record(conn)


def _provision(conn, access, identity_id, name, roles):
    mid = management._insert(conn, member.insert().values(
        username="xj-" + uuid4().hex[:27], display_name=name, password_hash=NO_PASSWORD,
    ))
    if mid <= 1:
        raise Denied(409)
    conn.execute(member_role.insert(), [{"member_id": mid, "role_id": r.id} for r in roles])
    _bind(conn, access, identity_id, mid)
    replace(access, action="createMember", target=mid,
            changes={"added": [r.id for r in roles], "removed": []}).record(conn)
    return _member(conn, mid)


def link(conn, access, body):
    actor = management.authorize(conn, access, lock=True)
    service.require(actor, "system:user:edit" if body.member_id else "system:user:add")
    if body.pending_id:
        identity = _identity(conn, identities.c.id == body.pending_id)
        if not identity:
            raise Denied(409)
        access.target = identity.id
        if identity.member_id is not None or identity.subject != body.expected_sub:
            raise Denied(409)
        identity_id = identity.id
    else:
        identity_id = _register(conn, body.sub)
        if identity_id is None:
            raise Denied(409)
    if body.member_id:
        if body.member_id in (1, actor.id):
            raise Denied(403)
        row = _member(conn, body.member_id)
        if not row:
            raise Denied(409)
        if not body.pending_id:
            access.target = row.id
        if not row.enabled or row.password_hash == NO_PASSWORD:
            raise Denied(409)
        ids = conn.scalars(sa.select(member_role.c.role_id).where(member_role.c.member_id == row.id)).all()
        roles = _ordinary(conn, ids)
        _bind(conn, access, identity_id, row.id)
    else:
        roles = _ordinary(conn, body.role_ids)
        row = _provision(conn, access, identity_id, body.display_name, roles)
    return MemberResponse(code=200, msg="OK", data=management._member(row, roles, actor))


def _resolve(conn, access, subject):
    config = access.settings.xinjing
    identity = _identity(conn, identities.c.subject == subject)
    created = None
    if not identity and config.first_visit != "prelinked":
        created = _register(conn, subject)
        identity = _identity(conn, identities.c.subject == subject)
        if created is not None:
            replace(access, action="xinjingRegister", target=created).record(conn)
    if not identity:
        raise Denied(403)
    if created is None:
        access.target = identity.id
    if identity.member_id is not None:
        row = _member(conn, identity.member_id)
        if not row:
            raise Denied(403)
        access.target = row.id
        if not row.enabled:
            raise Denied(403, "disabled")
        return row
    if config.first_visit == "pending":
        replace(access, target=identity.id).record(conn, 403)
        return None
    if config.first_visit != "base_role":
        raise Denied(403)
    rid = conn.scalar(sa.select(role.c.id).where(role.c.key == config.base_role_key).with_for_update())
    if not rid:
        raise Denied(403)
    roles = _ordinary(conn, [rid])
    return _provision(conn, replace(access, action="xinjingCreate"), identity.id, _hint(subject), roles)


def _issue(conn, access, candidate, digest, *, subject):
    identity = _identity(conn, identities.c.subject == subject)
    if not identity or identity.member_id != candidate.id:
        raise Denied(403)
    current = _member(conn, candidate.id)
    if not current or not current.enabled or current.session_version != candidate.session_version:
        raise Denied(403)
    return service.issue_session(conn, access, current, digest)


def _consume_ticket(conn, settings, jti, expires_at, current_now):
    service.purge_expired(conn, ticket_jtis, settings, current_now)
    inserted = conn.scalar(insert(ticket_jtis).values(
        app_id=settings.app_id, environment=settings.environment, issuer=ISSUER,
        jti=jti, expires_at=expires_at, consumed_at=current_now,
    ).on_conflict_do_nothing(index_elements=ticket_jtis.primary_key.columns).returning(ticket_jtis.c.jti))
    # A concurrent purge could have removed the original row while this request waited.
    if inserted is not None and expires_at <= service.now():
        raise Denied(400)
    return inserted is not None


async def enter(begin, access, token):
    config = access.settings.xinjing
    if not config.entry_enabled:
        raise Denied(400)
    try:
        current_now = service.now()
        subject, jti, expires_at = xinjing_ticket.verify_ticket(config, token, current_now)
    except (jwt.InvalidTokenError, ValueError, TypeError, OverflowError, RecursionError):
        raise Denied(400) from None
    # Consume even when identity resolution or session issuance subsequently rolls back.
    if not await transaction(begin, _consume_ticket, access.settings, jti, expires_at, current_now):
        raise Denied(400)
    try:
        row = await transaction(begin, _resolve, access, subject)
    except Denied as exc:
        if exc.status != 403 or not await service.rejected(begin, access, 403):
            raise
        return exc.code or "denied", None, 0
    if not row:
        return "pending", None, 0
    access.target = row.id
    token, _, seconds = await service.issue(begin, access, row, partial(_issue, subject=subject))
    return "entered", token, seconds
