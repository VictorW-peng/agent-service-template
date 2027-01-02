"""Offline application contract checks with the PY1 member, role and tooling scenarios."""
from dataclasses import replace
from functools import partial
from unittest.mock import Mock

import httpx
import pytest
import sqlalchemy as sa
from fastapi import FastAPI, HTTPException, Request
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import create_async_engine

from app.business.light import LocalClient, build_router, load_settings, verify_admin
from app.business.light import ledger, service
from app.business.light.db import audit, member, member_role, sessions
from app.business.light.security import hash_password

ENV = dict(AGENT_LIGHT_ENABLED="true", AGENT_AUTH_MODE="required", AGENT_ID="workshop",
           AGENT_API_PREFIX="/api/agent", AGENT_BRIDGE_ENABLED="false", APP_ENV="test",
           AUTH_LOGIN_MODE="local", AUTH_COOKIE_PATH="/api", AUTH_WEB_ORIGINS="https://site.test")
WEB = {"X-App-Client": "browser", "Origin": "https://site.test"}
ROOT = {"username": "workshop-root", "password": "sample-only-42"}
AGENT = "business:agent:use"
QUERY = "business:example:query"
LOGIN = "/api/auth/login"
ME = "/api/auth/me"
LOGOUT = "/api/auth/logout"
ROLES = "/api/admin/roles"
MEMBERS = "/api/admin/members"
EXAMPLE = "/api/business/example"
SOURCE = ("local", "app.business.tooling", "list_in_use_tooling")
TOOL = dict(kind="tool", source=SOURCE, initiator="model", arguments={}, run_id="r1")
REUSE = dict(kind="reuse", source=("tool", *SOURCE), initiator="model", run_id="r2",
             scope_ref="tooling:in-use:v1", origin_run_id="r1")


@pytest.fixture
def site(request):
    from app.business.light_extensions import query

    options = dict(getattr(request, "param", {}))
    selected = replace(query, **options.pop("extension", {}))
    settings = load_settings({**ENV, **options}, query=selected)
    engine = create_async_engine("sqlite+aiosqlite://", execution_options={"schema_translate_map": {"light_app": None}})
    app = FastAPI()
    app.state.business_transaction = engine.begin
    app.include_router(build_router(settings), prefix="/api")

    async def transaction(action):
        async with engine.begin() as conn:
            return await conn.run_sync(action)

    def init(conn):
        from app.business.light.db.v1 import install

        install(conn)
        conn.execute(member.insert().values(username=ROOT["username"], display_name="首管",
                                            password_hash=hash_password(ROOT["password"])))
        conn.execute(member_role.insert().values(member_id=1, role_id=1))

    with TestClient(app, base_url="https://site.test") as client:
        client.settings = settings
        client.local = LocalClient(settings, engine.begin)
        client.call = lambda fn, *args, **kwargs: client.portal.call(partial(fn, *args, **kwargs))
        client.tx = lambda fn: client.call(transaction, fn)
        client.tx(init)
        client.call(verify_admin, engine.begin)
        yield client
        client.call(engine.dispose)


def login(site, username=ROOT["username"]):
    result = site.post(LOGIN, json={**ROOT, "username": username})
    assert result.status_code == 200
    assert "set-cookie" not in result.headers
    return {"Authorization": "Bearer " + result.json()["access_token"]}


def test_login_channels_and_logout_body(site):
    api = login(site)
    response = site.post(LOGIN, json=ROOT, headers=WEB)
    assert set(response.json()) == {"user", "expires_in"}
    assert response.headers["cache-control"] == "no-store"
    cookie = response.headers["set-cookie"]
    assert "HttpOnly" in cookie and "SameSite=lax" in cookie and "Path=/api" in cookie
    assert site.get(ME, headers=api).status_code == 400
    assert site.post(LOGOUT, headers=WEB, json={}).status_code == 400
    assert site.post(LOGOUT).status_code == 403
    assert site.get(ME).status_code == 200
    assert site.post(LOGOUT, headers=WEB).status_code == 204
    assert site.get(ME).status_code == 401
    assert site.get(ME, headers=api).status_code == 200
    assert site.post(LOGOUT, headers=api).status_code == 204
    assert site.post(LOGOUT, headers=api).status_code == 204
    assert site.post(LOGOUT).status_code == 401


def test_login_and_logout_purge_only_expired_sessions_in_scope(site, monkeypatch):
    now = service.now()
    monkeypatch.setattr(service, "now", lambda: now)
    base = dict(app_id=site.settings.app_id, environment=site.settings.environment,
                channel="api", member_id=1, session_version=1,
                created_at=now - service.timedelta(hours=1), expires_at=now)
    rows = [dict(base, token_hash=f"expired-{i}", session_ref=str(i)) for i in range(257)]
    rows.extend([
        dict(base, app_id="other", token_hash="other", session_ref="other"),
        dict(base, environment="local", token_hash="local", session_ref="local"),
        dict(base, expires_at=now + service.timedelta(seconds=1), token_hash="active", session_ref="active"),
    ])
    site.tx(lambda c: c.execute(sessions.insert(), rows))

    def remaining():
        return set(site.tx(lambda c: c.scalars(sa.select(sessions.c.token_hash)).all()))

    headers = login(site)
    assert len(remaining()) == 129 + 3 + 1
    assert site.post(LOGOUT, headers=headers).status_code == 204
    assert len(remaining()) == 1 + 3 + 1
    assert site.post(LOGOUT, headers=headers).status_code == 204
    assert remaining() == {"other", "local", "active", service.token_hash(headers["Authorization"].split()[1])}
    assert site.get(ME, headers=headers).status_code == 401


def make_user(site, headers, name, roles, status=200):
    body = {**ROOT, "username": name, "display_name": name, "role_ids": roles}
    response = site.post(MEMBERS, headers=headers, json=body)
    assert response.status_code == status, response.text
    if status == 200:
        return response.json()["data"]["id"]


def make_role(site, headers, codes, key="viewer", status=200):
    response = site.post(ROLES, headers=headers, json=dict(key=key, name="工装", permissions=codes))
    assert response.status_code == status, response.text
    if status == 200:
        return response.json()["data"]["id"]


def reference(site, headers):
    user_id, ref = site.call(site.local.resolve, "GET", headers)
    return dict(user_id=user_id, session_ref=ref)


def audits(site):
    return site.tx(lambda c: c.execute(sa.select(audit).order_by(audit.c.id)).mappings().all())


def test_contract_web_and_api_credentials(site):
    paths = site.app.openapi()["paths"]
    assert len(paths) == 12
    assert {op["operationId"] for path in paths.values() for op in path.values()} == {
        "login", "logout", "me", "changePassword", "members", "roles", "permissions", "roleOptions",
        "setRoles", "setStatus", "setPermissions", "createRole", "createMember", "example",
    }
    assert site.post(MEMBERS, content="{").status_code == 401
    for body in ({**ROOT, "extra": True}, {**ROOT, "password": "你" * 25}, {**ROOT, "password": " " * 8}):
        assert site.post(LOGIN, json=body).json()["error"]["code"] == "invalid_request"
    assert site.post(LOGIN, headers={"Origin": WEB["Origin"]}, json=ROOT).status_code == 403
    api = login(site)
    token = api["Authorization"][7:]
    assert site.get(ME, headers={**api, "X-Request-ID": token}).headers["X-Request-ID"] != token
    assert token not in str(audits(site))
    assert site.post(LOGIN, headers=api, json=ROOT).status_code == 400
    assert site.get(ME, headers=[*api.items(), *api.items()]).status_code == 400
    assert site.get(ME, headers={**WEB, **api}).status_code == 400
    cookie = site.settings.cookie_name + "=" + api["Authorization"][7:]
    assert site.get(ME, headers={"Cookie": cookie}).status_code == 401
    assert site.post(LOGOUT, headers={**WEB, "Cookie": cookie}).status_code == 204
    assert site.get(ME, headers=api).status_code == 200
    assert site.post(LOGIN, headers=WEB, json=ROOT).status_code == 200
    cookie = site.settings.cookie_name + "=" + site.cookies[site.settings.cookie_name]
    assert site.get(ME, headers={"Cookie": cookie + "; " + cookie}).status_code == 400
    assert site.post(LOGOUT, headers={**WEB, "Origin": "https://outside.test"}).status_code == 403
    assert site.post(LOGOUT, headers=WEB, content=" ").status_code == 400
    assert site.get(ME).status_code == 200
    for headers, status in [({"Cookie": cookie}, 403), ({**WEB, "Cookie": cookie, **api}, 400),
                            ({**WEB, "Origin": "null", "Cookie": cookie}, 403)]:
        with pytest.raises(HTTPException) as error:
            site.call(site.local.resolve, "POST", headers)
        assert error.value.status_code == status
    assert site.call(site.local.resolve, "POST", {**WEB, "Cookie": cookie}) == site.call(
        site.local.resolve, "GET", {"Cookie": cookie})
    site.cookies.clear()
    assert site.get(ME, headers={"Authorization": "Bearer " + cookie.split("=")[1]}).status_code == 401


@pytest.mark.parametrize("browser", [False, True])
def test_password_and_lock_window(site, browser, monkeypatch):
    current = service.now()
    monkeypatch.setattr(service, "now", lambda: current)
    wrong = {**ROOT, "password": "invalid-pass"}
    for _ in range(5):
        assert site.post(LOGIN, json=wrong).json()["error"]["code"] == "invalid_credentials"
    assert site.post(LOGIN, json=ROOT).json()["error"]["code"] == "account_locked"
    current += service.timedelta(minutes=10)
    if browser:
        assert site.post(LOGIN, headers=WEB, json=ROOT).status_code == 200
        headers = WEB
    else:
        headers = login(site)
    path = "/api/auth/password"
    body = {"old_password": "invalid-pass", "new_password": "new-sample-2026"}
    assert site.put(path, headers=headers, json=body).json()["error"]["code"] == "invalid_credentials"
    body["old_password"] = ROOT["password"]
    assert site.put(path, headers=headers, json=body).status_code == 204
    assert site.get(ME, headers=headers).status_code == 200
    assert site.post(LOGOUT, headers=headers).status_code == 204
    assert site.post(LOGIN, json=ROOT).status_code == 401
    assert site.post(LOGIN, json={**ROOT, "password": body["new_password"]}).status_code == 200


@pytest.mark.parametrize("site", [{"APP_ENV": "production", "AUTH_COOKIE_PATH": "/tools/api",
                                  "AUTH_COOKIE_PERSISTENT": "false", "AUTH_EXPIRE_MINUTES": "2"}], indirect=True)
def test_shared_terminal(site, monkeypatch):
    clock = service.now()
    monkeypatch.setattr(service, "now", lambda: clock)
    result = site.post(LOGIN, json=ROOT, headers=WEB)
    cookie = result.headers["set-cookie"]
    assert "Path=/tools/api" in cookie and "Secure" in cookie and "Max-Age" not in cookie and "Domain" not in cookie
    assert result.json()["expires_in"] == 120
    headers = {"Cookie": cookie.split(";")[0]}
    assert site.get(ME, headers=headers).status_code == 200
    clock += service.timedelta(seconds=120)
    assert site.get(ME, headers=headers).status_code == 401
    cleared = site.post(LOGOUT, headers={**headers, **WEB}).headers["set-cookie"]
    assert "Path=/tools/api" in cleared and "Max-Age=0" in cleared and "Secure" in cleared


def test_action_denied_before_validation_and_hashing(site, monkeypatch):
    root = login(site)
    role = make_role(site, root, [QUERY])
    uid = make_user(site, root, "worker", [role])
    worker = login(site, "worker")
    candidate = {**ROOT, "username": "another", "display_name": "成员", "role_ids": [role]}
    reads = []
    original = Request.body

    async def read(request):
        reads.append(request.method)
        return await original(request)

    hashing = Mock(wraps=hash_password)
    with monkeypatch.context() as patch:
        patch.setattr(Request, "body", read)
        patch.setattr("app.business.light.api.hash_password", hashing)
        results = [
            site.get(MEMBERS + "?pageSize=101", headers=worker),
            site.put(MEMBERS + "/100.0/status", headers=worker, json={"enabled": False}),
            site.post(MEMBERS, headers=worker, json={}),
            site.post(MEMBERS, headers=worker, json=candidate),
        ]
    assert ([r.status_code for r in results], hashing.call_count, reads) == ([403] * 4, 0, [])
    assert all(r.json()["errorCode"] == "AUTH.FORBIDDEN" for r in results)
    records = audits(site)[-4:]
    assert [(r.actor_id, r.status, r.request_id) for r in records] == [
        (uid, 403, response.headers["X-Request-ID"]) for response in results
    ]
    assert [r.action for r in records] == ["members", "setStatus", "createMember", "createMember"]
    assert site.get(MEMBERS + "?pageSize=101", headers=root).status_code == 400
    assert site.put(MEMBERS + "/100.0/status", headers=root, json={"enabled": False}).status_code == 400
    assert site.post(MEMBERS, headers=root, json={}).status_code == 400
    assert site.post(MEMBERS, headers=root, json=candidate).status_code == 200


def test_recheck_permission_after_body_read(site, monkeypatch):
    root = login(site)
    manager_id = make_user(site, root, "members", [2])
    worker_id = make_user(site, root, "worker", [make_role(site, root, [QUERY])])
    manager = login(site, "members")
    original = Request.body

    async def revoke(request):
        body = await original(request)
        async with site.local.begin() as conn:
            await conn.execute(member_role.delete().where(member_role.c.member_id == manager_id))
        return body

    with monkeypatch.context() as patch:
        patch.setattr(Request, "body", revoke)
        result = site.put(f"{MEMBERS}/{worker_id}/status", headers=manager, json={"enabled": False})
    assert result.status_code == 403 and audits(site)[-1].status == 403
    assert site.tx(lambda c: c.scalar(sa.select(member.c.enabled).where(member.c.id == worker_id)))


def test_roles_members_and_strict_targets(site):
    root = login(site)
    permissions = "/api/admin/permissions"
    assert {p["code"] for p in site.get(permissions, headers=root).json()["data"]} == {QUERY, AGENT}
    make_role(site, root, ["system:user:list"], status=403)
    make_role(site, root, ["*:*:*"], status=403)
    make_role(site, root, ["business:unknown"], status=400)
    make_role(site, root, [QUERY, QUERY], status=400)
    role = make_role(site, root, [QUERY])
    make_role(site, root, [QUERY], status=409)
    make_user(site, root, "invalid", [role, 500], 400)
    make_user(site, root, "invalid", [], 400)
    make_user(site, root, "invalid", [1], 403)
    manager_id = make_user(site, root, "members", [2])
    roles_id = make_user(site, root, "roles", [3])
    manager = login(site, "members")
    roles = login(site, "roles")
    assert site.get(MEMBERS, headers=roles).status_code == 403
    assert site.get(ROLES, headers=manager).status_code == 403
    assert site.get(permissions, headers=roles).status_code == 200
    assert site.get(ROLES + "?pageNum=2&pageSize=2", headers=roles).json()["rows"][-1]["id"] == role
    assert site.get(MEMBERS + "?pageSize=101", headers=manager).status_code == 400
    options = site.get(MEMBERS + "/role-options", headers=manager).json()
    assert [r["id"] for r in options["rows"]] == [role]
    make_user(site, manager, "invalid", [3], 403)
    uid = make_user(site, manager, "worker", [role])
    make_user(site, manager, "worker", [role], 409)
    worker = login(site, "worker")
    assert site.get(MEMBERS, headers=worker).json()["errorCode"] == "AUTH.FORBIDDEN"
    rows = site.get(MEMBERS, headers=manager).json()
    assert rows["total"] == 4 and [r["read_only"] for r in rows["rows"]] == [True, True, True, False]
    for target in (1, manager_id, roles_id):
        assert site.put(f"{MEMBERS}/{target}/roles", headers=manager, json={"role_ids": []}).status_code == 403
        assert site.put(f"{MEMBERS}/{target}/status", headers=manager, json={"enabled": False}).status_code == 403
        assert site.put(f"{ROLES}/{target}/permissions", headers=roles, json={"permissions": []}).status_code == 403
    for target in (f"{uid}.0", "-1", "0", "1e0", "9223372036854775808"):
        result = site.put(f"{MEMBERS}/{target}/status", headers=manager, json={"enabled": False})
        assert result.status_code == 400 and audits(site)[-1].target_id is None
    assert site.put(f"{MEMBERS}/999/status", headers=root, json={"enabled": True}).status_code == 404
    path = f"{MEMBERS}/{uid}/roles"
    assert site.put(path, headers=manager, json={"role_ids": [999]}).status_code == 400
    assert site.get(EXAMPLE, headers=worker).status_code == 200
    assert site.put(path, headers=manager, json={"role_ids": []}).json()["data"]["roles"] == []
    assert audits(site)[-1].changes == {"added": [], "removed": [role]}
    assert site.get(EXAMPLE, headers=worker).status_code == 403
    assert site.put(path, headers=manager, json={"role_ids": [role]}).status_code == 200
    assert site.get(EXAMPLE, headers=worker).status_code == 200


def test_current_grants_and_ledger(site, monkeypatch):
    root = login(site)
    role = make_role(site, root, [AGENT, QUERY])
    make_user(site, root, "worker", [role])
    user = login(site, "worker")
    ref = reference(site, user)
    decision = partial(site.call, site.local.decide, **ref)
    query = partial(site.call, site.local.in_use, **ref, run_id="r1", invocation_id="i1")
    before = audits(site)
    assert before[-1].action == "agent:resolve"
    for target in ({"kind": "app"}, {"kind": "agent"}, TOOL, {**TOOL, "source": list(SOURCE)}, REUSE):
        assert decision(target=target) is None
    assert audits(site) == before
    for target in ({"kind": "app", "extra": 1}, {**TOOL, "source": ("remote", *SOURCE[1:])},
                   {**TOOL, "arguments": {"id": 1}}, {**TOOL, "initiator": "user"}, {**TOOL, "run_id": ""},
                   {**REUSE, "origin_run_id": None}, {**REUSE, "scope_ref": "other"}, {**REUSE, "arguments": {}}):
        with pytest.raises(PermissionError):
            decision(target=target)
    assert query() == [{"id": 1, "name": "晶圆载具定位治具"}]
    assert audits(site)[-1].invocation_id == "i1"
    items = [ledger.Tooling(9, "在用", "在用", "备用", "在用")]
    monkeypatch.setattr(ledger, "ledger", lambda: items)
    assert site.get(EXAMPLE, headers=user).json()["data"]["items"][0]["id"] == 9
    assert query() == []
    items.append(ledger.Tooling(10, "甲", "二车间", "在用", "张三"))
    assert query() == [{"id": 10, "name": "甲"}]
    path = f"{ROLES}/{role}/permissions"
    for codes in ([AGENT], [QUERY], [], [AGENT, QUERY]):
        assert site.put(path, headers=root, json={"permissions": codes}).status_code == 200
        assert site.get(EXAMPLE, headers=user).status_code == (200 if QUERY in codes else 403)
        assert decision(target={"kind": "app"}) is None
        if AGENT in codes:
            assert decision(target={"kind": "agent"}) is None
        else:
            with pytest.raises(PermissionError):
                decision(target={"kind": "agent"})
        if len(codes) < 2:
            for target in (TOOL, REUSE):
                with pytest.raises(PermissionError):
                    decision(target=target)
            with pytest.raises(PermissionError):
                query()
    assert query() == [{"id": 10, "name": "甲"}]
    with pytest.raises(PermissionError):
        query(invocation_id=ref["session_ref"])
    # No membership links still means a valid app login, with no assistant grants.
    assert site.put(f"{MEMBERS}/{ref['user_id']}/roles", headers=root, json={"role_ids": []}).status_code == 200
    assert decision(target={"kind": "app"}) is None
    with pytest.raises(PermissionError):
        decision(target={"kind": "agent"})
    assert audits(site)[-1].status == 403
    records = str(audits(site))
    for private in (ref["session_ref"], user["Authorization"][7:], ROOT["password"], "二车间", "晶圆载具定位治具"):
        assert private not in records


@pytest.mark.parametrize("operation", ["tool", "reuse", "in_use"])
def test_logout_before_grant(site, monkeypatch, operation):
    root = login(site)
    role = make_role(site, root, [AGENT])
    uid = make_user(site, root, "worker", [role])
    first, second = login(site, "worker"), login(site, "worker")
    a, b = reference(site, first), reference(site, second)
    fetch = Mock(wraps=ledger.ledger)
    monkeypatch.setattr(ledger, "ledger", fetch)
    action = "agent:tooling/in-use" if operation == "in_use" else "agent:decide"

    def invoke(ref):
        if operation == "in_use":
            return site.call(site.local.in_use, **ref, run_id="r1", invocation_id="i1")
        return site.call(site.local.decide, **ref, target=TOOL if operation == "tool" else REUSE)

    for ref in (a, b):
        with pytest.raises(PermissionError):
            invoke(ref)
        assert audits(site)[-1].status == 403

    async def logout_and_grant(_driver):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=site.app), base_url=WEB["Origin"]) as client:
            assert (await client.post(LOGOUT, headers=first)).status_code == 204
            assert (await client.get(ME, headers=first)).status_code == 401
            result = await client.put(f"{ROLES}/{role}/permissions", headers=root,
                                      json={"permissions": [AGENT, QUERY]})
            assert result.status_code == 200

    original = service.Access.lookup

    def interleave(access, conn, **kwargs):
        row = original(access, conn, **kwargs)
        if kwargs.get("reference") == a["session_ref"]:
            conn.connection.dbapi_connection.run_async(logout_and_grant)
        return row

    before = len(audits(site))
    with monkeypatch.context() as patch:
        patch.setattr(service.Access, "lookup", interleave)
        with pytest.raises(PermissionError):
            invoke(a)
    records = audits(site)[before:]
    assert [(r.action, r.status) for r in records] == [
        ("logout", 204), ("me", 401), ("setPermissions", 200), (action, 401),
    ]
    assert records[-1].actor_id == uid
    with pytest.raises(PermissionError):
        invoke(a)
    fetch.assert_not_called()
    assert site.get(ME, headers=second).status_code == 200
    result = invoke(b)
    assert result == ([{"id": 1, "name": "晶圆载具定位治具"}] if operation == "in_use" else None)
    assert fetch.call_count == int(operation == "in_use")
    assert audits(site)[-1].status == 200


def test_fixed_expiry_and_original_reference(site, monkeypatch):
    clock = service.now()
    monkeypatch.setattr(service, "now", lambda: clock)
    first, second = login(site), login(site)
    a, b = reference(site, first), reference(site, second)
    assert a != b
    assert site.get(ME, headers={"Authorization": "Bearer " + a["session_ref"]}).status_code == 401
    for binding in (replace(site.settings, app_id="other"), replace(site.settings, environment="local")):
        with pytest.raises(PermissionError):
            site.call(LocalClient(binding, site.local.begin).decide, **a, target=TOOL)
    with pytest.raises(PermissionError):
        site.call(site.local.decide, user_id="2", session_ref=b["session_ref"], target=TOOL)
    assert site.post(LOGOUT, headers=first).status_code == 204
    with pytest.raises(PermissionError):
        site.call(site.local.decide, **a, target=TOOL)
    clock += service.timedelta(hours=71)
    for seconds in (3600, 1200, 1):
        assert site.get(ME, headers=second).json()["expires_in"] == seconds
        assert site.call(site.local.decide, **b, target=TOOL) is None
        clock += service.timedelta(seconds={3600: 2400, 1200: 1199, 1: 1}[seconds])
    assert site.get(ME, headers=second).status_code == 401
    with pytest.raises(PermissionError):
        site.call(site.local.decide, **b, target=TOOL)


def test_disabled_member_signing_race(site, monkeypatch):
    root = login(site)
    uid = make_user(site, root, "worker", [make_role(site, root, [AGENT, QUERY])])
    first, second = login(site, "worker"), login(site, "worker")
    original = reference(site, first)
    path = f"{MEMBERS}/{uid}/status"
    for enabled in (False, False, True):
        assert site.put(path, headers=root, json={"enabled": enabled}).status_code == 200
        assert site.get(ME, headers=first).status_code == site.get(ME, headers=second).status_code == 401
    assert site.tx(lambda c: c.scalar(sa.select(member.c.session_version).where(member.c.id == uid))) == 2
    renewed = login(site, "worker")
    with pytest.raises(PermissionError):
        site.call(site.local.decide, **original, target=TOOL)
    assert site.get(ME, headers=renewed).status_code == 200
    original_tx = service.transaction

    async def interleave(begin, operation, *args):
        if operation is service._issue:
            async with begin() as conn:
                await conn.execute(member.update().where(member.c.id == uid).values(
                    session_version=member.c.session_version + 1))
        return await original_tx(begin, operation, *args)

    monkeypatch.setattr(service, "transaction", interleave)
    assert site.post(LOGIN, json={**ROOT, "username": "worker"}).status_code == 401
    assert site.get(ME, headers=renewed).status_code == 401


def test_switch_and_rollback(site, monkeypatch, caplog):
    root = login(site)
    uid = make_user(site, root, "worker", [make_role(site, root, [QUERY])])
    other = {**ROOT, "username": "worker"}
    assert site.post(LOGIN, headers=WEB, json=ROOT).status_code == 200
    old = {"Cookie": site.settings.cookie_name + "=" + site.cookies[site.settings.cookie_name]}
    assert site.post(LOGIN, headers=WEB, json={**other, "password": "incorrect"}).status_code == 401
    assert site.get(ME).json()["user"]["id"] == 1
    assert site.post(LOGIN, headers={**WEB, "X-Request-ID": "switch"}, json=other).status_code == 200
    assert site.get(ME).json()["user"]["id"] == uid
    assert site.get(ME, headers=old).status_code == 401
    assert [(r.action, r.actor_id) for r in audits(site) if r.request_id == "switch"] == [("logout", 1), ("login", uid)]
    original = service.Access.record

    def fail_success(self, conn, status=200):
        if self.action in ("login", "setStatus") and status < 400:
            raise RuntimeError("private-store-detail")
        original(self, conn, status)

    monkeypatch.setattr(service.Access, "record", fail_success)
    result = site.post(LOGIN, headers=WEB, json=ROOT)
    assert result.status_code == 500 and result.json()["error"]["code"] == "internal_error"
    assert site.get(ME).status_code == 401
    assert site.tx(lambda c: c.scalar(sa.select(sa.func.count()).select_from(sessions))) == 3
    site.cookies.clear()
    response = site.put(f"{MEMBERS}/{uid}/status", headers=root, json={"enabled": False})
    assert response.status_code == 500 and response.json()["errorCode"] == "SYSTEM.INTERNAL_ERROR"
    assert site.tx(lambda c: c.scalar(sa.select(member.c.enabled).where(member.c.id == uid)))
    assert audits(site)[-1].status == 500
    assert "private-store-detail" not in result.text + response.text + caplog.text


def test_store_failure(site):
    def fail():
        raise RuntimeError("private-store-detail")

    api = login(site)
    ref = reference(site, api)
    site.app.state.business_transaction = fail
    assert site.get(ME, headers=api).json()["error"]["code"] == "internal_error"
    with pytest.raises(RuntimeError, match="^Application unavailable$"):
        site.call(LocalClient(site.settings, fail).decide, **ref, target=TOOL)


def test_extension_cannot_override_management():
    from app.business.light_extensions import query

    for field, value in (("name", "login"), ("name", "../admin"), ("name", "members"),
                         ("permission", AGENT), ("permission", "system:user:edit"), ("permission", "*:*:*")):
        with pytest.raises(ValueError):
            build_router(replace(load_settings(ENV), query=replace(query, **{field: value})))


def test_application_without_example_retains_identity():
    settings = replace(load_settings(ENV), query=None)
    app = FastAPI()
    app.include_router(build_router(settings), prefix="/api")
    paths = app.openapi()["paths"]
    assert LOGIN in paths and MEMBERS in paths and EXAMPLE not in paths


@pytest.mark.parametrize("site", [{"extension": {"name": "reports", "permission": "business:reports:read",
                                                 "read": lambda: {"items": []}}}], indirect=True)
def test_replacement_uses_same_auth_and_audit(site):
    root = login(site)
    endpoint = "/api/business/reports"
    assert site.get(EXAMPLE, headers=root).status_code == 404
    assert site.get(endpoint).status_code == 401
    make_role(site, root, [QUERY], status=400)
    role = make_role(site, root, [AGENT])
    make_user(site, root, "worker", [role])
    user = login(site, "worker")
    assert site.get(endpoint, headers=user).status_code == 403
    assert audits(site)[-1].action == "reports" and audits(site)[-1].status == 403
    assert site.put(f"{ROLES}/{role}/permissions", headers=root,
                    json={"permissions": ["business:reports:read"]}).is_success
    assert site.get(endpoint, headers=user).json()["data"] == {"items": []}
    assert audits(site)[-1].action == "reports" and audits(site)[-1].status == 200
    assert site.get(MEMBERS, headers=user).status_code == 403
