"""Exercise startup and management through the service and WeKnora HTTP boundaries."""
import json
from dataclasses import replace

import httpx
import pytest

from app.bootstrap import application
from app.extensions import Documents, KnowledgeTarget, WholeLibrary
from support.access import TestAccess
from support.knowledge import configuration, deployment
from support.runs import model_stream, replay, wait_run, with_model


@pytest.mark.anyio
@pytest.mark.parametrize("declared", [False, True])
async def test_knowledge_bounds_streaming_responses_and_ignores_proxy_settings(monkeypatch, declared):
    from app.framework.knowledge import weknora
    from app.framework.knowledge.config import KnowledgeConfig

    payload = b'{"success":true,"data":[]}'
    monkeypatch.setattr(weknora, "MAX_RESPONSE_BYTES", len(payload))
    monkeypatch.setenv("TEST_KNOWLEDGE_API_KEY", "private-marker")
    streams = []

    class Oversized(httpx.AsyncByteStream):
        closed = False

        async def __aiter__(self):
            assert not declared
            yield payload
            yield b" "
            pytest.fail("read past the response budget")

        async def aclose(self):
            self.closed = True

    async def receive(transport, request):
        assert request.headers["Accept-Encoding"] == "identity"
        headers = {"Content-Length": str(len(payload) + 1)} if declared else {}
        streams.append(Oversized())
        return httpx.Response(200, headers=headers, stream=streams[-1])

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", receive)
    async with weknora.open_knowledge(KnowledgeConfig.model_validate(configuration())) as service:
        assert service.client.trust_env is False
        assert await service.directory() == ("unavailable", [])
        assert (await service.search("safety", "A08", WholeLibrary())).status == "unavailable"
    assert len(streams) == 2 and all(stream.closed for stream in streams)


@pytest.mark.parametrize("key", [
    "DATABASE_PASSWORD", "TOKEN_SECRET", "AGENT_BRIDGE_TOKEN", "OPENAI_API_KEY", "AGENT_MCP_BEARER_TOKEN",
    "MCP_DELEGATION_SECRET", "MCP_CUSTOM_TOKEN", "mcp_custom_token", "database_password", "SERVER_PORT",
])
def test_knowledge_rejects_other_service_inputs(key):
    from app.framework.knowledge.config import KnowledgeConfig

    with pytest.raises(ValueError, match="key_env"):
        KnowledgeConfig.model_validate(configuration(key_env=key))


def test_enabled_requires_key_before_startup(deployment, monkeypatch):
    monkeypatch.delenv("TEST_KNOWLEDGE_API_KEY")
    with pytest.raises(ValueError, match="AGENT_KNOWLEDGE_CONFIG.*key_env"):
        with with_model(None):
            pytest.fail("missing key was ignored")


@pytest.mark.parametrize("invalid", [
    "{", "[]", '{"mode":"off","mode":"off"}',
    {"mode": "unsupported"}, {"api_key": "private-marker"}, {"key_env": " "},
    {"base_url": "ftp://private-marker"}, {"base_url": "https://user:private-marker@host/api"},
    {"base_url": "https://bad host/api"}, {"base_url": "http://host:99999"},
    {"base_url": "https://host/?key=private-marker"},
    {"timeout_seconds": 0}, {"timeout_seconds": float("inf")}, {"timeout_seconds": True},
    {"match_count": False}, {"match_count": 0}, {"match_count": 201}, {"match_count": 2.5},
    {"vector_threshold": -1}, {"vector_threshold": 1.1}, {"vector_threshold": float("nan")},
    {"max_chunk_chars": 0}, {"max_total_chars": "100"},
    {"libraries": {}}, {"libraries": {" ": {"id": "kb-1", "enabled": True}}},
    {"libraries": {"safety": {"id": "kb-1", "enabled": 1}}},
    {"libraries": {"safety": {"id": "kb-1", "enabled": True},
                   "manual": {"id": "kb-1", "enabled": False}}},
    json.dumps(configuration()).replace('"safety":', '"safety": {}, "safety":'),
])
def test_invalid_deployments_never_echo_values(deployment, invalid):
    text = invalid if isinstance(invalid, str) else json.dumps(configuration(**invalid))
    deployment.write_text(text, "utf-8")
    with pytest.raises(ValueError, match="AGENT_KNOWLEDGE_CONFIG") as error:
        with with_model(None):
            pytest.fail("invalid deployment was ignored")
    assert "private-marker" not in str(error.value)


def test_deployment_must_stay_under_service_root(deployment, monkeypatch):
    monkeypatch.setenv("AGENT_KNOWLEDGE_CONFIG", "../private-marker.json")
    with pytest.raises(ValueError, match="AGENT_KNOWLEDGE_CONFIG") as error:
        with with_model(None):
            pytest.fail("external path was ignored")
    assert "private-marker" not in str(error.value)


def test_unconfigured_chat_preserves_stream_and_followup(monkeypatch):
    requests = []

    async def unexpected(*args):
        pytest.fail("unconfigured knowledge request")

    def respond(request):
        requests.append(json.loads(request.content))
        return model_stream({"content": f"reply-{len(requests)}"}, "stop")

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", unexpected)
    auth = TestAccess()
    with with_model(respond, business=replace(application, access=auth.policy)) as client:
        assert client.post("/api/knowledge/check").json() == {"status": "disabled"}
        first = client.post("/api/runs", json={"input": "first"}).json()
        sid = first["session_id"]
        assert wait_run(client, first["run_id"])["answer"] == "reply-1"
        assert any(item["type"] == "answer.delta" for item in replay(client, sid))
        second = client.post("/api/runs", json={"session_id": sid, "input": "followup"}).json()
        assert wait_run(client, second["run_id"])["answer"] == "reply-2"
        assert "reply-1" in json.dumps(requests[1]["messages"])
        assert "search_knowledge" not in json.dumps(requests)
        history = client.get(f"/api/sessions/{sid}").text
        assert "reply-1" in history and "reply-2" in history


def test_management_needs_explicit_grant_even_when_off(deployment, monkeypatch):
    deployment.write_text('{"mode":"off"}', "utf-8")
    monkeypatch.delenv("TEST_KNOWLEDGE_API_KEY")
    with with_model(None) as client:
        assert client.post("/api/knowledge/check").status_code == 403
        assert client.get("/api/knowledge/libraries").status_code == 403
        assert client.post("/api/knowledge/test", json={"query": "A08"}).status_code == 403

    auth = TestAccess()
    auth.denied.add(("bob", "knowledge_manage"))
    business = replace(application, access=auth.policy)
    with with_model(None, business=business, AGENT_AUTH_MODE="required", AGENT_API_PREFIX="/kb/v2") as client:
        for method, path in ((client.post, "/kb/v2/knowledge/check"), (client.get, "/kb/v2/knowledge/libraries")):
            assert method(path).status_code == 401
            assert method(path, headers=auth.headers("bob")).status_code == 403
            assert method(path, headers=auth.headers("alice")).json() == {"status": "disabled"}
            assert method(path + "?id=kb-3", headers=auth.headers("alice")).status_code == 422
        path = "/kb/v2/knowledge/test"
        assert client.post(path, json={"query": "A08"}).status_code == 401
        assert client.post(path, json={"query": "A08"}, headers=auth.headers("bob")).status_code == 403
        assert client.post(path, json={"query": "A08"}, headers=auth.headers("alice")).json() == {"status": "disabled"}
        assert client.post("/kb/v2/knowledge/check", headers=auth.headers("alice"),
                           json={"base_url": "elsewhere"}).status_code == 422


def test_directory_follows_deployment_and_personal_scope_without_binding_changes(deployment, monkeypatch):
    requests, targets = [], []
    auth = TestAccess()
    auth.denied.add(("bob", "knowledge_manage"))

    async def scope(login, target):
        assert isinstance(target, KnowledgeTarget)
        targets.append((login.principal.user_id, target.library_id, target.name, target.context))
        if target.library_id == "kb-other":
            return Documents(frozenset({"doc-7"}))
        if target.name in ("safety", "manual"):
            return WholeLibrary()
        return None

    async def receive(transport, request):
        requests.append((request.method, str(request.url), request.headers["X-API-Key"]))
        return httpx.Response(200, json={"success": True, "total": 98, "data": [
            {"id": "kb-1", "name": "Safety", "owner": "private-marker"},
            {"id": "kb-2", "name": "Manual"},
            {"id": "kb-other", "name": "Unbound"},
            {"id": "hidden", "name": "Restricted"},
        ]})

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", receive)
    business = replace(application, access=replace(auth.policy, knowledge_scope=scope))
    options = dict(business=business, AGENT_AUTH_MODE="required")
    with with_model(None, **options) as client:
        assert client.post("/api/knowledge/check", headers=auth.headers("bob")).status_code == 403
        assert client.get("/api/knowledge/libraries", headers=auth.headers("bob")).status_code == 403
        assert not requests
        client.headers.update(auth.headers("alice"))
        assert client.post("/api/knowledge/check").json() == {"status": "ok", "bindings": []}
        assert client.get("/api/knowledge/libraries").json() == {"status": "ok", "libraries": [
            {"id": "kb-1", "name": "Safety", "library": "safety", "status": "enabled"},
            {"id": "kb-other", "name": "Unbound"},
        ]}
    assert requests == [("GET", "https://knowledge.test/api/v1/knowledge-bases", "private-marker")] * 2
    assert ("alice", "kb-other", None, None) in targets
    assert ("alice", "kb-1", "safety", None) in targets

    second = configuration(base_url="https://second.test/v1/", libraries={
        "manual": {"id": "kb-1", "enabled": False},
        "safety": {"id": "kb-2", "enabled": True},
        "hidden": {"id": "hidden", "enabled": False},
    })
    path = deployment.with_name("knowledge.local.json")
    original = json.dumps(second)
    path.write_text(original, "utf-8")
    with with_model(None, AGENT_KNOWLEDGE_CONFIG=path.name, **options) as client:
        client.headers.update(auth.headers("alice"))
        expected = {"status": "ok", "bindings": [{"library": "manual", "status": "disabled"}]}
        assert client.post("/api/knowledge/check").json() == expected
        assert client.get("/api/knowledge/libraries").json() == {"status": "ok", "libraries": [
            {"id": "kb-1", "name": "Safety", "library": "manual", "status": "disabled"},
            {"id": "kb-2", "name": "Manual", "library": "safety", "status": "enabled"},
            {"id": "kb-other", "name": "Unbound"},
        ]}
        assert client.post("/api/knowledge/check").json() == expected
    assert path.read_text("utf-8") == original
    assert requests[2:] == [("GET", "https://second.test/v1/knowledge-bases", "private-marker")] * 3


def test_connection_failures_do_not_block_chat_or_change_bindings(deployment, monkeypatch):
    responses = [
        httpx.ConnectError("private-marker"), httpx.ReadTimeout("private-marker"),
        httpx.Response(401, text="private-marker"), httpx.Response(403, text="private-marker"),
        httpx.Response(404, text="private-marker"), httpx.Response(200, text="private-marker"),
        httpx.Response(200, json={"success": False, "data": []}),
        httpx.Response(200, json={"success": True, "data": [{"name": "missing-id"}]}),
        httpx.Response(200, json={"success": True, "data": [{"name": "Safety", "id": "kb-1"}]}),
    ]

    async def scope(login, target):
        return WholeLibrary()

    async def receive(transport, request):
        response = responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", receive)
    business = replace(application, access=replace(TestAccess().policy, knowledge_scope=scope))
    with with_model(lambda _: model_stream({"content": "ordinary"}, "stop"), business=business) as client:
        assert len(responses) == 9
        assert client.post("/api/knowledge/check").json() == {"status": "unavailable"}
        rid = client.post("/api/runs", json={"input": "hello"}).json()["run_id"]
        assert wait_run(client, rid)["answer"] == "ordinary"
        for status in ("timeout", "authentication_failed", "authentication_failed",
                       "unavailable", "unavailable", "unavailable", "unavailable"):
            assert client.post("/api/knowledge/check").json() == {"status": status}
        assert client.get("/api/knowledge/libraries").json() == {"status": "ok", "libraries": [
            {"id": "kb-1", "name": "Safety", "library": "safety", "status": "enabled"},
        ]}


def test_all_disabled_still_checks_connection_and_current_read_access(deployment, monkeypatch):
    deployment.write_text(json.dumps(configuration(libraries={
        "safety": {"id": "kb-1", "enabled": False},
    })), "utf-8")
    grants = iter([WholeLibrary(), Documents(frozenset()), True, TimeoutError("private-marker")])

    async def scope(login, target):
        grant = next(grants)
        if isinstance(grant, Exception):
            raise grant
        return grant

    async def receive(transport, request):
        assert request.method == "GET" and request.url.path.endswith("/knowledge-bases")
        return httpx.Response(200, json={"success": True, "data": []})

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", receive)
    business = replace(application, access=replace(TestAccess().policy, knowledge_scope=scope))
    with with_model(None, business=business) as client:
        assert client.post("/api/knowledge/check").json() == {
            "status": "ok", "bindings": [{"library": "safety", "status": "disabled"}]}
        assert client.post("/api/knowledge/check").json() == {"status": "ok", "bindings": []}
        for _ in range(2):
            result = client.post("/api/knowledge/check")
            assert result.status_code == 503
            assert "private-marker" not in result.text


def test_invalid_read_policy_rejected_on_startup():
    business = replace(application, access=replace(TestAccess().policy, knowledge_scope=lambda *_: True))
    with pytest.raises(ValueError, match="access.knowledge_scope"):
        with with_model(None, business=business):
            pytest.fail("synchronous read policy was ignored")
