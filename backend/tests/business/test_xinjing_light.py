"""X1–X6 with in-memory storage and ephemeral keys. No deployed frontend or provider."""
import re
from datetime import timedelta
from functools import partial
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import jwt
import pytest
import sqlalchemy as sa
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import create_async_engine

from app.business.light import LocalClient, api, build_router, load_settings, service, xinjing, xinjing_ticket
from app.business.light.db import identities, member, member_role, role_permission, sessions, ticket_jtis
from app.business.light.security import hash_password
from .test_light_application import (
    AGENT, ENV, EXAMPLE, LOGIN, LOGOUT, ME, MEMBERS, QUERY, ROOT, WEB, audits, login, make_role, make_user, reference,
)

ENTRY = "/api/xinjing/entry"
IDENTITIES = "/api/admin/xinjing/identities"
SUB = "employee-private-17"
PASSWORD = "/api/auth/password"
LIMIT_SUB = "工" * 341 + "a"


@pytest.fixture(scope="module")
def key():
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


@pytest.fixture
def site(key, request):
    config = SimpleNamespace(entry_enabled=True, public_key=key.public_key(), kid="workshop", audience="workshop",
                             resource_code="line", first_visit="pending", base_role_key=None, local_member_ids={1})
    from app.business.light_extensions import query

    settings = load_settings({**ENV, **getattr(request, "param", {})}, query=query)
    settings = SimpleNamespace(**{**vars(settings), "xinjing": config, "cookie_name": settings.cookie_name})
    engine = create_async_engine("sqlite+aiosqlite://", execution_options={"schema_translate_map": {"light_app": None}})
    app = FastAPI()
    app.state.business_transaction = engine.begin
    app.include_router(build_router(settings), prefix="/api")

    async def transaction(action):
        async with engine.begin() as conn:
            return await conn.run_sync(action)

    def init(conn):
        from app.business.light.db import v1, v2

        v1.install(conn)
        v2.install(conn)
        v2.install_ticket_cleanup(conn)
        conn.execute(member.insert().values(username=ROOT["username"], display_name="首管",
                                            password_hash=hash_password(ROOT["password"])))
        conn.execute(member_role.insert().values(member_id=1, role_id=1))

    with TestClient(app, base_url=WEB["Origin"], follow_redirects=False) as client:
        client.settings = settings
        client.config = config
        client.local = LocalClient(settings, engine.begin)
        client.call = lambda fn, *args, **kwargs: client.portal.call(partial(fn, *args, **kwargs))
        client.tx = lambda fn: client.call(transaction, fn)
        try:
            client.tx(init)
            yield client
        finally:
            client.call(engine.dispose)


def ticket(key, sub=SUB, *, headers=None, **changes):
    now = int(service.now().timestamp())
    claims = dict(iss="xinjing", sub=sub, aud="workshop", resource_code="line", iat=now, exp=now + 60, jti=uuid4().hex)
    return jwt.encode({**claims, **changes}, key, algorithm="RS256",
                      headers={"typ": "xj-app+jwt", "kid": "workshop", **(headers or {})})


def enter(site, token, outcome, **kwargs):
    result = site.get(ENTRY, params={"xj_token": token, "user": "ignored", "dept": "ignored"}, **kwargs)
    base = site.settings.cookie_path.removesuffix("api")
    path = "app#xj-entered" if outcome == "entered" else "login#xj-" + outcome
    assert result.status_code == 303 and result.headers["location"] == base + path
    assert result.headers["cache-control"] == "no-store" and result.headers["referrer-policy"] == "no-referrer"
    assert ("set-cookie" in result.headers) == (outcome == "entered")
    assert not result.content
    return result


def test_pending_provision_and_reenter(site, key):
    admin = login(site)
    role = make_role(site, admin, [QUERY, AGENT])
    for _ in range(2):
        enter(site, ticket(key), "pending")
    page = site.get(IDENTITIES, headers=admin).json()
    assert page["total"] == 1 and SUB not in str(page)
    row, = page["rows"]
    assert set(row) == {"id", "subject_hint", "first_seen_at"} and row["first_seen_at"].endswith("Z")
    assert site.get(MEMBERS, headers=admin).json()["total"] == 1
    assert site.tx(lambda c: c.scalar(sa.select(sa.func.count()).select_from(sessions))) == 1
    body = dict(pending_id=row["id"], expected_sub=SUB, display_name="韩梅", role_ids=[role])
    response = site.post(IDENTITIES, headers=admin, json=body)
    assert response.status_code == 200 and SUB not in response.text
    user = response.json()["data"]
    assert user["username"].startswith("xj-") and len(user["username"]) <= 30
    linked, created = audits(site)[-2:]
    assert (linked.action, linked.target_id, linked.changes) == (
        "linkXinjingIdentity", user["id"], {"identity_id": row["id"]},
    )
    assert (created.action, created.target_id) == ("createMember", user["id"])
    assert site.get(IDENTITIES, headers=admin).json()["rows"] == []
    assert site.post(IDENTITIES, headers=admin, json=body).status_code == 409
    enter(site, ticket(key), "entered")
    assert site.get(ME).json()["user"]["id"] == user["id"]
    assert site.get(EXAMPLE).status_code == 200
    assert site.call(site.local.in_use, **reference(site, cookie(site)), run_id="r", invocation_id="i")
    assert SUB not in str(audits(site))


def cookie(site):
    name = site.settings.cookie_name
    return {"Cookie": name + "=" + site.cookies[name]}


def provision(site, headers, rid, sub=SUB):
    body = dict(sub=sub, display_name="韩梅", role_ids=[rid])
    result = site.post(IDENTITIES, headers=headers, json=body)
    assert result.status_code == 200, result.text
    return result.json()["data"]


def count(site, table):
    return site.tx(lambda c: c.scalar(sa.select(sa.func.count()).select_from(table)))


def test_single_use_ticket_preserves_first_session(site, key, monkeypatch):
    now = service.now().replace(microsecond=0)
    monkeypatch.setattr(service, "now", lambda: now)
    admin = login(site)
    user = provision(site, admin, make_role(site, admin, [QUERY]))
    jti = "工" * 170 + "ab"
    token = ticket(key, jti=jti)
    assert xinjing_ticket.verify(site.config, token, now) == SUB
    assert xinjing_ticket.verify_ticket(site.config, token, now) == (SUB, jti, now + timedelta(seconds=60))
    enter(site, token, "entered")
    original = cookie(site)
    replay = enter(site, token, "error")
    record = audits(site)[-1]
    assert (record.action, record.status, record.request_id) == ("xinjingEntry", 400, replay.headers["x-request-id"])
    assert jti not in str(record) and token not in str(record)
    enter(site, ticket(key, "different-subject", jti=jti), "error")
    assert count(site, identities) == 1 and count(site, sessions) == 2
    assert cookie(site) == original and site.get(ME).json()["user"]["id"] == user["id"]
    row = site.tx(lambda c: c.execute(sa.select(ticket_jtis)).one())
    assert (row.app_id, row.environment, row.issuer, row.jti) == (
        site.settings.app_id, site.settings.environment, "xinjing", jti,
    )
    assert service._utc(row.consumed_at) == now and service._utc(row.expires_at) == now + timedelta(seconds=60)


def test_ticket_consumed_before_denied_resolution(site, key):
    site.config.first_visit = "prelinked"
    token = ticket(key)
    enter(site, token, "denied")
    assert audits(site)[-1].status == 403
    enter(site, token, "error")
    assert audits(site)[-1].status == 400
    assert count(site, ticket_jtis) == 1 and count(site, sessions) == 0


def test_replay_waiting_past_expiry_fails_after_concurrent_cleanup(site, key, monkeypatch):
    now = service.now().replace(microsecond=0)
    clock = Mock(return_value=now)
    monkeypatch.setattr(service, "now", clock)
    token = ticket(key)
    enter(site, token, "pending")
    original = xinjing.transaction

    async def delayed(begin, operation, *args):
        if operation is xinjing._consume_ticket:
            clock.return_value = now + timedelta(seconds=60)
            await original(begin, service.purge_expired, ticket_jtis, site.settings, clock.return_value)
        return await original(begin, operation, *args)

    monkeypatch.setattr(xinjing, "transaction", delayed)
    enter(site, token, "error")
    assert audits(site)[-1].status == 400 and count(site, ticket_jtis) == 0


def test_ticket_entry_purges_bounded_expired_jtis_in_scope(site, key, monkeypatch):
    now = service.now().replace(microsecond=0)
    monkeypatch.setattr(service, "now", lambda: now)
    base = dict(app_id=site.settings.app_id, environment=site.settings.environment,
                issuer="xinjing", consumed_at=now - timedelta(minutes=1), expires_at=now)
    rows = [dict(base, jti=f"expired-{i}") for i in range(129)]
    rows.extend([dict(base, app_id="other", jti="expired-0"), dict(base, environment="local", jti="expired-0")])
    site.tx(lambda c: c.execute(ticket_jtis.insert(), rows))
    enter(site, ticket(key, jti="first"), "pending")
    assert count(site, ticket_jtis) == 1 + 2 + 1
    enter(site, ticket(key, jti="second"), "pending")
    assert sorted(site.tx(lambda c: c.scalars(sa.select(ticket_jtis.c.jti)).all())) == [
        "expired-0", "expired-0", "first", "second",
    ]


@pytest.mark.parametrize("invalid", [LIMIT_SUB + "b", " " + SUB, SUB + "\t", "\u3000" + SUB, SUB + "\x00", ""],
                         ids=["1025-bytes", "leading", "trailing", "unicode", "nul", "empty"])
def test_subject_rejection(site, key, invalid):
    admin = login(site)
    rid = make_role(site, admin, [QUERY])
    reply = site.post(IDENTITIES, headers=admin, json=dict(sub=invalid, display_name="韩梅", role_ids=[rid]))
    assert reply.status_code == 400
    enter(site, ticket(key, invalid), "error")
    assert audits(site)[-1].status == 400
    assert count(site, identities) == 0
    assert count(site, member) == count(site, member_role) == count(site, sessions) == 1


def test_subject_exact_match_and_limits(site, key):
    assert len(LIMIT_SUB.encode("utf-8")) == 1024
    admin = login(site)
    rid = make_role(site, admin, [QUERY])
    enter(site, ticket(key, LIMIT_SUB), "pending")
    row, = site.get(IDENTITIES, headers=admin).json()["rows"]
    body = dict(pending_id=row["id"], display_name="韩梅", role_ids=[rid])
    for mismatch in (LIMIT_SUB + "b", " " + LIMIT_SUB, LIMIT_SUB + "\t"):
        result = site.post(IDENTITIES, headers=admin, json=dict(body, expected_sub=mismatch))
        assert result.status_code == 409 and audits(site)[-1].target_id == row["id"]
    assert site.post(IDENTITIES, headers=admin, json=dict(body, expected_sub=LIMIT_SUB)).status_code == 200
    prelinked = "a" + "工" * 341
    user = provision(site, admin, rid, prelinked)
    enter(site, ticket(key, prelinked), "entered")
    assert site.get(ME).json()["user"]["id"] == user["id"]
    assert site.tx(lambda c: c.scalars(sa.select(identities.c.subject).order_by(identities.c.id)).all()) == [
        LIMIT_SUB, prelinked,
    ]


def test_subject_export():
    from scripts.export_application import application_schema

    props = application_schema("xinjing")["components"]["schemas"]["LinkIdentity"]["properties"]
    sub = props["sub"]
    assert sub["minLength"] == 1 and sub["x-max-utf8-bytes"] == 1024
    assert "maxLength" not in sub and re.search(sub["pattern"], "a b")
    for invalid in (" a", "a\n", "\u3000a", "a\x00b"):
        assert not re.search(sub["pattern"], invalid)
    assert all(term in sub["description"] for term in ("1024", "UTF-8", "首尾空白", "NUL"))
    assert "409" in props["expected_sub"]["description"]
    assert {"pattern", "x-max-utf8-bytes", "maxLength"}.isdisjoint(props["expected_sub"])


@pytest.mark.parametrize("pending", [True, False])
@pytest.mark.parametrize("create", [True, False])
def test_link_rejection_target(site, monkeypatch, pending, create):
    admin = login(site)
    rid = make_role(site, admin, [QUERY])
    site.tx(lambda c: c.execute(member.insert().values(
        id=100, username="existing", display_name="已有", password_hash="unused",
    )))
    body = dict(sub=SUB)
    if pending:
        site.tx(lambda c: c.execute(identities.insert().values(
            id=100, issuer="xinjing", subject=SUB, first_seen_at=service.now(),
        )))
        body = dict(pending_id=100, expected_sub=SUB)
    if create:
        body.update(display_name="韩梅", role_ids=[rid])
        original = service.Access.record
        attempted = []

        def fail(self, conn, status=200):
            if self.action == "linkXinjingIdentity" and status == 200:
                attempted.append(self.target)
                raise RuntimeError("private detail")
            original(self, conn, status)

        monkeypatch.setattr(service.Access, "record", fail)
    else:
        body["member_id"] = 987
    reply = site.post(IDENTITIES, headers=admin, json=body)
    if create:
        assert attempted == [101]
    record = audits(site)[-1]
    assert reply.status_code == record.status == (500 if create else 409)
    assert record.target_id == (100 if pending else None)
    assert record.actor_id == 1 and not record.changes and SUB not in str(record)
    assert count(site, member) == 2 and count(site, identities) == int(pending)
    assert count(site, member_role) == 1


def test_pending_race_and_exact_match(site, key, monkeypatch):
    admin = login(site)
    rid = make_role(site, admin, [QUERY])
    original = xinjing._register

    def interleave(conn, subject):
        # The initial read missed a concurrent registration that wins before INSERT.
        assert original(conn, subject)
        return original(conn, subject)

    with monkeypatch.context() as patch:
        patch.setattr(xinjing, "_register", interleave)
        enter(site, ticket(key), "pending")
    other = "other-private-17"
    enter(site, ticket(key, other), "pending")
    pages = [site.get(IDENTITIES, params=dict(pageNum=n, pageSize=1), headers=admin).json() for n in (1, 2)]
    a, b = [p["rows"][0] for p in pages]
    assert a["id"] != b["id"] and a["subject_hint"] == b["subject_hint"] and pages[0]["total"] == 2
    body = dict(pending_id=a["id"], expected_sub=other, display_name="韩梅", role_ids=[rid])
    for wrong in (other, " " + SUB):
        result = site.post(IDENTITIES, headers={**admin, "X-Request-ID": SUB}, json={**body, "expected_sub": wrong})
        assert result.status_code == 409 and SUB not in result.text
        record = audits(site)[-1]
        assert (record.actor_id, record.target_id, record.status, record.changes) == (1, a["id"], 409, None)
    assert site.post(IDENTITIES, headers=admin, json=dict(sub=SUB, member_id=1)).status_code == 409
    assert SUB not in str(audits(site)) and other not in str(audits(site))
    assert count(site, member) == count(site, member_role) == 1
    original_audit = service.Access.record

    def fail(self, conn, status=200):
        if self.action == "linkXinjingIdentity" and status == 200:
            raise RuntimeError("private detail")
        original_audit(self, conn, status)

    body["expected_sub"] = SUB
    with monkeypatch.context() as patch:
        patch.setattr(service.Access, "record", fail)
        assert site.post(IDENTITIES, headers=admin, json=body).status_code == 500
    assert count(site, member) == count(site, member_role) == 1
    assert site.get(IDENTITIES, headers=admin).json()["total"] == 2
    assert site.post(IDENTITIES, headers=admin, json=body).status_code == 200


def test_prelink_and_sources(site, key):
    admin = login(site)
    rid = make_role(site, admin, [QUERY])
    uid = make_user(site, admin, "周琳", [rid])
    site.config.local_member_ids.add(uid)
    original = login(site, "周琳")
    before = site.get(ME, headers=original).json()["user"]
    external = provision(site, admin, rid, "external")
    site.config.first_visit = "prelinked"
    enter(site, ticket(key, user="周琳", dept="周琳"), "denied")
    assert count(site, identities) == 1
    assert site.post(IDENTITIES, headers=admin, json=dict(sub=SUB, member_id=uid)).status_code == 200
    assert site.post(IDENTITIES, headers=admin, json=dict(sub="lost", member_id=uid)).status_code == 409
    assert count(site, identities) == 2
    assert site.get(ME, headers=login(site, "周琳")).json()["user"] == before
    results = site.get(IDENTITIES, headers=admin, params={"member_ids": [1, uid, external["id"], 999]}).json()
    assert results["total"] == 3 and SUB not in str(results)
    assert [r["source"] for r in results["rows"]] == ["local", "both", "xinjing"]
    assert "subject_hint" not in results["rows"][0]
    assert site.get(IDENTITIES, headers=admin, params={"member_ids": [999]}).json()["rows"] == []
    for ids in ([1, 1], [0], ["2.0"], list(range(1, 102))):
        assert site.get(IDENTITIES, headers=admin, params={"member_ids": ids}).status_code == 400
    enter(site, ticket(key), "entered")
    assert site.get(ME).json()["user"] == before
    assert site.get(ME, headers={**original, "Cookie": ""}).json()["user"] == before


def test_link_input_and_authorization(site, key):
    admin = login(site)
    rid = make_role(site, admin, [QUERY])
    uid = make_user(site, admin, "worker", [rid])
    manager = make_user(site, admin, "manager", [2])
    site.config.local_member_ids.update([uid, manager])
    ordinary = login(site, "worker")
    editor = login(site, "manager")
    assert site.get(IDENTITIES, headers=ordinary).status_code == 403
    assert site.post(IDENTITIES, headers=ordinary, content=b"bad").status_code == 403
    make_user(site, admin, "xj-reserved", [rid], status=400)
    base = dict(sub=SUB, member_id=uid)
    new = dict(sub=SUB, display_name="韩梅", role_ids=[rid])
    for body in [
        {}, dict(member_id=uid, pending_id=1), {**base, "expected_sub": SUB}, {**base, "pending_id": 1},
        {**base, "role_ids": [rid]}, {**base, "display_name": "韩梅"}, {**base, **new},
        {**base, "password": ROOT["password"]}, {**base, "admin": True}, {**base, "sub": " "},
        {**new, "role_ids": []}, {**new, "role_ids": [999]}, {**new, "member_id": None},
    ]:
        assert site.post(IDENTITIES, headers=admin, json=body).status_code == 400
    for mid in (1, manager):
        for actor in (admin, editor):
            assert site.post(IDENTITIES, headers=actor, json=dict(sub=SUB, member_id=mid)).status_code == 403
    for role_id in (1, 2, 3):
        assert site.post(IDENTITIES, headers=admin, json={**new, "role_ids": [role_id]}).status_code == 403
    assert site.put(f"{MEMBERS}/{uid}/status", headers=admin, json={"enabled": False}).status_code == 200
    assert site.post(IDENTITIES, headers=editor, json=base).status_code == 409
    assert count(site, identities) == 0
    site.tx(lambda c: c.execute(role_permission.delete().where(role_permission.c.code == "system:user:add")))
    assert site.post(IDENTITIES, headers=editor, json=new).status_code == 403
    assert site.post(LOGIN, headers=WEB, json=ROOT).status_code == 200
    assert site.post(IDENTITIES, json=new).status_code == 403
    assert site.post(IDENTITIES, headers={**WEB, "Origin": "https://else.test"}, json=new).status_code == 403
    assert site.post(IDENTITIES, headers=WEB, json=new).status_code == 200


def test_pending_target_claimed_after_precheck(site, key, monkeypatch):
    admin = login(site)
    rid = make_role(site, admin, [QUERY])
    uid = make_user(site, admin, "周琳", [rid])
    enter(site, ticket(key), "pending")
    row, = site.get(IDENTITIES, headers=admin).json()["rows"]
    original = api.transaction

    async def race(begin, operation, *args):
        if operation is xinjing.link:
            async with begin() as conn:
                await conn.execute(identities.insert().values(
                    issuer="xinjing", subject="first-claim", first_seen_at=service.now(), member_id=uid,
                ))
        return await original(begin, operation, *args)

    monkeypatch.setattr(api, "transaction", race)
    body = dict(member_id=uid, pending_id=row["id"], expected_sub=SUB)
    assert site.post(IDENTITIES, headers=admin, json=body).status_code == 409
    assert site.get(IDENTITIES, headers=admin).json()["rows"] == [row]
    assert site.tx(lambda c: c.scalar(sa.select(identities.c.subject).where(
        identities.c.member_id == uid))) == "first-claim"
    monkeypatch.setattr(api, "transaction", original)
    other = make_user(site, admin, "worker", [rid])
    assert site.post(IDENTITIES, headers=admin, json={**body, "member_id": other}).status_code == 200
    enter(site, ticket(key), "entered")
    assert site.get(ME).json()["user"]["id"] == other


def test_optional_schemas_and_unselected_routes(site):
    schemas = site.app.openapi()["components"]["schemas"]
    for name in ("PendingPage", "SourcePage"):
        assert schemas[name]["properties"]["rows"].get("minItems", 0) == 0
    link = schemas["LinkIdentity"]
    assert not link["additionalProperties"]
    for group in link["allOf"]:
        first, second = group["oneOf"]
        for choice, other in ((first, second), (second, first)):
            assert {r["required"][0] for r in choice["not"]["anyOf"]} == set(other["required"])
    plain = FastAPI()
    from app.business.light_extensions import query
    plain.include_router(build_router(load_settings(ENV, query=query)), prefix="/api")
    paths = plain.openapi()["paths"]
    assert ENTRY not in paths and IDENTITIES not in paths and len(paths) == 12
    assert sum(map(len, paths.values())) == 14


def test_switch_preserves_only_unrelated_sessions(site, key):
    api = login(site)
    device = reference(site, api)
    rid = make_role(site, api, [QUERY])
    user = provision(site, api, rid)
    path = f"{MEMBERS}/{user['id']}/status"
    assert site.post(LOGIN, json=ROOT, headers=WEB).status_code == 200
    old = reference(site, cookie(site))
    enter(site, ticket(key, "pending"), "pending")
    site.config.first_visit = "prelinked"
    enter(site, ticket(key, "unknown"), "denied")
    enter(site, "bad", "error")
    assert site.put(path, headers=WEB, json={"enabled": False}).status_code == 200
    enter(site, ticket(key), "disabled")
    assert site.get(ME).json()["user"]["id"] == 1
    assert site.put(path, headers=WEB, json={"enabled": True}).status_code == 200
    enter(site, ticket(key), "entered")
    assert site.get(ME).json()["user"]["id"] == user["id"]
    with pytest.raises(PermissionError):
        site.call(site.local.decide, **old, target={"kind": "app"})
    site.call(site.local.decide, **device, target={"kind": "app"})
    assert site.post(LOGOUT, headers=WEB).status_code == 204
    assert site.get(ME).status_code == 401
    site.call(site.local.decide, **device, target={"kind": "app"})


@pytest.mark.parametrize("failure", ["logout", "xinjingEntry", "version"])
def test_committed_revocation(site, key, monkeypatch, failure):
    admin = login(site)
    user = provision(site, admin, make_role(site, admin, [QUERY]))
    assert site.post(LOGIN, headers=WEB, json=ROOT).status_code == 200
    original = service.Access.record

    def fail(self, conn, status=200):
        if self.action == failure and status < 400:
            raise RuntimeError("private detail")
        if self.action == "logout" and failure == "version":
            conn.execute(member.update().where(member.c.id == user["id"]).values(session_version=2))
        original(self, conn, status)

    monkeypatch.setattr(service.Access, "record", fail)
    enter(site, "bad", "error")
    assert audits(site)[-1].status == 400
    token = ticket(key)
    reply = enter(site, token, "error")
    record = audits(site)[-1]
    assert record.status == (403 if failure == "version" else 500)
    assert record.action == "xinjingEntry" and record.request_id == reply.headers["x-request-id"]
    assert all(value not in str(record) + str(reply.headers) for value in (SUB, token, "private detail"))
    assert count(site, sessions) == 2
    assert site.get(ME).status_code == (200 if failure == "logout" else 401)


def test_base_role_and_fixed_lifetime(site, key, monkeypatch):
    start = service.now().replace(microsecond=0)
    clock = Mock(return_value=start)
    monkeypatch.setattr(service, "now", clock)
    admin = login(site)
    rid = make_role(site, admin, [QUERY])
    site.config.first_visit = "base_role"
    for bad in ("absent", "admin", "member-manager", "role-manager"):
        site.config.base_role_key = bad
        enter(site, ticket(key), "denied")
        record = audits(site)[-1]
        assert record.status == 403 and record.target_id is None
    site.config.base_role_key = "viewer"
    for bad in ("system:user:edit", "*:*:*"):
        site.tx(lambda c: c.execute(role_permission.insert().values(role_id=rid, code=bad)))
        enter(site, ticket(key), "denied")
        site.tx(lambda c: c.execute(role_permission.delete().where(role_permission.c.role_id == rid,
                                                                   role_permission.c.code == bad)))
    assert count(site, identities) == 0 and count(site, member) == 1
    token = ticket(key)
    enter(site, token, "entered")
    uid = site.get(ME).json()["user"]["id"]
    clock.return_value = start + timedelta(seconds=60)
    enter(site, token, "error")
    assert site.get(ME).json()["expires_in"] == 72 * 3600 - 60
    api = {**admin, "Cookie": ""}
    assert site.put(f"{MEMBERS}/{uid}/roles", headers=api, json={"role_ids": []}).status_code == 200
    assert site.get(EXAMPLE).status_code == 403
    enter(site, ticket(key), "entered")
    assert site.get(ME).json()["user"]["roles"] == []
    assert count(site, member) == 2
    for enabled in (False, True):
        assert site.put(f"{MEMBERS}/{uid}/status", headers=api, json={"enabled": enabled}).status_code == 200
        assert site.get(ME).status_code == 401
    enter(site, ticket(key), "entered")
    clock.return_value += timedelta(hours=72)
    assert site.get(ME).status_code == 401


@pytest.mark.parametrize("site", [{"APP_ENV": e} for e in ("local", "test", "production")], indirect=True)
def test_password_admission(site, key, monkeypatch):
    admin = login(site)
    rid = make_role(site, admin, [QUERY])
    uid = make_user(site, admin, "worker", [rid])
    user = provision(site, admin, rid)
    site.config.local_member_ids.add(user["id"])
    entered = enter(site, ticket(key), "entered")
    assert "HttpOnly" in entered.headers["set-cookie"]
    assert ("Secure" in entered.headers["set-cookie"]) == (site.settings.environment == "production")
    change = dict(old_password=ROOT["password"], new_password="different-sample")
    verify = Mock(wraps=service.verify_password)
    monkeypatch.setattr(service, "verify_password", verify)
    assert site.put(PASSWORD, headers=WEB, json=change).status_code == 401
    site.cookies.clear()
    assert site.post(LOGIN, json={**ROOT, "username": user["username"]}).status_code == 401
    verify.assert_not_called()
    site.config.entry_enabled = False
    enter(site, ticket(key), "error")
    local = {**ROOT, "username": "worker"}
    allowed = site.settings.environment == "local"
    for headers in ({}, WEB):
        assert site.post(LOGIN, json=local, headers=headers).status_code == (200 if allowed else 401)
    if not allowed:
        verify.assert_not_called()
    site.config.local_member_ids.add(uid)
    assert site.post(LOGIN, json=local, headers=WEB).status_code == 200
    site.config.local_member_ids.remove(uid)
    assert site.put(PASSWORD, headers=WEB, json=change).status_code == (204 if allowed else 401)


@pytest.mark.parametrize("site", [{"AUTH_COOKIE_PATH": "/tools/api"}], indirect=True)
def test_navigation_and_claims(site, key, caplog):
    other = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    now = int(service.now().timestamp())
    for invalid in [
        ticket(other), ticket(key, headers={"kid": "different"}), ticket(key, headers={"typ": "JWT"}),
        ticket(key, headers={"crit": ["external"]}), ticket(key, iss="elsewhere"), ticket(key, sub=" "),
        ticket(key, jti=""), ticket(key, jti=" left"), ticket(key, jti="right\u3000"), ticket(key, jti="a\x00b"),
        ticket(key, jti="工" * 171), ticket(key, exp=2**63 - 1), ticket(key, exp=now),
        ticket(key, iat=now + 3600), ticket(key, iat=True),
        jwt.encode({"sub": SUB}, key, algorithm="RS256", headers={"typ": "xj-app+jwt", "kid": "workshop"}),
        ticket(key, exp=str(now + 3600)), ticket(key, aud=["workshop"]), ticket(key, aud="other"),
        ticket(key, resource_code="untrusted"), ticket(key, nbf=now + 3600), "x" * 8193,
        jwt.encode({"sub": SUB}, "temporary-simulation-only-secret-42", algorithm="HS256"),
    ]:
        enter(site, invalid, "error")
    token = ticket(key)
    name = site.settings.cookie_name
    for headers in [
        {"Sec-Fetch-Mode": "cors"}, {"Sec-Fetch-Dest": "image"}, {"Sec-Purpose": "prefetch"},
        {"Purpose": "prerender"}, {"Authorization": "Bearer old"}, {"Cookie": f"{name}=a; {name}=b"},
    ]:
        enter(site, token, "error", headers=headers)
    for params in [{}, {"xj_token": ""}, {"xj_token": [token, token]}]:
        response = site.get(ENTRY, params=params)
        assert response.status_code == 303 and response.headers["location"] == "/tools/login#xj-error"
    for path in (ENTRY + "/", ENTRY.replace("entry", "%65ntry")):
        assert site.get(path, params={"xj_token": token}).headers["location"] == "/tools/login#xj-error"
    assert site.post(ENTRY, params={"xj_token": token}).status_code == 405
    assert count(site, identities) == count(site, ticket_jtis) == 0
    enter(site, token, "pending", headers={"Sec-Fetch-Mode": "navigate", "Origin": "https://provider.test"})
    assert count(site, identities) == 1
    assert token not in caplog.text and SUB not in str(audits(site))
