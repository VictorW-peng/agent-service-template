"""Observe original access and delivered history at HTTP and SDK request boundaries."""
import json
from dataclasses import replace

from app.bootstrap import application
from app.extensions import ContextPolicy, Documents, KnowledgePlan, ReadOnly, RunHooks, tool_policy
from support.access import TestAccess
from support.knowledge import chunk, deployment, search_response, weknora
from support.runs import find_first, model_stream, read_marker, replay, wait_run, with_model
from .test_history_access import Device, Grants, authorize
from .test_knowledge_auto import ask, assistant, configure, whole


def test_original_requires_current_document_access_and_run_owner(deployment, weknora):
    configure(deployment)
    weknora(search_response(chunk(url="https://untrusted.test/doc-7"), chunk(id="unused")))
    grants = TestAccess()
    grants.denied.add(("alice", "knowledge_manage"))
    opened = []
    allowed = {"doc-7"}

    async def scope(login, target):
        if allowed is None:
            raise TimeoutError("sensitive")
        return Documents(frozenset(allowed))

    async def original(login, source):
        opened.append((login.principal.user_id, source))
        return f"https://documents.test/login/{source.document_id}/{source.chunk_id}"

    app = replace(application, access=replace(grants.policy, knowledge_scope=scope), open_original=original)
    with with_model(lambda _: model_stream({"content": "检查[1]。"}, "stop"),
                    business=app, AGENT_AUTH_MODE="required") as client:
        client.headers.update(grants.headers("alice"))
        first = ask(client)
        path = f"/api/runs/{first['run_id']}"
        url = path + "/citations/1/original"
        assert client.get(url, headers=grants.headers("bob")).status_code == 404
        assert client.get(path + "/citations/2/original").status_code == 404
        assert client.get(url + "?document_id=other").status_code == 422
        result = client.get(url)
        assert result.headers["cache-control"] == "no-store"
        assert result.json() == {"url": "https://documents.test/login/doc-7/part-3"}
        allowed = {"other"}
        assert client.get(url).status_code == 403
        assert client.get(path).json() == first
        allowed = None
        unavailable = client.get(url)
        assert unavailable.status_code == 503 and "sensitive" not in unavailable.text
        grants.denied.add(("alice", "agent"))
        assert client.get(path).status_code == client.get(url).status_code == 403
    (user, source), = opened
    assert user == "alice" and source.location is None
    assert source.public() == dict(library="safety", document_id="doc-7", chunk_id="part-3", title="规程")


def test_revocation_during_original_resolution_discards_the_entry(deployment, weknora):
    configure(deployment)
    weknora(search_response(chunk()))
    allowed = {"doc-7"}

    async def scope(login, target):
        return Documents(frozenset(allowed))

    async def original(login, source):
        allowed.clear()
        return "https://documents.test/view"

    with with_model(lambda _: model_stream({"content": "检查[1]。"}, "stop"),
                    business=assistant(scope, open_original=original)) as client:
        run = ask(client)
        response = client.get(f"/api/runs/{run['run_id']}/citations/1/original")
    assert response.status_code == 403 and "documents.test" not in response.text


def test_only_credential_free_original_entries_are_returned(deployment, weknora):
    configure(deployment)
    weknora(search_response(chunk(source_locators=[dict(type="pdf", page=8)])))
    address = "https://documents.test/view?doc=doc-7#/reader?page=8"

    async def original(login, source):
        assert source.location == {"page": 8}
        return address

    with with_model(lambda _: model_stream({"content": "检查[1]。"}, "stop"),
                    business=assistant(open_original=original)) as client:
        first = ask(client)
        url = f"/api/runs/{first['run_id']}/citations/1/original"
        assert client.get(url).json() == {"url": address}
        for address in (None, "javascript:alert(1)", "https://alice:secret@documents.test",
                        "https://documents.test/path/private-marker",
                        "https://documents.test/view?token=secret", "https://documents.test/#/view?signature=secret"):
            result = client.get(url)
            assert result.status_code == 404 and "secret" not in result.text and "private-marker" not in result.text


def test_original_resolver_must_accept_login_and_source_asynchronously():
    import pytest

    async def invalid(login):
        return None

    for callback in (lambda login, source: None, invalid):
        app = assistant(open_original=callback)
        with pytest.raises(ValueError, match="open_original"), with_model(None, business=app):
            pytest.fail("Invalid resolver accepted")


def test_original_cannot_follow_a_changed_library_or_instance(deployment, weknora, tmp_path):
    configure(deployment)
    weknora(search_response(chunk()))
    options = dict(default_storage=True, AGENT_WORKSPACE_DIR=str(tmp_path))
    with with_model(lambda _: model_stream({"content": "检查[1]。"}, "stop"),
                    business=assistant(), **options) as client:
        first = ask(client)
        path = f"/api/runs/{first['run_id']}"
        url = path + "/citations/1/original"
        assert client.get(url).status_code == 404

    async def original(login, source):
        return "https://documents.test/view"

    app = assistant(open_original=original)
    for change in (
        dict(libraries={"safety": {"id": "kb-1", "enabled": False}}),
        dict(libraries={"safety": {"id": "kb-2", "enabled": True}}),
        dict(base_url="https://other.test/api/v1"),
        dict(mode="off"),
    ):
        configure(deployment, **change)
        with with_model(None, business=app, **options) as client:
            assert client.get(path).json() == first
            assert client.get(url).status_code == 404


def test_restart_and_authorization_rebuild_explain_only_delivered_sources(deployment, weknora, tmp_path):
    from agentscope.middleware import MiddlewareBase

    configure(deployment)
    queries = weknora(search_response(
        chunk(content="session-private", knowledge_title="published-title"),
        chunk(id="unused", knowledge_title="unused-title"),
        chunk(knowledge_id="other", content="out-of-scope"),
    ))
    grants, requests, restored = Grants(), [], []
    allowed = {"doc-7"}

    async def scope(login, target):
        return Documents(frozenset(allowed))

    class ObserveHistory(MiddlewareBase):
        async def on_reply(self, agent, input_kwargs, next_handler):
            restored.append(str([msg.model_dump(mode="json") for msg in agent.state.context]))
            async for item in next_handler(**input_kwargs):
                yield item

    def bind(run):
        if run.context:
            return RunHooks()
        return RunHooks(knowledge=KnowledgePlan(mode="off"), middlewares=(ObserveHistory(),))

    @find_first("read_marker")
    def model(request):
        requests.append(str(json.loads(request.content)["messages"]))
        if len(requests) == 1:
            return model_stream({"reasoning_content": "session-private", "tool_calls": [
                dict(index=0, id="marker", type="function", function=dict(name="read_marker", arguments="{}")),
            ]}, "tool_calls")
        if len(requests) == 2:
            return model_stream({"reasoning_content": "unused-title", "content": "已交付答复[1]。"}, "stop")
        return model_stream({"content": "解释。"}, "stop")

    app = replace(application, access=replace(grants.policy, knowledge_scope=scope), local_tools=(read_marker,),
                  context=ContextPolicy(Device, authorize), bind=bind)
    options = dict(business=app, default_storage=True, AGENT_WORKSPACE_DIR=str(tmp_path))
    with with_model(model, **options) as client:
        first = ask(client, context=dict(name="A08"))
        sid = first["session_id"]
        for live in (False, True):
            frames = replay(client, sid, live=live)
            assert "session-private" not in str(frames) and "unused-title" not in str(frames)
            assert all(e["type"] != "thinking.delta" for e in frames)
    assert first["status"] == "completed" and "session-private" in requests[0]
    assert "out-of-scope" not in str(requests)
    assert "session-private" not in first["answer"]
    assert "session-private" not in str(first)
    allowed.clear()
    with with_model(model, **options) as client:
        assert client.get(f"/api/runs/{first['run_id']}").json() == first
        assert ask(client, "回顾", session_id=sid)["status"] == "completed"
        assert "sample-marker" in requests[-1]
        grants.revoked.add("A08")
        assert ask(client, "解释", session_id=sid)["status"] == "completed"
        assert "sample-marker" not in requests[-1]
    assert len(queries) == 1
    assert len(restored) == 2 and "sample-marker" in restored[0]
    for messages in requests[2:] + restored:
        for public in ("已交付答复[1]。", "历史", first["run_id"], "published-title", "doc-7", "part-3"):
            assert public in messages
        for private in ("out-of-scope", "session-private", "unused-title", "knowledge.test", "kb-1"):
            assert private not in messages


def test_compression_and_readback_keep_only_public_knowledge_and_regular_tools(deployment, weknora):
    from .test_context_readback import directory_entries, invoke, tool_result
    from .test_context_window import SMALL, is_summary, summary_response

    configure(deployment, mode="agentic")
    weknora(search_response(chunk(content="temporary-fragment", knowledge_title="public-title")))
    steps, summaries = [], []

    @find_first("read_marker", "search_knowledge")
    def model(request):
        body = json.loads(request.content)
        if is_summary(body):
            summaries.append(body)
            return summary_response()
        steps.append(body)
        if len(steps) == 1:
            return model_stream({"tool_calls": [
                dict(index=0, id="lookup", type="function",
                     function=dict(name="search_knowledge", arguments='{"query":"temporary-query"}')),
                dict(index=1, id="marker", type="function", function=dict(name="read_marker", arguments="{}")),
            ]}, "tool_calls")
        if len(steps) == 2:
            return model_stream({"content": "x" * 17800 + "公开结论[1]。"}, "stop")
        if len(steps) == 3:
            entry = next(e for e in directory_entries(body) if e["origin"] == ["message", "assistant"])
            return invoke("read_context", ref=entry["ref"], start=17800, count=500)
        return model_stream({"content": "解释。"}, "stop")

    app = replace(application, access=replace(Grants().policy, knowledge_scope=whole), local_tools=(read_marker,))
    with with_model(model, business=app, **SMALL) as client:
        first = ask(client)
        assert first["status"] == "completed" and first["citations"]
        assert "temporary-fragment" in str(steps[1])
        assert next(t for t in first["tools"] if t["name"] == "read_marker")["output"] == "sample-marker"
        second = ask(client, "解释", session_id=first["session_id"])
        assert second["status"] == "completed", second["error"]
    assert summaries and "sample-marker" in str(summaries)
    assert not any("search_knowledge" in entry["origin"] for entry in directory_entries(steps[2]))
    read = tool_result(steps[3])["data"]
    for public in ("公开结论[1]。", first["run_id"], "public-title"):
        assert public in read
    for private in ("temporary-fragment", "temporary-query"):
        assert private not in str((summaries, first, second, steps[2:]))


def test_regular_tool_arguments_cannot_carry_knowledge_into_later_turns(deployment, weknora, tmp_path):
    from .test_context_window import SMALL, is_summary, summary_response

    configure(deployment)
    queries = weknora(search_response(chunk(content="private-topic")))
    grants, topics, requests, summaries = Grants(), [], [], []
    allowed = {"doc-7"}

    async def scope(login, target):
        return Documents(frozenset(allowed))

    @tool_policy(ReadOnly())
    def lookup(topic: str) -> str:
        """Check the requested topic."""
        topics.append(topic)
        return "lookup-ok"

    @find_first("lookup")
    def model(request):
        body = json.loads(request.content)
        if is_summary(body):
            summaries.append(body)
            return summary_response()
        requests.append(body)
        if len(requests) == 1:
            return model_stream({"tool_calls": [
                dict(index=0, id="lookup", type="function",
                     function=dict(name="lookup", arguments='{"topic":"private-topic"}')),
            ]}, "tool_calls")
        if len(requests) == 2:
            return model_stream({"content": "x" * 17800 + "公开答复[1]。"}, "stop")
        return model_stream({"content": "解释。"}, "stop")

    def bind(run):
        return RunHooks() if run.context else RunHooks(knowledge=KnowledgePlan(mode="off"))

    app = replace(application, access=replace(grants.policy, knowledge_scope=scope), local_tools=(lookup,),
                  context=ContextPolicy(Device, authorize), bind=bind)
    options = dict(business=app, default_storage=True, AGENT_WORKSPACE_DIR=str(tmp_path))
    with with_model(model, **options) as client:
        first = ask(client, context=dict(name="A08"))
        sid = first["session_id"]
        assert first["status"] == "completed" and topics == ["private-topic"]
        assert "private-topic" in str(requests[0]) and "private-topic" not in str(first)
        assert next(t for t in first["tools"] if t["name"] == "lookup")["output"] == "lookup-ok"
        allowed.clear()
        assert ask(client, "回顾", session_id=sid)["status"] == "completed"
        assert "lookup-ok" in str(requests[-1]) and "公开答复[1]" in str(requests[-1])
    with with_model(model, **options, **SMALL) as client:
        assert ask(client, "压缩", session_id=sid)["status"] == "completed"
        assert summaries and "lookup-ok" in str(summaries)
        assert client.get(f"/api/runs/{first['run_id']}").json() == first
    grants.revoked.add("A08")
    with with_model(model, **options) as client:
        assert ask(client, "解释", session_id=sid)["status"] == "completed"
        assert "lookup-ok" not in str(requests[-1]) and "公开答复[1]" in str(requests[-1])
    assert len(queries) == 1
    assert "private-topic" not in str((summaries, requests[2:]))


def test_current_checks_and_retry_use_fresh_grants_evidence_and_numbering(deployment, weknora):
    configure(deployment)
    queries = weknora(
        search_response(chunk(id="unused"), chunk(content="old-private", knowledge_title="old-title")),
        search_response(chunk(knowledge_id="doc-8", content="current-private", knowledge_title="current-title")),
        search_response(chunk(knowledge_id="doc-9", content="retried-private", knowledge_title="retried-title")),
    )
    requests = []
    document = "doc-7"

    async def scope(login, target):
        return Documents(frozenset({document}))

    def model(request):
        answers = ["起点。", "上次条款[2]。", "现行条款[1][2]。", "重试条款[1]。"]
        requests.append(str(json.loads(request.content)["messages"]))
        return model_stream({"content": answers[len(requests) - 1]}, "stop")

    def bind(run):
        plan = KnowledgePlan(mode="off") if run.input == "开始" else KnowledgePlan(required=("safety",))
        return RunHooks(knowledge=plan)

    with with_model(model, business=assistant(scope, bind=bind)) as client:
        base = ask(client, "开始")
        sid = base["session_id"]
        old = ask(client, "适用条款", session_id=sid)
        document = "doc-8"
        current = ask(client, "核实现行条款", session_id=sid)
        document = "doc-9"
        result = client.post(f"/api/runs/{old['run_id']}/retry")
        result.raise_for_status()
        retry = wait_run(client, result.json()["run_id"])
    assert [(q["query"], q["knowledge_ids"]) for q in queries] == [
        ("适用条款", ["doc-7"]), ("核实现行条款", ["doc-8"]), ("适用条款", ["doc-9"]),
    ]
    assert [c["number"] for c in old["citations"]] == [2]
    assert "old-title" in requests[2] and "current-private" in requests[2] and "old-private" not in requests[2]
    assert "[2]" not in current["answer"]
    assert retry["base_run_id"] == base["run_id"]
    assert "起点。" in requests[3] and "retried-private" in requests[3]
    for absent in ("上次条款", "old-private", "old-title", "现行条款", "current-private", "current-title"):
        assert absent not in requests[3]
    for run, title in ((current, "current-title"), (retry, "retried-title")):
        assert run["status"] == "completed"
        assert [(c["number"], c["title"]) for c in run["citations"]] == [(1, title)]
