"""One reserved member and audit entry. Call only inside the caller's locked transaction."""
import sqlalchemy as sa

from . import service, xinjing_ticket
from .db import identities, member, member_role, role, role_permission, sessions
from .security import hash_password
from .xinjing import ISSUER


class InvalidAdministrator(ValueError):
    pass


def _check(ok):
    if not ok:
        raise InvalidAdministrator("Verify the reserved administrator, roles and login channel")


def needs_subject(settings):
    return not service.local_allowed(settings, 1)


def _roles(conn):
    expected = {
        1: ("admin", {service.WILDCARD}),
        2: ("member-manager", {"system:user:list", "system:user:add", "system:user:edit", "system:user:status"}),
        3: ("role-manager", {"system:role:list", "system:role:add", "system:role:edit"}),
    }
    actual = {row.id: row.key for row in conn.execute(sa.select(role).where(role.c.id.in_(expected)))}
    _check(actual == {i: key for i, (key, _) in expected.items()})
    codes = {i: set() for i in expected}
    for key, code in conn.execute(sa.select(role_permission)):
        if key in codes:
            codes[key].add(code)
        else:
            _check("*" not in code and not code.startswith("system:"))
    _check(all(codes[i] == grants for i, (_, grants) in expected.items()))
    if conn.dialect.name == "postgresql":
        # USAGE allows nextval but not direct SELECT on the sequence relation.
        _check(conn.scalar(sa.text("""
            SELECT seqincrement=1 AND NOT seqcycle AND seqstart=1
            FROM pg_sequence WHERE seqrelid=pg_get_serial_sequence('light_app.member','id')::regclass
            AND seqrelid='light_app.member_id_seq'::regclass
        """)))


def state(conn, settings):
    _roles(conn)
    if needs_subject(settings):
        _check(settings.xinjing.entry_enabled and settings.xinjing.public_key is not None)
    if not conn.scalar(sa.select(sa.exists().where(member.c.id == 1))):
        for table in (member, member_role, identities, sessions):
            _check(not conn.scalar(sa.select(sa.exists(sa.select(1).select_from(table)))))
        return "pending"
    service._admin(conn)
    if needs_subject(settings):
        value = conn.scalar(sa.select(identities.c.subject).where(
            identities.c.issuer == ISSUER, identities.c.member_id == 1))
        _check(isinstance(value, str))
        xinjing_ticket.subject(value)
    return "ready"


def validate(data, settings):
    keys = {"username", "display_name", "password"}
    if needs_subject(settings) or "xinjing_subject" in data:
        _check(settings.xinjing and settings.xinjing.entry_enabled)
        keys.add("xinjing_subject")
    _check(set(data) == keys and all(isinstance(v, str) and v.strip() and "\0" not in v for v in data.values()))
    for key in ("username", "display_name"):
        value = data[key]
        _check(len(value) <= 30 and value == value.strip() and value.isprintable()
               and value.lower() not in {"placeholder", "change_me", "changeme"}
               and not value.startswith("REPLACE_WITH_") and "<" not in value and ">" not in value)
    _check(not settings.xinjing or not data["username"].startswith("xj-"))
    if "xinjing_subject" in keys:
        xinjing_ticket.subject(data["xinjing_subject"])
    _check(data["password"].lower() not in {"placeholder", "change_me", "changeme"}
           and not data["password"].startswith("REPLACE_WITH_"))
    return {**{key: value for key, value in data.items() if key != "password"},
            "password_hash": hash_password(data["password"])}


def create(conn, settings, profile):
    if state(conn, settings) == "ready":
        row = conn.execute(sa.select(member).where(member.c.id == 1)).one()
        _check(row.username == profile["username"] and row.display_name == profile["display_name"])
        if "xinjing_subject" in profile:
            _check(conn.scalar(sa.select(identities.c.subject).where(
                identities.c.issuer == ISSUER, identities.c.member_id == 1)) == profile["xinjing_subject"])
        return "ready"
    conn.execute(member.insert().values(id=1, username=profile["username"], display_name=profile["display_name"],
                                        password_hash=profile["password_hash"]))
    conn.execute(member_role.insert().values(member_id=1, role_id=1))
    if "xinjing_subject" in profile:
        conn.execute(identities.insert().values(issuer=ISSUER, subject=profile["xinjing_subject"],
                                                first_seen_at=service.now(), member_id=1))
    service.Access(settings, "bootstrapAdmin", target=1).record(conn)
    _check(state(conn, settings) == "ready")
    return "ready"
