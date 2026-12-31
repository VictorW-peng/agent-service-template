"""Standalone Agent side of the application access v1 examples."""
import asyncio
import json
import ssl
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import httpx
import pytest
from fastapi.testclient import TestClient

from app.business.access import build_access
from app.business.foundation_client import build_client
from app.extensions import AccessTarget, Permit
from app.main import create_app


COOKIE = "app_session_tools_test"
ENV = dict(AGENT_BRIDGE_ENABLED="true", APP_ENV="test", AGENT_AUTH_MODE="required", AGENT_ID="tools-agent",
           AGENT_BRIDGE_BASE_URL="https://tools.invalid", AGENT_BRIDGE_COOKIE_NAME=COOKIE,
           AGENT_BRIDGE_TOKEN="private-service-only")
WEB = {"Cookie": COOKIE + "=private-web", "X-App-Client": "browser"}
WRITE = {**WEB, "Origin": "https://site.invalid"}
API = {"Authorization": "Bearer private-api"}
REF = "12345678-1234-4234-8234-123456789abc"
OTHER = "12345678-1234-4234-8234-123456789abd"
LOGIN = {"user_id": "42", "session_ref": REF}
SCOPE = "tooling:in-use:v1"
SOURCE = ("local", "app.business.tooling", "list_in_use_tooling")
TOOL = AccessTarget(app_id="internal", kind="tool", source=SOURCE, initiator="model", arguments={}, run_id="r1")
ITEMS = [{"id": 1, "name": "晶圆载具定位治具"}]


def error(status, code):
    return httpx.Response(status, json={"error": {"code": code}})


class Application:
    def __init__(self):
        self.calls = []
        self.failures = {}

    def __call__(self, request):
        assert request.method == "POST" and request.url.host == "tools.invalid"
        assert request.url.path.startswith("/api/internal/agent/v1/") and not request.url.query
        body = json.loads(request.content)
        operation = request.url.path.removeprefix("/api/internal/agent/v1/")
        self.calls.append((operation, body, request.headers))
        key = body["target"]["kind"] if operation == "decide" else operation
        if failure := self.failures.get(key):
            if isinstance(failure, Exception):
                raise failure
            return failure
        if operation == "resolve":
            if body["method"] != "GET" and "cookie" in request.headers and request.headers.get("origin") != WRITE["Origin"]:
                return error(403, "origin_denied")
            result = LOGIN if "cookie" in request.headers else {**LOGIN, "session_ref": OTHER}
        elif operation == "decide":
            result = {"allowed": True, "scope_ref": SCOPE} if key == "tool" else {"allowed": True}
        else:
            assert operation == "tooling/in-use"
            result = {"items": ITEMS}
        return httpx.Response(200, json=result, headers={"Set-Cookie": "server=private-cache; Path=/"})


@pytest.fixture
def bridge():
    server = Application()
    client = build_client(ENV, transport=httpx.MockTransport(server))
    policy = build_access(client)
    app = create_app()
    # No lifespan, model or storage. Exercise the installed middleware and actual API routes.
    state = app.state
    state.auth_mode, state.access_policy, state.app_id = "required", policy, "internal"
    state.timeouts = SimpleNamespace(access=5, access_recheck=15)
    state.branding, state.public_tools, state.missing = {}, AsyncMock(return_value=[]), []
    state.runs = Mock()
    runs = state.runs.for_access.return_value
    runs.accept = AsyncMock(return_value={"run_id": "r1", "session_id": "s1"})
    runs.revision = AsyncMock()

    async def stream(*args, **kwargs):
        yield None

    runs.subscribe = stream
    browser = TestClient(app)
    try:
        yield SimpleNamespace(web=browser, calls=server.calls, failures=server.failures, policy=policy,
                              client=client, runs=state.runs)
    finally:
        browser.close()


def test_two_logins_and_wire_examples(bridge, caplog):
    web = bridge.web
    extra = {"Cookie": "other=ignored; " + WEB["Cookie"], "X-User-ID": "666", "X-Agent-Service-Token": "forged"}
    first = web.get("/api/app", headers={**WEB, **extra})
    assert first.status_code == 200
    key = first.json()["viewer_key"]
    assert web.get("/api/app", headers=API).json()["viewer_key"] != key
    assert web.post("/api/runs", headers={**API, "X-Chat-Viewer": key}, json={"input": "test"}).status_code == 409
    assert web.post("/api/runs", headers=WRITE, json={"input": "test", "user_id": "666"}).status_code == 422
    assert web.post("/api/runs", headers={**WRITE, "X-Chat-Viewer": key}, json={"input": "test"}).status_code == 202
    assert web.get("/api/sessions/s1/events", headers=WEB).status_code == 200
    login, streamed = [call.args[0].login for call in bridge.runs.for_access.call_args_list]
    assert login == streamed and login.principal.user_id == "42" and login.session_ref == REF
    permit = asyncio.run(bridge.policy.decide(login, TOOL))
    assert permit == Permit(scope_ref=SCOPE, delegation=REF)
    assert asyncio.run(bridge.client.in_use(**LOGIN, run_id="r1", invocation_id="i1")) == ITEMS
    reuse = replace(TOOL, kind="reuse", source=("tool", *SOURCE), arguments=None, scope_ref=SCOPE,
                    origin_run_id="r1", run_id="r2")
    assert asyncio.run(bridge.policy.decide(login, reuse)) == Permit()
    calls = bridge.calls
    assert calls[0][:2] == ("resolve", {"app_id": "tools-agent", "method": "GET"})
    actor = {"app_id": "tools-agent", **LOGIN}
    assert calls[1][1] == {**actor, "target": {"kind": "app"}}
    assert calls[2][1] == {**actor, "target": {"kind": "agent"}}
    assert calls[4][1]["session_ref"] == OTHER
    assert calls[-3][1] == {**actor, "target": {"kind": "tool", "source": list(SOURCE), "initiator": "model",
                                               "arguments": {}, "run_id": "r1"}}
    assert calls[-2][:2] == ("tooling/in-use", {**actor, "scope_ref": SCOPE, "run_id": "r1", "invocation_id": "i1"})
    assert calls[-1][1] == {**actor, "target": {"kind": "reuse", "source": ["tool", *SOURCE], "initiator": "model",
                                               "run_id": "r2", "origin_run_id": "r1", "scope_ref": SCOPE}}
    for op, body, headers in calls:
        assert headers.get_list("X-Agent-Service-Token") == [ENV["AGENT_BRIDGE_TOKEN"]]
        assert headers["X-Request-ID"] and headers["content-type"] == "application/json"
        assert "x-user-id" not in headers and body["app_id"] == "tools-agent"
        if op == "resolve":
            if "cookie" in headers:
                assert headers["cookie"] == WEB["Cookie"] and "authorization" not in headers
                assert headers["x-app-client"] == "browser"
                if body["method"] == "POST":
                    assert headers["origin"] == WRITE["Origin"]
            else:
                assert headers["authorization"] == API["Authorization"]
        else:
            assert not {"authorization", "cookie", "origin", "x-app-client"}.intersection(headers)
    assert not any(s in first.text + repr(login) + repr(bridge.client) + caplog.text for s in (REF, OTHER, "private-"))


def test_invalid_credentials_and_web_writes_never_reach_routes(bridge):
    for headers in (list({**WEB, **API}.items()), list(API.items()) * 2, list(WEB.items()) * 2,
                    [("Cookie", WEB["Cookie"] + "; " + WEB["Cookie"])],
                    [("Authorization", "Bearer a, Bearer b")], [*API.items(), ("X-App-Client", "browser")]):
        assert bridge.web.get("/api/app", headers=headers).status_code == 400
    assert bridge.web.get("/api/app", headers={"X-User-ID": "42", "X-Session-Ref": REF}).status_code == 401
    assert not bridge.calls
    for method, path in (("POST", "runs"), ("POST", "runs/r/retry"), ("POST", "runs/r/stop"),
                         ("POST", "runs/r/confirmations/c"), ("DELETE", "sessions/s")):
        for headers in (WEB, {"Cookie": WEB["Cookie"], "Origin": WRITE["Origin"]},
                        {**WRITE, "Origin": "https://untrusted.invalid"}, [*WRITE.items(), ("Origin", WRITE["Origin"])]):
            response = bridge.web.request(method, "/api/" + path, headers=headers)
            assert (response.status_code, response.json()["code"]) == (403, "origin_denied")
    assert all(op == "resolve" for op, *_ in bridge.calls)
    bridge.runs.for_access.assert_not_called()
    assert bridge.web.post("/api/runs", headers=API, json={"input": "test"}).status_code == 202


@pytest.mark.parametrize("stage,failure,status", [
    ("resolve", error(400, "invalid_request"), 400), ("resolve", error(401, "unauthenticated"), 401),
    ("resolve", error(403, "origin_denied"), 403), ("app", error(403, "access_denied"), 403),
    ("agent", error(403, "access_denied"), 403), ("agent", error(401, "unauthenticated"), 403),
    ("resolve", error(403, "service_denied"), 503), ("agent", error(403, "service_denied"), 503),
    ("app", error(503, "access_unavailable"), 503), ("resolve", httpx.ReadTimeout("private-error"), 503),
    ("resolve", httpx.Response(200, json={"user_id": "42"}), 503),
    ("resolve", httpx.Response(200, json={**LOGIN, "user_id": 42}), 503),
    ("resolve", httpx.Response(200, json={**LOGIN, "session_ref": ""}), 503),
    ("agent", httpx.Response(200, json={"allowed": 1}), 503),
    ("agent", httpx.Response(200, content=b'{"allowed":false,"allowed":true}',
                             headers={"Content-Type": "application/json"}), 503),
    ("app", httpx.Response(302, headers={"Location": "https://other.invalid"}), 503),
    ("app", httpx.Response(200, text="private-invalid-response"), 503),
])
def test_fail_closed(bridge, caplog, stage, failure, status):
    bridge.failures[stage] = failure
    response = bridge.web.post("/api/runs", headers=API, json={"input": "private-question"})
    assert response.status_code == status and response.headers["cache-control"] == "no-store"
    assert not any(s in caplog.text + response.text for s in ("private-", REF, OTHER))
    assert len(bridge.calls) == {"resolve": 1, "app": 2, "agent": 3}[stage]
    bridge.runs.for_access.assert_not_called()


def test_target_and_data_are_rechecked(bridge):
    bridge.web.post("/api/runs", headers=WRITE, json={"input": "test"})
    login = bridge.runs.for_access.call_args.args[0].login
    for tamper in (dict(app_id="tools-agent"), dict(arguments={"user_id": "1"}), dict(context={"id": 1}),
                   dict(initiator="business"), dict(source=("local", "other", "lookup")), dict(kind="data"),
                   dict(kind="object"), dict(kind="knowledge_manage"), dict(kind="reuse"), dict(run_id=None)):
        assert asyncio.run(bridge.policy.decide(login, replace(TOOL, **tamper))) is None
    assert len(bridge.calls) == 3
    assert asyncio.run(bridge.policy.decide(login, TOOL)).scope_ref == SCOPE
    bridge.failures["tool"] = error(403, "access_denied")
    assert asyncio.run(bridge.policy.decide(login, TOOL)) is None
    bridge.failures["tool"] = error(403, "service_denied")
    with pytest.raises(RuntimeError):
        asyncio.run(bridge.policy.decide(login, TOOL))
    bridge.failures["tool"] = httpx.Response(200, json={"allowed": True, "scope_ref": "wrong"})
    with pytest.raises(RuntimeError):
        asyncio.run(bridge.policy.decide(login, TOOL))
    for failure, exc in ((error(401, "unauthenticated"), PermissionError),
                         (error(403, "access_denied"), PermissionError), (error(403, "service_denied"), RuntimeError),
                         (httpx.ReadTimeout("private-transport"), RuntimeError),
                         (httpx.Response(200, json={"items": [{"name": "private-data", "id": True}]}), RuntimeError),
                         (httpx.Response(200, json={"items": [{**ITEMS[0], "extra": "private-data"}]}), RuntimeError)):
        bridge.failures["tooling/in-use"] = failure
        with pytest.raises(exc) as caught:
            asyncio.run(bridge.client.in_use(**LOGIN, run_id="r1", invocation_id="i1"))
        assert "private-" not in str(caught.value)
    bridge.failures["tooling/in-use"] = httpx.Response(200, json={"items": []})
    assert asyncio.run(bridge.client.in_use(**LOGIN, run_id="r1", invocation_id="i1")) == []


def test_transport_is_pooled_without_sharing_credentials(monkeypatch):
    server = Application()
    context = httpx.create_ssl_context(trust_env=False)
    assert context.check_hostname and context.verify_mode == ssl.CERT_REQUIRED
    load = Mock(return_value=context)
    monkeypatch.setattr(httpx, "create_ssl_context", load)
    assert build_client({"AGENT_BRIDGE_ENABLED": "false"}) is None
    build_client(ENV, transport=httpx.MockTransport(server))
    load.assert_not_called()
    exchanges, closed = [], []

    class Exchange(httpx.AsyncHTTPTransport):
        def __init__(self, *, verify, trust_env):
            assert trust_env is False and verify is context
            super().__init__(verify=verify, trust_env=trust_env)

        async def handle_async_request(self, request):
            exchanges.append(self)
            return server(request)

        async def aclose(self):
            await super().aclose()
            closed.append(self)

    monkeypatch.setattr(httpx, "AsyncHTTPTransport", Exchange)
    client = build_client(ENV)
    load.assert_called_once_with(trust_env=False)

    async def cycle():
        await client.resolve("GET", WEB)
        for kind in ("app", "agent"):
            await client.decide(**LOGIN, target={"kind": kind})
        await client.in_use(**LOGIN, run_id="r1", invocation_id="i1")
        assert not closed
        await client.aclose()

    asyncio.run(cycle())
    load.assert_called_once()
    assert len(closed) == 1 and exchanges == closed * 4
    assert all("cookie" not in headers for _, _, headers in server.calls[1:])


def test_configuration_is_explicit_and_fixed():
    assert build_client({}) is None
    assert build_client({"AGENT_BRIDGE_ENABLED": "false"}) is None
    assert build_client({**ENV, "AGENT_BRIDGE_BASE_URL": "http://127.0.0.1:15011/"}).app_id == "tools-agent"
    for overrides in (dict(AGENT_ID=""), dict(AGENT_BRIDGE_TOKEN=""), dict(AGENT_BRIDGE_COOKIE_NAME=""),
                      dict(AGENT_BRIDGE_TOKEN="private-one,private-two"),
                      dict(AGENT_AUTH_MODE="development"), dict(AGENT_BRIDGE_ENABLED="typo"),
                      dict(AGENT_BRIDGE_BASE_URL="https://private-user@host.invalid"),
                      dict(AGENT_BRIDGE_BASE_URL="https://host.invalid/path"),
                      dict(AGENT_BRIDGE_BASE_URL="https://host.invalid:99999"),
                      dict(MCP_SERVICE_AUTH_VALUE=ENV["AGENT_BRIDGE_TOKEN"]),
                      dict(AGENT_BRIDGE_BASE_URL="http://host.invalid"),
                      dict(AGENT_BRIDGE_BASE_URL="http://127.0.0.1:8080", AGENT_CONTAINER="1"),
                      dict(AGENT_BRIDGE_BASE_URL="https://localhost", AGENT_CONTAINER="1"),
                      dict(AGENT_BRIDGE_BASE_URL="http://127.0.0.1:8080", APP_ENV="production")):
        with pytest.raises(ValueError) as caught:
            build_client({**ENV, **overrides})
        assert "private-" not in str(caught.value)
