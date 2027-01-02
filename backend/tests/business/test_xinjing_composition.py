"""Offline checks for the optional Xinjing entry in the same ASGI service."""
import json
import os
import subprocess
import sys
from contextlib import asynccontextmanager, contextmanager
from unittest.mock import patch

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec, rsa
from fastapi import APIRouter
from fastapi.testclient import TestClient

from app.business import light
from app.main import create_app
from support.runs import model_environment, wait_run
from support.tool_audit import audit_rows
from .test_light_composition import (
    AGENT, ENV, EXAMPLE, LOGIN, ME, ORIGIN, PREFIX, QUERY, QUESTION, ROOT, deterministic_model, production_env,
)
from .test_xinjing_light import SUB, ticket

CLOSED = dict(ENV, AUTH_LOGIN_MODE="xinjing", XJ_ENTRY_ENABLED="false", XJ_FIRST_VISIT="pending")
ENTRY = "/api/xinjing/entry"
IDENTITIES = "/api/admin/xinjing/identities"


@pytest.fixture(scope="module")
def key():
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


def write_public(path, public):
    path.write_bytes(public.public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo))
    return str(path)


@pytest.fixture
def enabled(key, tmp_path):
    return dict(CLOSED, XJ_ENTRY_ENABLED="true", XJ_KID="workshop", XJ_AUDIENCE="workshop",
                XJ_RESOURCE_CODE="line", XJ_PUBLIC_KEY_FILE=write_public(tmp_path / "test.pem", key.public_key()))


# Start each deployment with explicit inputs, even where its cookie and login
# settings equal the defaults injected during local test collection.
@pytest.mark.parametrize("environment", ["local", "test", "production"])
@patch.dict(os.environ, PYTHON_DOTENV_DISABLED="1", clear=True)
def test_opt_in(environment):
    env = dict(ENV, APP_ENV=environment, AUTH_LOGIN_MODE="local", XJ_PUBLIC_KEY_FILE="unreadable")
    assert light.load_settings(env).xinjing is None
    with patch.dict(os.environ, env):
        assert not any("xinjing" in path for path in create_app().openapi()["paths"])
    with patch.dict(os.environ, {**CLOSED, "AGENT_LIGHT_ENABLED": "false"}):
        assert ENTRY not in create_app().openapi()["paths"]


def test_settings(enabled, key):
    assert light.load_settings(ENV).xinjing is None
    assert light.load_settings(dict(enabled, AGENT_ID="a" * 128)).xinjing.entry_enabled
    with pytest.raises(ValueError, match="^AGENT_ID "):
        light.load_settings(dict(enabled, AGENT_ID="a" * 129))
    assert not light.load_settings(dict(CLOSED, AGENT_ID="a" * 129)).xinjing.entry_enabled
    assert light.load_settings(dict(ENV, XJ_CUSTOM="unrelated")).xinjing is None
    with pytest.raises(ValueError, match="^AUTH_LOGIN_MODE "):
        light.load_settings({k: v for k, v in ENV.items() if k != "AUTH_LOGIN_MODE"})
    with pytest.raises(ValueError, match="^XJ_ENTRY_ENABLED "):
        light.load_settings(dict(enabled, AUTH_LOGIN_MODE="local"))
    closed = light.load_settings(dict(CLOSED, XJ_PUBLIC_KEY_FILE="unused", XJ_LOCAL_MEMBER_IDS="")).xinjing
    assert not closed.entry_enabled and closed.public_key is None and closed.local_member_ids == frozenset()
    config = light.load_settings(dict(enabled, XJ_LOCAL_MEMBER_IDS="1,22", XJ_FIRST_VISIT="base_role",
                                      XJ_BASE_ROLE_KEY="reader")).xinjing
    assert config.public_key.public_numbers() == key.public_key().public_numbers()
    assert config.entry_enabled and config.local_member_ids == frozenset({1, 22})
    assert config.base_role_key == "reader"
    assert light.load_settings(dict(enabled, XJ_FIRST_VISIT="prelinked")).xinjing.first_visit == "prelinked"
    for field in set(enabled) - set(ENV):
        with pytest.raises(ValueError, match="^" + field + " "):
            light.load_settings({k: v for k, v in enabled.items() if k != field})
    for invalid in ("*", "0", "-2", "1,", "1, 2", "9223372036854775808"):
        with pytest.raises(ValueError, match="^XJ_LOCAL_MEMBER_IDS "):
            light.load_settings(dict(enabled, XJ_LOCAL_MEMBER_IDS=invalid))


def test_preflight(enabled, tmp_path):
    wrong = write_public(tmp_path / "private-ec.pem", ec.generate_private_key(ec.SECP256R1()).public_key())
    malformed = tmp_path / "private-bad.pem"
    malformed.write_text("private-marker", encoding="ascii")
    cases = [
        ("AUTH_LOGIN_MODE", "private-mode"), ("XJ_ENTRY_ENABLED", "private-switch"),
        ("XJ_FIRST_VISIT", "private-policy"), ("XJ_LOCAL_MEMBER_IDS", "private-id"),
        ("XJ_BASE_ROLE_KEY", ""), ("XJ_KID", ""), ("XJ_AUDIENCE", ""), ("XJ_RESOURCE_CODE", ""),
        ("XJ_PUBLIC_KEY_FILE", "private-missing.pem"), ("XJ_PUBLIC_KEY_FILE", wrong),
        ("XJ_PUBLIC_KEY_FILE", str(malformed)),
    ]
    env = {**production_env(tmp_path), **enabled, "XJ_FIRST_VISIT": "base_role", "XJ_BASE_ROLE_KEY": "reader"}
    # Reuse one isolated CLI process across diagnostics. No PostgreSQL or admin lookup during --check.
    check = """
import io, json, os, sys
from contextlib import redirect_stderr
from unittest.mock import patch
from app.serve import main

cases = json.loads(sys.argv[1])
sys.argv = ["app.serve", "--check"]
main()
for key, value in cases:
    with patch.dict(os.environ, {key: value}), redirect_stderr(io.StringIO()) as error:
        try:
            main()
        except SystemExit as exc:
            assert exc.code == 2
        else:
            raise AssertionError(key)
    assert error.getvalue().splitlines()[-1].endswith("error: invalid " + key), key
    assert "private-" not in error.getvalue()
"""
    subprocess.run([sys.executable, "-B", "-c", check, json.dumps(cases)], env=env, check=True)


def test_startup_verifies_both_channels(monkeypatch):
    calls = []

    async def original(begin):
        calls.append(begin)

    async def verify(begin, settings):
        assert not settings.xinjing.entry_enabled
        assert calls == [begin]
        calls.append(begin)
        raise RuntimeError("no admin channel")

    monkeypatch.setattr(light, "build_router", lambda settings: APIRouter())
    monkeypatch.setattr(light, "verify_admin", original)
    monkeypatch.setattr(light, "verify_xinjing_admin", verify, raising=False)
    with model_environment(None, **CLOSED) as database:
        app = create_app(database=database)
        assert calls == []
        with pytest.raises(RuntimeError, match="no admin channel"), TestClient(app):
            pytest.fail("No traffic before checking the administrator channel")
        assert calls == [app.state.business_transaction] * 2


def test_export_scopes(tmp_path, monkeypatch):
    from scripts.export_application import main

    # Compare the actual CLI in a partially configured deployment to isolated offline generation.
    # Match the CLI's unconfigured ID even when another test imported the template defaults.
    monkeypatch.delenv("AGENT_ID", raising=False)
    target = tmp_path / "contract.json"
    dirty = dict(CLOSED, XJ_ENTRY_ENABLED="true", XJ_PUBLIC_KEY_FILE="private-missing.pem",
                 AGENT_ID="", AGENT_BRIDGE_ENABLED="true")
    for scope in ([], ["--scope", "xinjing"]):
        args = [*scope, "--output", str(target)]
        subprocess.run([sys.executable, "-B", "scripts/export_application.py", *args],
                       env={**os.environ, **dirty}, check=True)
        cli = target.read_bytes()
        main(args)
        assert target.read_bytes() == cli
        with patch.dict(os.environ, dirty):
            main(args)
            assert target.read_bytes() == cli
        doc = json.loads(cli)
        assert doc["components"]["securitySchemes"]["Cookie"]["name"] == "app_session_agent_local"
        assert doc["servers"] == [{"url": "/api"}]
        paths = doc["paths"]
        if not scope:
            assert len(paths) == 12 and sum(map(len, paths.values())) == 14
            assert not any("xinjing" in p for p in paths)
    assert set(paths) == {ENTRY[4:], IDENTITIES[4:]} and sum(map(len, paths.values())) == 3
    entry = paths[ENTRY[4:]]["get"]
    assert entry["operationId"] == "xinjingEntry" and entry["security"] == []
    token, = entry["parameters"]
    assert token["in"] == "query" and token["name"] == "xj_token" and token["required"]
    assert token["schema"]["minLength"] == 1 and token["schema"]["maxLength"] == 8192
    assert set(entry["responses"]) == {"303"}
    assert {"Location", "Set-Cookie"} <= entry["responses"]["303"]["headers"].keys()
    get, post = (paths[IDENTITIES[4:]][verb] for verb in ("get", "post"))
    assert get["operationId"] == "xinjingIdentities" and post["operationId"] == "linkXinjingIdentity"
    for op in (get, post):
        assert op["security"] == [{"Cookie": []}, {"Bearer": []}]
        assert "422" not in op["responses"]
        for code in ["400", "401", "403", "500"] + (["409"] if op is post else []):
            error = op["responses"][code]["content"]["application/json"]["schema"]
            assert error["$ref"].endswith("/ApiError")
    params = {p["name"]: p["schema"] for p in get["parameters"]}
    assert params["pageNum"]["default"] == 1 and params["pageSize"]["maximum"] == 100
    ids = params["member_ids"]
    assert ids["type"] == "array" and ids["maxItems"] == 100 and ids["uniqueItems"]
    pages = get["responses"]["200"]["content"]["application/json"]["schema"]["anyOf"]
    assert {p["$ref"].split("/")[-1] for p in pages} == {"PendingPage", "SourcePage"}
    assert {p["name"] for p in post["parameters"]} == {"Origin", "X-App-Client"}
    assert post["requestBody"]["content"]["application/json"]["schema"]["$ref"].endswith("/LinkIdentity")
    assert post["responses"]["200"]["content"]["application/json"]["schema"]["$ref"].endswith("/MemberResponse")
    link = doc["components"]["schemas"]["LinkIdentity"]
    assert not link["additionalProperties"]
    assert {frozenset(variant["required"]) for group in link["allOf"] for variant in group["oneOf"]} == {
        frozenset(fields.split()) for fields in ("pending_id expected_sub", "sub", "display_name role_ids", "member_id")
    }


@contextmanager
def application(env, model=deterministic_model):
    from app.business.light.db import member, member_role, v1, v2
    from app.business.light.security import hash_password

    with model_environment(model, **env) as isolated:
        @asynccontextmanager
        async def database():
            async with isolated() as (engine, url):
                engine.update_execution_options(schema_translate_map={"agent_app": None, "light_app": None})
                async with engine.begin() as conn:
                    await conn.run_sync(v1.install)
                    await conn.run_sync(v2.install)
                    await conn.run_sync(v2.install_ticket_cleanup)
                    await conn.execute(member.insert().values(username=ROOT["username"], display_name="首管",
                                                              password_hash=hash_password(ROOT["password"])))
                    await conn.execute(member_role.insert().values(member_id=1, role_id=1))
                yield engine, url

        with TestClient(create_app(database=database), base_url=ORIGIN, follow_redirects=False) as client:
            yield client


@patch.dict(os.environ, PYTHON_DOTENV_DISABLED="1", clear=True)
def test_closed_entry_preserves_local_restrictions(key):
    with pytest.raises(RuntimeError, match="administrator"), application(dict(CLOSED, APP_ENV="test")):
        pytest.fail("Closing the entry must not reopen local login")
    env = dict(CLOSED, APP_ENV="test", XJ_LOCAL_MEMBER_IDS="1")
    with application(env) as site:
        admin = {"Authorization": "Bearer " + site.post(LOGIN, json=ROOT).json()["access_token"]}
        user = dict(ROOT, username="restricted")
        role = site.post("/api/admin/roles", headers=admin, json={
            "key": "workshop", "name": "工装查询", "permissions": [QUERY],
        }).json()["data"]["id"]
        result = site.post("/api/admin/members", headers=admin, json=dict(user, display_name="本地用户", role_ids=[role]))
        assert result.status_code == 200
        for headers in ({}, {"Origin": ORIGIN, "X-App-Client": "browser"}):
            assert site.post(LOGIN, json=user, headers=headers).status_code == 401
        assert site.get(ENTRY, params={"xj_token": ticket(key)}).headers["location"] == "/login#xj-error"


@pytest.mark.parametrize("role", ["missing", "admin"])
def test_unsuitable_base_role_denies_admission(enabled, key, role):
    with application(dict(enabled, XJ_FIRST_VISIT="base_role", XJ_BASE_ROLE_KEY=role)) as site:
        result = site.get(ENTRY, params={"xj_token": ticket(key)})
        assert result.status_code == 303 and result.headers["location"] == "/login#xj-denied"
        assert "set-cookie" not in result.headers


def test_switch_then_ask(enabled, key, caplog):
    requests = []

    def model(request):
        requests.append(request.content.decode())
        return deterministic_model(request)

    # httpx is the test browser. Only service-side records are part of the server log.
    caplog.set_level("INFO")
    caplog.set_level("WARNING", logger="httpx")
    with application(enabled, model) as site:
        assert site.get(PREFIX + "/health").status_code == 200
        admin = {"Authorization": "Bearer " + site.post(LOGIN, json=ROOT).json()["access_token"]}
        role = site.post("/api/admin/roles", headers=admin, json={
            "key": "workshop", "name": "工装查询", "permissions": [AGENT, QUERY],
        }).json()["data"]["id"]
        browser = {"Origin": ORIGIN, "X-App-Client": "browser"}
        old = site.post(LOGIN, json=ROOT, headers=browser).headers["set-cookie"].split(";")[0]
        viewer = site.get(PREFIX + "/app").json()["viewer_key"]
        first = ticket(key)
        pending = site.get(ENTRY, params={"xj_token": first})
        assert pending.headers["location"] == "/login#xj-pending" and "set-cookie" not in pending.headers
        assert site.get(ME).json()["user"]["id"] == 1
        site.cookies.clear()
        row, = site.get(IDENTITIES, headers=admin).json()["rows"]
        body = dict(pending_id=row["id"], expected_sub=SUB, display_name="韩梅", role_ids=[role])
        conflict = site.post(IDENTITIES, headers=admin, json=dict(body, expected_sub=SUB + "-x"))
        assert conflict.status_code == 409

        async def rejection():
            from app.business.light.db import audit

            async with site.app.state.business_transaction() as conn:
                return (await conn.execute(audit.select().where(
                    audit.c.request_id == conflict.headers["x-request-id"]
                ))).one()

        denied = site.portal.call(rejection)
        assert denied.target_id == row["id"] and denied.status == 409 and SUB not in str(denied)
        assert site.get("/api/admin/members", headers=admin).json()["total"] == 1
        member = site.post(IDENTITIES, headers=admin, json=body).json()["data"]
        second = ticket(key)
        entered = site.get(ENTRY, params={"xj_token": second}, headers={"Cookie": old})
        assert entered.status_code == 303 and entered.headers["location"] == "/app#xj-entered"
        assert "HttpOnly" in entered.headers["set-cookie"]
        assert site.get(ME).json()["user"]["id"] == member["id"]
        assert site.get(PREFIX + "/app", headers={"Cookie": old}).status_code == 401
        assert site.get(PREFIX + "/app", headers={"X-Chat-Viewer": viewer}).status_code == 409
        item = site.get(EXAMPLE).json()["data"]["items"][0]
        run = site.post(PREFIX + "/runs", json={"input": QUESTION}, headers=browser).json()
        answer = wait_run(site, run["run_id"], prefix=PREFIX)
        assert answer["answer"] == f"目前正在使用的工装有{item['title']}。"
        session = f"{PREFIX}/sessions/{run['session_id']}"
        assert site.get(session).json()["runs"] == [answer]
        web = {"Cookie": entered.headers["set-cookie"].split(";")[0]}
        site.cookies.clear()
        assert site.get(session, headers=admin).status_code == 404
        assert site.put(f"/api/admin/roles/{role}/permissions", headers=admin, json={"permissions": [QUERY]}).is_success
        assert site.get(session, headers=web).status_code == 403
        assert site.get(EXAMPLE, headers=web).status_code == 200
        audit = audit_rows(site)
        assert requests and audit
        for value in ("xj_token", SUB, first, second, old.partition("=")[2], web["Cookie"].partition("=")[2]):
            assert value not in str(requests) + str(audit) + caplog.text + str(answer)


def sized_ticket(key, length):
    # JWT segments use unpadded base64url. Vary the header too when a payload length is unreachable.
    for header in ({}, {"extra": "a"}, {"extra": "ab"}, {"extra": "abc"}):
        base = len(ticket(key, headers=header, pad=""))
        size = (length - base) * 3 // 4
        for padding in (size, size + 1):
            token = ticket(key, headers=header, pad="p" * padding)
            if len(token) == length:
                return token
    raise AssertionError("Cannot construct signed boundary fixture")


@pytest.mark.parametrize("base", ["/", "/tools/"])
def test_navigation_bounds(enabled, key, base):
    # The reverse proxy strips only the site prefix. Cookie Path and the fixed return route retain it.
    with application(dict(enabled, AUTH_COOKIE_PATH=base + "api")) as site:
        headers = {"Cookie": "app_session_tools_local=expired", "Sec-Fetch-Dest": "document",
                   "Sec-Fetch-Mode": "navigate", "User-Agent": "offline navigation"}
        for length, code in ((8192, "pending"), (8193, "error")):
            token = sized_ticket(key, length)
            result = site.get(ENTRY, params={"xj_token": token}, headers=headers)
            assert result.status_code == 303 and result.headers["location"] == base + "login#xj-" + code
            assert "set-cookie" not in result.headers and result.headers["cache-control"] == "no-store"
            assert result.headers["referrer-policy"] == "no-referrer"
        for suffix in ("/", "//"):
            response = site.get(ENTRY + suffix, params={"xj_token": "sensitive"}, headers=headers)
            assert response.status_code in (303, 404)
            assert "sensitive" not in str(response.headers) + response.text
        assert site.get(PREFIX + "/health").status_code == 200
