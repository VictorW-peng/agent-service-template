"""One ASGI service, one login and one transaction factory per instance."""
import json
import os
import subprocess
import sys
from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from fastapi import APIRouter
from fastapi.testclient import TestClient
from sqlalchemy import MetaData

from app.business import agent
from app.extensions import BusinessSchema, ReadOnly, RunHooks, tool_policy
from app.main import create_app
from support.runs import model_environment, replay, wait_run, with_model
from support.tool_audit import audit_rows
from .test_foundation_composition import ORIGIN, QUESTION, TOOL, deterministic_model


PREFIX = "/api/agent"
ENV = dict(DATABASE_TYPE="postgresql", AGENT_LIGHT_ENABLED="true", AGENT_AUTH_MODE="required", AGENT_BRIDGE_ENABLED="false",
           AGENT_ID="tools", AGENT_API_PREFIX=PREFIX, AUTH_WEB_ORIGINS=ORIGIN, AUTH_COOKIE_PATH="/api",
           AUTH_LOGIN_MODE="local")
WEB = {"Cookie": "app_session_tools_local=web", "X-App-Client": "browser", "Origin": ORIGIN}
API = {"Authorization": "Bearer api"}
ROOT = {"username": "workshop-root", "password": "sample-only-42"}
MEMBER = {**ROOT, "username": "operator"}
LOGIN = "/api/auth/login"
ME = "/api/auth/me"
EXAMPLE = "/api/business/example"
AGENT = "business:agent:use"
QUERY = "business:example:query"


def test_application_contract(tmp_path):
    from scripts.export_application import main

    target = tmp_path / "openapi.json"
    assert os.getenv("AGENT_LIGHT_ENABLED", "false") == "false" and os.environ["DATABASE_TYPE"] == "sqlite"
    subprocess.run([sys.executable, "-B", "scripts/export_application.py", "--output", str(target)], check=True)
    offline = json.loads(target.read_bytes())
    assert sum(len(methods) for methods in offline["paths"].values()) == 14
    with patch.dict(os.environ, ENV):
        main(["--output", str(target)])
        first = target.read_bytes()
        main(["--output", str(target)])
        assert first == target.read_bytes()
        served = create_app().openapi()["paths"]
    doc = json.loads(first)
    assert doc["servers"] == [{"url": "/api"}]
    assert doc["components"]["securitySchemes"]["Cookie"]["name"] == "app_session_tools_local"
    expected = {
        "login": ("LoginRequest", None), "logout": (None, None), "me": (None, "Me"),
        "changePassword": ("PasswordChangeRequest", None), "example": (None, "ExampleResponse"),
        "roles": (None, "RolePage"), "members": (None, "MemberPage"),
        "permissions": (None, "PermissionResponse"), "roleOptions": (None, "RoleOptionPage"),
        "createRole": ("CreateRole", "RoleResponse"), "createMember": ("CreateMember", "MemberResponse"),
        "setRoles": ("SetRoles", "MemberResponse"), "setStatus": ("SetStatus", "MemberResponse"),
        "setPermissions": ("SetPermissions", "RoleResponse"),
    }
    assert len(doc["paths"]) == 12
    assert {path for path in served if not path.startswith(PREFIX + "/")} == {"/api" + p for p in doc["paths"]}
    assert PREFIX + "/health" in served and PREFIX + "/runs" in served
    for path, operations in doc["paths"].items():
        for method, operation in operations.items():
            name = operation["operationId"]
            request, response = expected.pop(name)
            assert served["/api" + path][method]["operationId"] == name
            assert not (PREFIX + path in served or "/api" + PREFIX + path in served)
            assert operation["security"] == ([] if name == "login" else [{"Cookie": []}, {"Bearer": []}])
            parameters = {p["name"] for p in operation.get("parameters", [])}
            if method != "get":
                assert {"X-App-Client", "Origin"} <= parameters
            if name in ("roles", "members", "roleOptions"):
                assert {"pageNum", "pageSize"} <= parameters
            if request:
                assert operation["requestBody"]["content"]["application/json"]["schema"]["$ref"].endswith("/" + request)
            responses = operation["responses"]
            assert "422" not in responses
            for code in ("400", "401", "403", "500"):
                error = "AuthError" if path.startswith("/auth/") else "ApiError"
                assert responses[code]["content"]["application/json"]["schema"]["$ref"].endswith("/" + error)
            if response:
                assert responses["200"]["content"]["application/json"]["schema"]["$ref"].endswith("/" + response)
            elif name == "login":
                variants = responses["200"]["content"]["application/json"]["schema"]["oneOf"]
                assert {v["$ref"].split("/")[-1] for v in variants} == {"BrowserLogin", "ApiLogin"}
            else:
                assert "content" not in responses["204"]
    assert not expected


def production_env(tmp_path):
    return {**os.environ, "APP_ENV": "production", "PYTHON_DOTENV_DISABLED": "1",
            "OPENAI_API_KEY": "mock", "OPENAI_MODEL": "mock", "OPENAI_BASE_URL": "https://model.invalid",
            "AGENT_WORKSPACE_DIR": str(tmp_path), "DATABASE_TYPE": "postgresql",
            "DATABASE_HOST": "db.invalid", "DATABASE_NAME": "mock", "DATABASE_USERNAME": "app",
            "DATABASE_PASSWORD": "fixture", "DATABASE_PORT": "5432", "DATABASE_SSL_MODE": "require",
            "AGENT_AUTH_MODE": "required"}


def test_production_preflight_binds_before_checks(tmp_path):
    env = {**production_env(tmp_path), **ENV}
    subprocess.run([sys.executable, "-B", "-m", "app.serve", "--check"], env=env, check=True)


def test_light_preflight_reports_only_the_invalid_key(tmp_path):
    # Import the entry with an invalid prefix, then exercise the same CLI with each setting.
    invalid = {"AGENT_API_PREFIX": "/api", "AGENT_AUTH_MODE": "development", "AGENT_ID": "private/id",
               "AUTH_WEB_ORIGINS": "http://private.invalid", "AUTH_COOKIE_PATH": "/private",
               "AUTH_COOKIE_PERSISTENT": "private", "AUTH_EXPIRE_MINUTES": "private"}
    check = """
import io, json, os, sys
from contextlib import redirect_stderr
from unittest.mock import patch
from app.serve import main

cases = json.loads(sys.argv[1])
sys.argv = ["app.serve", "--check"]
for key, value in cases.items():
    with patch.dict(os.environ, {key: value}), redirect_stderr(io.StringIO()) as error:
        try:
            main()
        except SystemExit as exc:
            assert exc.code == 2
        else:
            raise AssertionError(key)
    assert error.getvalue().splitlines()[-1].endswith("error: invalid " + key), key
    assert value not in error.getvalue(), key
"""
    subprocess.run([sys.executable, "-B", "-c", check, json.dumps(invalid)],
                   env={**production_env(tmp_path), **ENV}, check=True)


@pytest.mark.parametrize("settings,cookie", [
    ({"AGENT_ID": ""}, "app_session_agent_local"),
    ({"AGENT_LIGHT_ENABLED": "true", "AGENT_API_PREFIX": "/api"}, "app_session_agent_local"),
    ({"AGENT_BRIDGE_ENABLED": "true", "AGENT_ID": "site-2", "APP_ENV": "production"},
     "app_session_site-2_production"),
])
def test_export_with_incomplete_environment(tmp_path, settings, cookie):
    target = tmp_path / "application.json"
    subprocess.run([sys.executable, "-B", "scripts/export_application.py", "--output", str(target)],
                   env={**os.environ, "APP_ENV_FILE": str(tmp_path / "missing"), "AGENT_ID": "", **settings}, check=True)
    schema = json.loads(target.read_bytes())
    assert schema["components"]["securitySchemes"]["Cookie"]["name"] == cookie
    assert len(schema["paths"]) == 12 and sum(map(len, schema["paths"].values())) == 14


@pytest.mark.parametrize("module", ["app.business.agent", "app.business"])
def test_application_only_entry(tmp_path, module):
    # A fresh process exercises the import contract, independent of pytest's cached app.main.
    check = """
import os, runpy, sys
from types import ModuleType
from unittest.mock import AsyncMock, patch
from agentscope.app.storage import AgentData
from app.extensions import AccessPolicy, Branding, BusinessApp

name = sys.argv[1]
entry = sys.modules[name] = ModuleType(name)
entry.application = BusinessApp(AgentData(name="custom"), branding=Branding(),
                                access=AccessPolicy(resolve=AsyncMock(), decide=AsyncMock()))
from app.main import app
assert app.state.business is entry.application
assert not hasattr(sys.modules["app.business"], "bind_application")
assert "/api/auth/login" not in app.openapi()["paths"]
sys.argv = ["app.serve", "--check"]
runpy.run_module("app.serve", run_name="__main__")
os.environ.pop("DATABASE_PASSWORD")
sys.argv = ["app.migrate", "--json"]
with patch("app.startup.main", return_value=0) as migrate:
    try:
        runpy.run_module("app.migrate", run_name="__main__")
    except SystemExit as exc:
        assert exc.code == 0
    migrate.assert_called_once_with(["db-migrate", "production", "--json"])
"""
    env = {**production_env(tmp_path), "AGENT_LIGHT_ENABLED": "false"}
    subprocess.run([sys.executable, "-B", "-c", check, module], env=env, check=True)


@pytest.fixture
def site(request):
    from app.business.light.db import member, member_role
    from app.business.light.db.v1 import install
    from app.business.light.security import hash_password

    with model_environment(deterministic_model, **ENV, **getattr(request, "param", {})) as isolated:
        @asynccontextmanager
        async def database():
            async with isolated() as (engine, url):
                engine.update_execution_options(schema_translate_map={"agent_app": None, "light_app": None})
                async with engine.begin() as conn:
                    await conn.run_sync(install)
                    await conn.execute(member.insert().values(username=ROOT["username"], display_name="首管",
                                                              password_hash=hash_password(ROOT["password"])))
                    await conn.execute(member_role.insert().values(member_id=1, role_id=1))
                yield engine, url

        with TestClient(create_app(database=database), base_url=ORIGIN) as client:
            yield client


@pytest.mark.parametrize("site", [{"OPENAI_API_KEY": "REPLACE_WITH_MODEL_KEY"}], indirect=True)
def test_no_model_keeps_login_and_management(site):
    assert site.get(PREFIX + "/app").status_code == 401
    for browser in (False, True):
        headers = {"X-App-Client": "browser", "Origin": ORIGIN} if browser else {}
        result = site.post(LOGIN, json=ROOT, headers=headers)
        assert result.status_code == 200
        if not browser:
            headers["Authorization"] = "Bearer " + result.json()["access_token"]
        assert site.get(ME, headers=headers).status_code == 200
        assert site.get("/api/admin/members", headers=headers).status_code == 200
        assert site.get(EXAMPLE, headers=headers).status_code == 200
        assert site.get(PREFIX + "/app", headers=headers).json()["model_configured"] is False
        denied = site.post(PREFIX + "/runs", headers=headers, json={"input": QUESTION})
        assert denied.status_code == 503 and denied.json()["code"] == "model_not_configured"
        assert site.get(PREFIX + "/sessions", headers=headers).json() == []


def test_same_service_login_to_ledger(site, monkeypatch):
    from app.business.light import service
    from app.business.light.db import audit

    def login(body):
        result = site.post(LOGIN, json=body)
        assert result.status_code == 200 and "set-cookie" not in result.headers
        return {"Authorization": "Bearer " + result.json()["access_token"]}

    assert site.get(ME).json()["error"]["code"] == "unauthenticated"
    assert site.get(EXAMPLE).json()["errorCode"] == "AUTH.UNAUTHORIZED"
    assert site.get(PREFIX + "/app").json()["code"] == "unauthenticated"
    assert site.post(LOGIN, json=ROOT, headers={"X-App-Client": "browser"}).status_code == 403
    assert site.post(LOGIN, json={}, headers=API).status_code == 400
    admin = login(ROOT)
    role = site.post("/api/admin/roles", headers=admin, json={
        "key": "operators", "name": "操作员", "permissions": [AGENT, QUERY],
    }).json()["data"]["id"]
    options = site.get("/api/admin/members/role-options", headers=admin).json()["rows"]
    manager = next(item["id"] for item in options if item["key"] == "member-manager")
    member = site.post("/api/admin/members", headers=admin, json={
        **MEMBER, "display_name": "操作员", "role_ids": [role, manager],
    }).json()["data"]["id"]
    api = login(MEMBER)
    browser = {"X-App-Client": "browser", "Origin": ORIGIN}
    result = site.post(LOGIN, json=MEMBER, headers=browser)
    assert set(result.json()) == {"user", "expires_in"} and "HttpOnly" in result.headers["set-cookie"]
    web = {**browser, "Cookie": result.headers["set-cookie"].split(";")[0]}
    site.cookies.clear()
    viewers = []
    for headers in (web, api):
        site.headers.update(headers)
        assert site.get(ME).json()["user"]["id"] == member
        item = site.get(EXAMPLE).json()["data"]["items"][0]
        info = site.get(PREFIX + "/app").json()
        viewers.append(info["viewer_key"])
        assert [tool["name"] for tool in info["tools"]] == [TOOL]
        run = site.post(PREFIX + "/runs", json={"input": QUESTION}).json()
        sid = run["session_id"]
        result = wait_run(site, run["run_id"], prefix=PREFIX)
        assert result["answer"] == f"目前正在使用的工装有{item['title']}。"
        assert site.get(f"{PREFIX}/sessions/{sid}").json()["runs"] == [result]
        cursors = []
        replay(site, sid, headers=headers, prefix=PREFIX, cursors=cursors)
        tail = replay(site, sid, headers=headers, prefix=PREFIX, last_id=cursors[-2])
        assert [e["type"] for e in tail] == ["run.ended"]
        site.headers.clear()
    assert viewers[0] != viewers[1]

    async def queries():
        async with site.app.state.business_transaction() as conn:
            rows = await conn.execute(audit.select().where(audit.c.invocation_id.is_not(None)).order_by(audit.c.id))
            return [(r.run_id, r.invocation_id, r.actor_id) for r in rows]

    tools = audit_rows(site)
    assert len(tools) == 2
    assert site.portal.call(queries) == [(r["run_no"], r["invocation_id"], member) for r in tools]
    assert site.get(f"{PREFIX}/sessions/{sid}", headers=admin).status_code == 404
    for _ in range(2):
        assert site.post("/api/auth/logout", headers=web).status_code == 204
    assert site.get(PREFIX + "/app", headers=web).status_code == 401
    assert site.get(PREFIX + "/app", headers=api).status_code == 200
    permissions = f"/api/admin/roles/{role}/permissions"
    assert site.put(permissions, headers=admin, json={"permissions": [AGENT]}).status_code == 200
    assert site.get(EXAMPLE, headers=api).status_code == 403
    assert site.get(f"{PREFIX}/sessions/{sid}", headers=api).json()["runs"] == [result]
    assert site.put(permissions, headers=admin, json={"permissions": [QUERY]}).status_code == 200
    assert site.get(EXAMPLE, headers=api).status_code == 200
    assert site.get("/api/admin/members", headers=api).status_code == 200
    assert site.get(PREFIX + "/app", headers=api).status_code == 403
    for enabled in (False, True):
        assert site.put(f"/api/admin/members/{member}/status", headers=admin, json={"enabled": enabled}).status_code == 200
        assert site.get(PREFIX + "/app", headers=api).status_code == 401
    end = service.now() + timedelta(hours=72)
    monkeypatch.setattr(service, "now", lambda: end)
    assert site.get(ME, headers=admin).status_code == site.get(PREFIX + "/app", headers=admin).status_code == 401


@pytest.fixture
def local(monkeypatch):
    """Stand in for the light application's five public entry points, without a PostgreSQL server."""
    state = SimpleNamespace(admin=True, checks=[], clients=[], active={"web", "api"}, assistant=True,
                            query=True, items=[{"id": 1, "name": "工装甲"}], calls=[], reused=[])
    schema = BusinessSchema("light_app", MetaData(), Path(agent.__file__).parent / "db" / "versions", {})

    async def verify_admin(begin):
        async with begin() as connection:
            state.checks.append(connection.engine)
            if not state.admin:
                raise RuntimeError("Missing admin")

    class LocalClient:
        cookie_name = "app_session_tools_local"

        def __init__(self, settings, begin):
            assert settings == "tools"
            self.begin = begin
            state.clients.append(self)

        async def resolve(self, method, credentials):
            async with self.begin() as connection:
                assert connection.engine is state.checks[-1]
                ref = "web" if credentials.get("Cookie") == WEB["Cookie"] else "api" if credentials == API else None
                if ref not in state.active:
                    raise PermissionError
                return "42", ref

        async def decide(self, *, user_id, session_ref, target):
            assert user_id == "42"
            if target["kind"] == "reuse":
                state.reused.append(target["origin_run_id"])
            if (session_ref not in state.active or (target["kind"] != "app" and not state.assistant)
                    or (target["kind"] in ("tool", "reuse") and not state.query)):
                raise PermissionError

        async def in_use(self, *, user_id, session_ref, run_id, invocation_id):
            assert user_id == "42" and session_ref in state.active and state.query and state.assistant
            state.calls.append((run_id, invocation_id))
            return state.items

    def router(settings):
        routes = APIRouter()

        @routes.post("/auth/login")
        async def login():
            return {"application": settings}

        return routes

    module = SimpleNamespace(schema=schema, load_settings=lambda env, **options: env["AGENT_ID"], build_router=router,
                             LocalClient=LocalClient, verify_admin=verify_admin)
    from app.business import light
    for name, value in vars(module).items():
        monkeypatch.setattr(light, name, value)
    return state


@pytest.mark.parametrize("mode", ["unbound", "light", "bridge"])
def test_ordinary_thinking_with_ledger(local, monkeypatch, mode):
    import asyncio
    import httpx
    import httpx2
    from support.runs import model_stream
    from . import test_foundation_composition as bridge

    peer = bridge.ApplicationPeer(bridge.API)
    if mode == "bridge":
        monkeypatch.setattr(httpx, "AsyncHTTPTransport", lambda **kw: httpx.MockTransport(peer))
        business, env = bridge.entry(), dict(bridge.ENV, DATABASE_TYPE="postgresql")
        headers, prefix = bridge.API, "/api"
    elif mode == "light":
        with patch.dict(os.environ, ENV):
            business = agent.build_application()
        env, headers, prefix = ENV, API, PREFIX
    else:
        business, env, headers, prefix = agent.application, {}, {}, "/api"

    requests = []

    class GatedStream(httpx2.AsyncByteStream):
        async def __aiter__(self):
            yield model_stream({"reasoning_content": "part-"}, None).content
            await asyncio.wait_for(received.wait(), 3)
            yield model_stream({"reasoning_content": "two"}, None).content
            yield model_stream({"content": "answer"}, "stop").content

    def respond(request):
        requests.append(json.loads(request.content))
        return httpx2.Response(200, headers={"content-type": "text/event-stream"}, stream=GatedStream())

    def receive(frame):
        if frame["type"] == "thinking.delta" and frame["text"] == "part-":
            received.set()

    with with_model(respond, business=business, **env, MODEL_THINKING_PARAM="chat_template_kwargs.enable_thinking",
                    MODEL_GENERATION_PARAMS='{"reasoning_effort":"medium"}') as client:
        client.headers.update(headers)
        cursor = None
        body = {}
        for question in ("first", "follow up", "again", None):
            received = asyncio.Event()
            if question:
                body["input"] = question
                response = client.post(prefix + "/runs", json=body)
            else:
                response = client.post(f"{prefix}/runs/{rid}/retry")
            assert response.status_code == 202, response.text
            sid, rid = response.json()["session_id"], response.json()["run_id"]
            body["session_id"] = sid
            frames = replay(client, sid, headers=headers, prefix=prefix, live=True, after=cursor, on_frame=receive)
            assert [f["text"] for f in frames if f["type"] == "thinking.delta"] == ["part-", "two"]
            assert wait_run(client, rid, prefix=prefix)["answer"] == "answer"
            snapshot = client.get(f"{prefix}/sessions/{sid}").json()
            cursor = snapshot["cursor"]
            block, = next(r for r in snapshot["runs"] if r["run_id"] == rid)["thinking"]
            assert block["body_status"] == "available"
            page = client.get(f"{prefix}/runs/{rid}/thinking/{block['reply_id']}/0?through={block['through']}").json()
            assert "".join(part["text"] for part in page["parts"]) == "part-two"
        assert len(requests) == 4
        assert all(r["chat_template_kwargs"]["enable_thinking"] and r["reasoning_effort"] == "medium"
                   for r in requests)
        assert not peer.queries and not local.calls


@pytest.mark.parametrize("question", [QUESTION, "查询台账"])
def test_ledger_projection_is_never_native(local, question):
    from support.runs import streamed_reply

    def respond(request):
        body = json.loads(request.content)
        if body["messages"][-1].get("tool_call_id") == "lookup":
            return streamed_reply({"reasoning": "private-test-marker"}, {"content": "ok"})
        return deterministic_model(request)

    with with_model(respond, **ENV, MODEL_THINKING_PARAM="chat_template_kwargs.enable_thinking") as client:
        client.headers.update(API)
        ids = client.post(PREFIX + "/runs", json={"input": question}).json()
        run = wait_run(client, ids["run_id"], prefix=PREFIX)
        assert run["status"] == "completed" and len(local.calls) == 1
        assert run["thinking"][-1]["body_status"] == "status_only"
        assert "through" not in run["thinking"][-1]
        assert "private-test-marker" not in str(replay(client, ids["session_id"], prefix=PREFIX, headers=API))


def test_invalid_selection_is_rejected():
    with patch.dict(os.environ, ENV):
        for change in (dict(AGENT_LIGHT_ENABLED="typo"), dict(AGENT_BRIDGE_ENABLED="true"),
                       dict(AGENT_AUTH_MODE="development"), dict(AGENT_ID=""), dict(AGENT_API_PREFIX="/api")):
            with patch.dict(os.environ, change), pytest.raises(ValueError):
                agent.build_application()
            with patch.dict(os.environ, change), pytest.raises(ValueError):
                create_app()


def test_selection_and_startup(local):
    plain = create_app()
    assert plain.state.business.database is None and "/api/auth/login" not in plain.openapi()["paths"]
    with patch.dict(os.environ, ENV):
        declaration = agent.build_application()
        assert declaration.database is None and declaration.access is None
        assert not local.clients and not local.checks
        with pytest.raises(ValueError):
            create_app(business=declaration, api_prefix="/api")
        one, two = (create_app(business=declaration) for _ in range(2))
        assert one.state.business.access is not two.state.business.access
        assert one.state.business.database is declaration.database
        assert [d.name for d in one.state.domains] == ["light_app"]
        assert not local.checks
        with patch.dict(os.environ, DATABASE_TYPE="sqlite"):
            with pytest.raises(ValueError, match="DATABASE_TYPE"):
                create_app(business=declaration)
            with pytest.raises(ValueError, match="DATABASE_TYPE"), TestClient(one):
                pytest.fail("Light application requires a business database")
        local.admin = False
        with model_environment(None, **ENV) as database:
            with pytest.raises(RuntimeError, match="Missing admin"), TestClient(create_app(database=database)):
                pytest.fail("No traffic before administrator verification")
        assert len(local.checks) == 1


def test_light_without_example_still_checks_access(local):
    with patch.dict(os.environ, ENV):
        declaration = agent.build_application(include_tooling=False)
    with with_model(None, business=declaration, **ENV) as client:
        assert client.get(PREFIX + "/app").status_code == 401
        assert client.get(PREFIX + "/app", headers=API).json()["tools"] == []
        assert client.app.state.business.bind is None
        local.assistant = False
        assert client.get(PREFIX + "/app", headers=API).status_code == 403


def test_light_preserves_custom_tools_and_hooks(local):
    @tool_policy(ReadOnly())
    async def custom():
        """Return a custom result."""
        return "custom"

    def bind(run):
        return RunHooks(token_limit=1234)

    with patch.dict(os.environ, ENV):
        declaration = replace(agent.build_application(), local_tools=(custom,), bind=bind)
        bound = create_app(business=declaration).state.business
        assert bound.local_tools == (custom,) and bound.bind is bind
        assert bound.access is not None


def test_light_example_keeps_custom_run_hooks(local):
    seen = []

    def bind(run):
        seen.append(run.run_id)
        return RunHooks(token_limit=1234)

    with patch.dict(os.environ, ENV):
        declaration = replace(agent.build_application(), bind=bind)
    with with_model(deterministic_model, business=declaration, **ENV) as client:
        client.headers.update(API)
        rid = client.post(PREFIX + "/runs", json={"input": QUESTION}).json()["run_id"]
        assert wait_run(client, rid, prefix=PREFIX)["answer"] == "目前正在使用的工装有工装甲。"
        assert seen == [rid]


@pytest.mark.parametrize("headers", [WEB, API], ids=["cookie", "bearer"])
def test_admission_precedes_missing_model(local, headers):
    with with_model(None, **ENV, APP_ENV="test", OPENAI_API_KEY="") as client:
        def ask(**extra):
            return client.post(PREFIX + "/runs", headers=extra, json={"input": QUESTION})

        assert ask().status_code == 401
        assert ask(**headers).json()["code"] == "model_not_configured"
        assert ask(**headers, **{"X-Chat-Viewer": "stale"}).status_code == 409
        with patch.object(local.clients[0], "resolve", side_effect=RuntimeError("private")):
            assert ask(**headers).json()["code"] == "access_unavailable"
        local.assistant = False
        assert ask(**headers).status_code == 403
        assert client.get(PREFIX + "/sessions", headers=headers).status_code == 403
        assert not local.calls


@pytest.mark.parametrize("headers", [WEB, API], ids=["cookie", "bearer"])
def test_local_conversation(local, headers):
    extension = APIRouter()

    @extension.get("/private")
    async def private():
        return {"ok": True}

    with patch.dict(os.environ, ENV):
        business = replace(agent.build_application(), router=extension)
    with with_model(deterministic_model, business=business, **ENV) as client:
        assert len(local.checks) == len(local.clients) == 1
        assert client.get(PREFIX + "/health").status_code == 200
        assert client.post("/api/auth/login").json() == {"application": "tools"}
        assert client.get("/api/auth/login").status_code == 405
        assert client.get("/api/app").status_code == 404
        assert client.get(PREFIX + "/business/private").status_code == 401
        client.headers.update(headers)
        assert client.post(PREFIX + "/auth/login").status_code == 404
        info = client.get(PREFIX + "/app").json()
        assert [tool["name"] for tool in info["tools"]] == [TOOL]
        assert client.post(PREFIX + "/runs", json={}).status_code == 422
        with patch.object(local.clients[0], "resolve", side_effect=RuntimeError("sensitive")):
            failure = client.get(PREFIX + "/app")
            assert failure.status_code == 503 and "sensitive" not in failure.text
            assert failure.json()["code"] == "access_unavailable"
        assert client.get(PREFIX + "/app", headers={"X-Chat-Viewer": "stale"}).status_code == 409

        def ask(**extra):
            response = client.post(PREFIX + "/runs", json={"input": QUESTION, **extra})
            assert response.status_code == 202
            return wait_run(client, response.json()["run_id"], prefix=PREFIX)

        first = ask()
        assert first["answer"] == "目前正在使用的工装有工装甲。"
        sid = first["session_id"]
        events = replay(client, sid, headers=headers, prefix=PREFIX)
        assert "".join(e["text"] for e in events if e["type"] == "answer.delta") == first["answer"]
        local.items = []
        assert ask(session_id=sid)["answer"] == "暂无正在使用的工装。"
        local.query = False
        assert ask(session_id=sid)["answer"] == "无权查询在用工装。"
        assert first["run_id"] in local.reused
        assert client.get(f"{PREFIX}/sessions/{sid}").json()["runs"][0] == first
        audits = audit_rows(client)
        assert [row["authorization"] for row in audits] == ["allowed", "allowed", "denied"]
        assert local.calls == [(row["run_no"], row["invocation_id"]) for row in audits[:2]]
        local.assistant = False
        assert client.get(f"{PREFIX}/sessions/{sid}").status_code == 403
        assert client.get(PREFIX + "/business/private").status_code == 200
        local.assistant = True
        local.active.remove("web")
        client.headers.clear()
        assert client.get(PREFIX + "/app", headers=WEB).status_code == 401
        assert client.get(PREFIX + "/app", headers=API).status_code == 200


def test_separate_identity_and_business_domains():
    from app.business import light

    with patch.dict(os.environ, ENV):
        default = agent.build_application()
        assert default.database is None
        extension = BusinessSchema("reports", MetaData(), Path(agent.__file__).parent / "db" / "versions", {})
        declared = replace(default, database=extension)
        bound = create_app(business=declared)
        assert bound.state.business.database is extension
        assert bound.state.domains == (light.schema, extension)
        assert create_app(business=replace(default, database=light.schema)).state.domains == (light.schema,)
        with pytest.raises(ValueError):
            create_app(business=replace(default, database=replace(extension, name="light_app")))
        for name in ("project_meta", "_reports"):
            with pytest.raises(ValueError):
                replace(extension, name=name)


@pytest.mark.parametrize("mode", ["light", "bridge"])
@pytest.mark.parametrize(("tool", "damage"), [
    (False, None), (True, None), (False, "missing"), (False, "swapped"), (False, "truncated"),
])
def test_official_history_pairs_followups_retry_and_tool_calls(local, monkeypatch, mode, tool, damage, capsys):
    import httpx
    import httpx2
    from support.runs import streamed_reply
    from . import test_foundation_composition as bridge

    monkeypatch.delenv("MODEL_THINKING_PARAM", raising=False)
    peer = bridge.ApplicationPeer(bridge.API)
    if mode == "bridge":
        monkeypatch.setattr(httpx, "AsyncHTTPTransport", lambda **kw: httpx.MockTransport(peer))
        business, env = bridge.entry(), dict(bridge.ENV, DATABASE_TYPE="postgresql")
        headers, prefix = bridge.API, "/api"
    else:
        with patch.dict(os.environ, ENV):
            business = agent.build_application()
        env, headers, prefix = ENV, API, PREFIX

    # Discovery is internal. Only the actual lookup remains in the last request.
    expected = [[], [1], [2]] if tool else [[], [1], [1, 2], [1, 2], [1, 2, 4]]
    received = []

    def respond(request):
        body = json.loads(request.content)
        assert body["tools"] and body["thinking"]["type"] == "enabled"
        slots = [m for m in body["messages"] if m["role"] == "assistant"]
        if tool and slots:
            assert slots[0]["tool_calls"][0]["id"] == ("find-0" if len(received) == 1 else "lookup")
        want = expected[len(received)]
        if len(received) == 2 and damage:
            if damage == "missing":
                del slots[0]["reasoning_content"]
            elif damage == "swapped":
                slots[0]["reasoning_content"], slots[1]["reasoning_content"] = (
                    slots[1]["reasoning_content"], slots[0]["reasoning_content"])
            else:
                slots[1]["reasoning_content"] = slots[1]["reasoning_content"][:-1]
        received.append([m.get("reasoning_content") for m in slots])
        if received[-1] != [f"protocol-{n}-end" for n in want]:
            return httpx2.Response(400, json={"error": {"message": "invalid assistant history"}})
        step = len(received)
        delta = {"content": f"answer-{step}"}
        if tool and step <= 2:
            line = deterministic_model(request).content.splitlines()[0]
            delta = json.loads(line[6:])["choices"][0]["delta"]
        return streamed_reply({"reasoning_content": f"protocol-{step}"}, {"reasoning_content": "-end"},
                              delta, finish="tool_calls" if "tool_calls" in delta else "stop")

    with with_model(respond, business=business, **env, OPENAI_BASE_URL="https://api.deepseek.com/v1") as client:
        client.headers.update(headers)
        body = {}
        for question in ([QUESTION] if tool else ["first", "second", "third", None, "last"]):
            if question:
                body["input"] = question
                response = client.post(prefix + "/runs", json=body)
            else:
                response = client.post(f"{prefix}/runs/{rid}/retry")
            assert response.status_code == 202
            sid, rid = response.json()["session_id"], response.json()["run_id"]
            body["session_id"] = sid
            run = wait_run(client, rid, prefix=prefix)
            if damage and question == "third":
                assert run["status"] == "failed" and len(received) == 3
                assert "拒绝" in run["error"]
                return
            assert run["status"] == "completed", (received, run["error"])
            if tool:
                assert run["answer"].startswith("目前正在使用的工装有")
            else:
                assert run["answer"] == f"answer-{len(received)}"
            assert all(b["body_status"] == ("status_only" if tool else "available") for b in run["thinking"])
        assert len(received) == len(expected)
        async def check_storage():
            async with client.app.state.runs.store.engine.connect() as conn:
                for table in ("messages", "sessions", "t_run"):
                    rows = (await conn.exec_driver_sql("SELECT * FROM " + table)).all()
                    assert rows and not any("protocol-" in str(value) for row in rows for value in row)
        client.portal.call(check_storage)
        if tool:
            assert "protocol-" not in str(replay(client, sid, headers=headers, prefix=prefix))
    assert "protocol-" not in str(capsys.readouterr())


def test_revoked_login_discards_official_protocol_history(local):
    from support.runs import is_summary, streamed_reply, summary_response

    sent = []

    def respond(request):
        body = json.loads(request.content)
        sent.append(body)
        if is_summary(body):
            return summary_response("public-summary")
        return streamed_reply({"reasoning_content": "previous-marker"}, {"content": "answer"})

    with with_model(respond, **ENV, OPENAI_BASE_URL="https://api.deepseek.com") as client:
        client.headers.update(API)
        ids = client.post(PREFIX + "/runs", json={"input": "first"}).json()
        run = wait_run(client, ids["run_id"], prefix=PREFIX)
        block, = run["thinking"]
        assert block["body_status"] == "available"
        local.assistant = False
        page = f"{PREFIX}/runs/{ids['run_id']}/thinking/{block['reply_id']}/0?through=1"
        assert client.get(page).status_code == 403
        local.assistant = True
        next_run = client.post(PREFIX + "/runs", json={"input": "again", "session_id": ids["session_id"]}).json()
        assert wait_run(client, next_run["run_id"], prefix=PREFIX)["status"] == "completed"
        assert len(sent) == 3 and is_summary(sent[1]) and "public-summary" in str(sent[2])
        assert "previous-marker" not in str(sent)
