"""Exercise the shipped business entry, v1 access bridge and SDK against offline peers."""
import asyncio
import json
import os
import runpy
from pathlib import Path
from threading import Event
from unittest.mock import patch

import httpx
import pytest

from app.business import agent
from support.runs import find_response, model_stream, replay, wait_run, with_model
from support.tool_audit import audit_rows


ENV = dict(APP_ENV="local", AGENT_AUTH_MODE="required", AGENT_ID="tools-agent", AGENT_BRIDGE_ENABLED="true",
           AGENT_BRIDGE_BASE_URL="https://application.invalid", AGENT_BRIDGE_COOKIE_NAME="app_session_tools_local",
           AGENT_BRIDGE_TOKEN="service-only-test-value")
COOKIE = {"Cookie": "app_session_tools_local=web-test-value", "X-App-Client": "browser"}
API = {"Authorization": "Bearer api-test-value"}
ORIGIN = "https://site.invalid"
TOOL = "list_in_use_tooling"
SOURCE = ["local", "app.business.tooling", TOOL]
SCOPE = "tooling:in-use:v1"
QUESTION = "目前有哪些工装正在使用"


def entry(**overrides):
    # Re-evaluate the same module-level wiring without replacing another test's imported application.
    with patch.dict(os.environ, {**ENV, **overrides}):
        return runpy.run_path(agent.__file__, run_name="app.business.agent")["application"]


def test_collection_isolates_only_template_settings():
    settings = {**ENV, "AGENT_LIGHT_ENABLED": "true", "AUTH_WEB_ORIGINS": ORIGIN,
                "AUTH_COOKIE_PATH": "/tools/", "AUTH_COOKIE_PERSISTENT": "false", "AUTH_EXPIRE_MINUTES": "1"}
    with patch.dict(os.environ, {**settings, "AUTH_BUSINESS_SPECIFIC": "keep"}):
        runpy.run_path(str(Path(__file__).parents[1] / "conftest.py"))
        assert settings.keys().isdisjoint(os.environ)
        assert os.environ["AUTH_BUSINESS_SPECIFIC"] == "keep"
        assert agent.build_application().access is None


def test_bridge_is_opt_in_and_never_falls_back():
    plain = entry(AGENT_BRIDGE_ENABLED="false", AGENT_AUTH_MODE="development", AGENT_BRIDGE_TOKEN="")
    assert plain.access is plain.bind is None and plain.local_tools == ()
    for bad in (dict(AGENT_AUTH_MODE="development"), dict(AGENT_BRIDGE_TOKEN=""),
                dict(AGENT_ID=""), dict(AGENT_BRIDGE_BASE_URL=""), dict(AGENT_BRIDGE_COOKIE_NAME="")):
        with pytest.raises(ValueError):
            entry(**bad)


@pytest.mark.parametrize(("bad", "key"), [
    ({"AGENT_API_PREFIX": "/custom"}, "AGENT_API_PREFIX"),
    ({"AGENT_LIGHT_ENABLED": "true"}, "AGENT_API_PREFIX"),
    ({"AGENT_LIGHT_ENABLED": "invalid"}, "AGENT_LIGHT_ENABLED"),
])
def test_bridge_entry_rejects_conflicting_routes(bad, key):
    with pytest.raises(ValueError, match=key):
        entry(**bad)


def deterministic_model(request):
    """OpenAI test responder reusable with a real application peer via support.runs.with_model."""
    last = json.loads(request.content)["messages"][-1]
    if last["role"] == "user":
        return find_response(TOOL)
    if last.get("tool_call_id") == "find-0":
        call = {"index": 0, "id": "lookup", "type": "function", "function": {"name": TOOL, "arguments": "{}"}}
        return model_stream({"role": "assistant", "tool_calls": [call]}, "tool_calls")
    return model_stream({"content": "虚构工装"}, "stop")


class ApplicationPeer:
    def __init__(self, headers):
        self.headers = headers
        self.ref = ("12345678-1234-4234-8234-123456789abc" if headers == COOKIE
                    else "12345678-1234-4234-8234-123456789def")
        self.allowed = True
        self.name = "晶圆载具定位治具"
        self.queries = []
        self.reused = []

    def __call__(self, request):
        assert request.method == "POST" and request.url.host == "application.invalid"
        assert request.headers.get_list("X-Agent-Service-Token") == [ENV["AGENT_BRIDGE_TOKEN"]]
        assert request.headers["X-Request-ID"]
        body = json.loads(request.content)
        assert body.pop("app_id") == ENV["AGENT_ID"]
        login = {"user_id": "42", "session_ref": self.ref}
        if request.url.path == "/api/internal/agent/v1/resolve":
            assert body in ({"method": "GET"}, {"method": "POST"})
            for header, value in self.headers.items():
                assert request.headers[header] == value
            if self.headers == COOKIE and body["method"] == "POST":
                assert request.headers["origin"] == ORIGIN
            return httpx.Response(200, json=login)
        assert not {"cookie", "authorization", "x-app-client", "origin"}.intersection(request.headers)
        assert {key: body.pop(key) for key in login} == login
        if request.url.path == "/api/internal/agent/v1/decide":
            target = body["target"]
            if target in ({"kind": "app"}, {"kind": "agent"}):
                return httpx.Response(200, json={"allowed": True})
            if target["kind"] == "reuse":
                assert target == {"kind": "reuse", "source": ["tool", *SOURCE], "initiator": "model",
                                  "scope_ref": SCOPE, "run_id": target["run_id"],
                                  "origin_run_id": target["origin_run_id"]}
                self.reused.append(target["origin_run_id"])
            else:
                assert target == {"kind": "tool", "source": SOURCE, "initiator": "model",
                                  "arguments": {}, "run_id": target["run_id"]}
            if not self.allowed:
                return httpx.Response(403, json={"error": {"code": "access_denied"}})
            grant = {"allowed": True}
            if target["kind"] == "tool":
                grant["scope_ref"] = SCOPE
            return httpx.Response(200, json=grant)
        assert request.url.path == "/api/internal/agent/v1/tooling/in-use"
        assert self.allowed and body.pop("scope_ref") == SCOPE
        assert set(body) == {"run_id", "invocation_id"}
        self.queries.append((body["run_id"], body["invocation_id"]))
        return httpx.Response(200, json={"items": [{"id": 1, "name": self.name}]})


def test_removing_tooling_keeps_authentication(monkeypatch):
    peer = ApplicationPeer(API)
    monkeypatch.setattr(httpx, "AsyncHTTPTransport", lambda **kwargs: httpx.MockTransport(peer))
    with patch.dict(os.environ, ENV):
        business = agent.build_application(include_tooling=False)
    assert business.access and not business.local_tools and business.bind is None
    with with_model(None, business=business, DATABASE_TYPE="postgresql", **ENV) as client:
        assert client.get("/api/app").status_code == 401
        assert client.get("/api/app", headers=API).json()["tools"] == []


@pytest.mark.parametrize("headers", [COOKIE, API], ids=["web", "bearer"])
def test_composed_ledger(headers, monkeypatch, capsys):
    peer = ApplicationPeer(headers)
    monkeypatch.setattr(httpx, "AsyncHTTPTransport", lambda **kwargs: httpx.MockTransport(peer))
    opened = Event()
    requests = []

    async def respond(request):
        assert await asyncio.to_thread(opened.wait, 5)
        requests.append(request.content.decode())
        return deterministic_model(request)

    with with_model(respond, business=entry(), DATABASE_TYPE="postgresql", **ENV) as client:
        assert client.app.state.app_id != ENV["AGENT_ID"]
        paths = client.app.openapi()["paths"]
        assert "/api/runs" in paths and not any(path.startswith(("/api/internal", "/api/auth", "/mcp")) for path in paths)
        assert client.get("/api/app").status_code == 401
        client.headers.update(headers)
        app = client.get("/api/app").json()
        assert [tool["name"] for tool in app["tools"]] == [TOOL]
        if headers == COOKIE:
            client.headers["X-Chat-Viewer"] = app["viewer_key"]
        write = {"Origin": ORIGIN} if headers == COOKIE else {}
        for path in ("/api/auth/login", "/api/internal/agent/v1/resolve", "/api/internal/agent/v1/decide",
                     "/api/internal/agent/v1/tooling/in-use", "/mcp"):
            assert client.post(path, headers=write).status_code == 404

        def submit(**extra):
            response = client.post("/api/runs", json={"input": QUESTION, **extra}, headers=write)
            assert response.status_code == 202
            return response.json()

        first = submit()
        sid = first["session_id"]
        stream_headers = {**headers, "X-Chat-Viewer": app["viewer_key"]} if headers == COOKIE else headers
        cursors = []
        live = replay(client, sid, live=True, headers=stream_headers, opened=opened, cursors=cursors)
        answer = wait_run(client, first["run_id"])
        assert answer["status"] == "completed" and answer["answer"] == f"目前正在使用的工装有{peer.name}。"
        assert "".join(event["text"] for event in live if event["type"] == "answer.delta") == answer["answer"]
        tail = replay(client, sid, last_id=cursors[-2], headers=stream_headers)
        assert [event["type"] for event in tail] == ["run.ended"]

        peer.name = "替换后的量具"
        second = wait_run(client, submit(session_id=sid)["run_id"])
        assert second["answer"] == f"目前正在使用的工装有{peer.name}。"
        peer.allowed = False
        denied = wait_run(client, submit(session_id=sid)["run_id"])
        assert denied["answer"] == "无权查询在用工装。"
        assert first["run_id"] in peer.reused
        assert client.get(f"/api/sessions/{sid}").json()["runs"] == [answer, second, denied]
        audits = audit_rows(client)
        assert len(audits) == 3
        assert peer.queries == [(row["run_no"], row["invocation_id"]) for row in audits[:2]]
        assert all(row["owner_id"] == "42" and row["tool_name"] == TOOL for row in audits)
        assert [row["authorization"] for row in audits] == ["allowed", "allowed", "denied"]
        exposed = str((app, live, tail, answer, second, denied, audits, requests, capsys.readouterr().err))
        for secret in (peer.ref, ENV["AGENT_BRIDGE_TOKEN"], "web-test-value", "api-test-value", "虚构工装"):
            assert secret not in exposed
