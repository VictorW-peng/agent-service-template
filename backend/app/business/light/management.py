"""Member and role changes are checked, applied and audited in the same transaction."""
from collections import defaultdict

import sqlalchemy as sa

from . import schemas as s
from .db import member, member_role, role, role_permission
from .service import AGENT, WILDCARD, Denied, profile, require

BUILT_INS = {"admin", "member-manager", "role-manager"}
PERMISSION = {
    "xinjingIdentities": "system:user:list",
    "members": "system:user:list", "roleOptions": "system:user:list",
    "createMember": "system:user:add", "setRoles": "system:user:edit", "setStatus": "system:user:status",
    "roles": "system:role:list", "permissions": "system:role:list", "createRole": "system:role:add",
    "setPermissions": "system:role:edit",
}


def catalog(access):
    query = access.settings.query
    return {query.permission: query.label, AGENT: "使用助手"} if query else {AGENT: "使用助手"}


def _option(row):
    return s.RoleOption(id=row.id, key=row.key, name=row.name)


def _member(row, roles, actor):
    fixed = row.id in (1, actor.id) or (
        WILDCARD not in actor.permissions and any(r.key in BUILT_INS for r in roles)
    )
    return s.Member(id=row.id, username=row.username, display_name=row.display_name,
                    enabled=row.enabled, roles=roles, read_only=fixed)


def _role(row, codes):
    return s.Role(**_option(row).model_dump(), permissions=codes, read_only=row.id == 1 or row.key in BUILT_INS)


def _links(conn, ids):
    links = defaultdict(list)
    for row in conn.execute(sa.select(member_role.c.member_id, role).join(role).where(
            member_role.c.member_id.in_(ids)).order_by(role.c.id)):
        links[row.member_id].append(_option(row))
    return links


def _page(conn, actor, action, number, size):
    table = member if action == "members" else role
    query = sa.select(table)
    if action == "roleOptions":
        query = query.where(role.c.id != 1, role.c.key.not_in(
            {"admin"} if WILDCARD in actor.permissions else BUILT_INS
        ))
    total = conn.scalar(sa.select(sa.func.count()).select_from(query.subquery()))
    rows = conn.execute(query.order_by(table.c.id).offset((number - 1) * size).limit(size)).all()
    ids = [r.id for r in rows]
    if action == "members":
        links = _links(conn, ids)
        items = [_member(r, links[r.id], actor) for r in rows]
    elif action == "roles":
        permissions = defaultdict(list)
        for rid, code in conn.execute(sa.select(role_permission).where(
                role_permission.c.role_id.in_(ids)).order_by(role_permission.c.code)):
            permissions[rid].append(code)
        items = [_role(r, permissions[r.id]) for r in rows]
    else:
        items = [_option(r) for r in rows]
    return {"rows": items, "total": total}


def _assign(conn, ids, actor):
    roles = [_option(r) for r in conn.execute(sa.select(role).where(role.c.id.in_(ids)).order_by(role.c.id))]
    if len(roles) != len(ids):
        raise Denied(400)
    for r in roles:
        if r.id == 1 or r.key == "admin" or (r.key in BUILT_INS and WILDCARD not in actor.permissions):
            raise Denied(403)
    return roles


def _replace(conn, access, table, owner, item, before, after):
    added = sorted(set(after) - set(before))
    removed = sorted(set(before) - set(after))
    if removed:
        conn.execute(table.delete().where(owner == access.target, item.in_(removed)))
    if added:
        conn.execute(table.insert(), [{owner.name: access.target, item.name: v} for v in added])
    access.changes = {"added": added, "removed": removed}


def _unique_write(conn, statement):
    try:
        return conn.execute(statement)
    except sa.exc.IntegrityError as error:
        if (getattr(error.orig, "sqlstate", None) == "23505"
                or getattr(error.orig, "sqlite_errorname", None) == "SQLITE_CONSTRAINT_UNIQUE"):
            raise Denied(409) from None
        raise


def _insert(conn, statement):
    return _unique_write(conn, statement).inserted_primary_key[0]


def _members(conn, actor, access, body, encoded):
    if access.action == "createMember":
        roles = _assign(conn, body.role_ids, actor)
        access.target = _insert(conn, member.insert().values(
            username=body.username, display_name=body.display_name, password_hash=encoded,
        ))
        if access.target <= 1:
            raise Denied(409)
        current = s.Member(id=access.target, username=body.username, display_name=body.display_name,
                           enabled=True, roles=[], read_only=False)
    else:
        row = conn.execute(sa.select(member).where(member.c.id == access.target).with_for_update()).first()
        if not row:
            raise Denied(404)
        current = _member(row, _links(conn, [row.id])[row.id], actor)
        if current.read_only:
            raise Denied(403)
        if access.action == "setStatus":
            if current.enabled != body.enabled:
                values = {"enabled": body.enabled}
                if not body.enabled:
                    values["session_version"] = member.c.session_version + 1
                conn.execute(member.update().where(member.c.id == row.id).values(**values))
            access.changes = {"before": current.enabled, "after": body.enabled}
            return current.model_copy(update={"enabled": body.enabled})
        roles = _assign(conn, body.role_ids, actor)
    _replace(conn, access, member_role, member_role.c.member_id, member_role.c.role_id,
             [r.id for r in current.roles], body.role_ids)
    return current.model_copy(update={"roles": roles})


def _roles(conn, access, body):
    if access.action == "setPermissions":
        row = conn.execute(sa.select(role).where(role.c.id == access.target).with_for_update()).first()
        if not row:
            raise Denied(404)
        result = _role(row, body.permissions)
        if result.read_only:
            raise Denied(403)
        before = conn.scalars(sa.select(role_permission.c.code).where(role_permission.c.role_id == row.id)).all()
    for code in body.permissions:
        if code.startswith("system:") or "*" in code:
            raise Denied(403)
        if code not in catalog(access):
            raise Denied(400)
    if access.action == "createRole":
        access.target = _insert(conn, role.insert().values(key=body.key, name=body.name))
        result = s.Role(id=access.target, key=body.key, name=body.name, read_only=False, permissions=body.permissions)
        before = []
    _replace(conn, access, role_permission, role_permission.c.role_id, role_permission.c.code, before, body.permissions)
    return result


def authorize(conn, access, *, lock=False):
    if access.action == "linkXinjingIdentity":
        actor = profile(conn, access.lookup(conn, lock=lock))
        if not {WILDCARD, "system:user:add", "system:user:edit"}.intersection(actor.permissions):
            raise Denied(403)
        return actor
    query = access.settings.query
    permission = query.permission if query and access.action == query.name else PERMISSION.get(access.action)
    if not permission:
        raise Denied(403)
    actor = profile(conn, access.lookup(conn, lock=lock))
    require(actor, permission)
    return actor


def perform(conn, access, body=None, encoded=None, number=1, size=10):
    action = access.action
    # Roles or the login may have changed since the pre-body check.
    actor = authorize(conn, access, lock=body is not None)
    result = {"code": 200, "msg": "OK"}
    if action in ("members", "roles", "roleOptions"):
        result.update(_page(conn, actor, action, number, size))
    elif action == "permissions":
        result["data"] = [{"code": code, "label": label} for code, label in catalog(access).items()]
    elif access.settings.query and action == access.settings.query.name:
        result["data"] = access.settings.query.read()
    elif action in ("createRole", "setPermissions"):
        result["data"] = _roles(conn, access, body)
    elif action in ("createMember", "setRoles", "setStatus"):
        result["data"] = _members(conn, actor, access, body, encoded)
    else:
        raise Denied(403)
    access.record(conn)
    return result
