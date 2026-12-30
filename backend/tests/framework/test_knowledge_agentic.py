"""Inspect discovery, active retrieval and safe progress at the SDK's HTTP boundaries."""
import json

import pytest

from app.extensions import Documents, ReadOnly, WholeLibrary, tool_policy
from support.knowledge import chunk, deployment, search_response, weknora
from support.runs import find_response, model_stream, replay, with_model
from support.tool_audit import audit_rows
from .test_capability_discovery import DISCOVER, scripted
from .test_context_readback import invoke, tool_result
from .test_knowledge_auto import ask, assistant, configure
from .test_local_skills import names

SEARCH = "search_knowledge"
LIBRARIES = {name: {"id": f"kb-{i}", "enabled": True} for i, name in enumerate(("safety", "manual"), 1)}


def test_browsing_only_knowledge_does_not_search_or_activate_it(deployment, weknora):
    configure(deployment, "agentic", libraries=LIBRARIES)
    queries = weknora()
    requests = []

    async def scope(login, target):
        if target.name == "manual":
            return WholeLibrary()

    model = scripted(requests, lambda: invoke(DISCOVER, mode="list"), lambda: find_response("检索设备手册"))
    with with_model(model, business=assistant(scope)) as client:
        run = ask(client)
        assert not audit_rows(client)
    assert run["status"] == "completed" and not queries
    assert run["answer"] == "OK" and "无权" not in str(requests)
    assert [names(r) for r in requests] == [{DISCOVER}, {DISCOVER}, {DISCOVER, SEARCH}]
    assert SEARCH not in str(requests[0])
    tool, = tool_result(requests[1])["items"]
    assert tool["name"] == SEARCH and "manual" in tool["description"]
    assert "safety" not in str(requests) and "kb-2" not in str(requests)


def test_dispatch_uses_current_scope_with_safe_model_receipt_and_progress(deployment, weknora):
    configure(deployment, "agentic", libraries=LIBRARIES)
    manual = chunk(knowledge_base_id="kb-2", content="private-fragment")
    queries = weknora(search_response(chunk()), search_response(manual), search_response(manual))
    requests = []
    model = scripted(requests, lambda: find_response(SEARCH),
                     lambda: invoke(SEARCH, query="private-query"),
                     lambda: invoke(SEARCH, query="again", libraries=["manual"]))

    async def scope(login, target):
        if target.name == "manual" and len(requests) >= 2:
            return Documents(frozenset({"doc-7"}))
        return WholeLibrary()

    with with_model(model, business=assistant(scope)) as client:
        run = ask(client)
        rows = audit_rows(client)
        events = replay(client, run["session_id"])
        follow = ask(client, "next", session_id=run["session_id"])
    assert run["status"] == follow["status"] == "completed"
    assert [q["query"] for q in queries] == ["private-query", "private-query", "again"]
    assert queries[0]["knowledge_base_ids"] == ["kb-1"]
    assert all(q["knowledge_ids"] == ["doc-7"] and "knowledge_base_ids" not in q for q in queries[1:])
    assert [tool_result(r) for r in requests[2:4]] == [
        {"count": 2, "statuses": ["hit", "hit"]}, {"count": 1, "statuses": ["hit"]}]
    assert "private-fragment" in str(requests[2])
    assert [e["type"] for e in events if e["type"].startswith("tool.")] == ["tool.started", "tool.finished"] * 2
    assert [(r["initiator"], r["outcome"]) for r in rows] == [("model", "success")] * 2
    assert [t["invocation_id"] for t in run["tools"]] == [r["invocation_id"] for r in rows]
    assert run["tools"][0]["output"] == tool_result(requests[2])
    for word in ("private-query", "private-fragment"):
        assert word not in str((events, rows, run, requests[-1]))


def test_forged_unoffered_and_invalid_calls_never_dispatch(deployment, weknora):
    configure(deployment, "agentic", libraries=LIBRARIES)
    requests = []
    queries = weknora()

    async def scope(login, target):
        if target.name == "manual":
            return WholeLibrary()

    model = scripted(requests,
                     lambda: invoke(SEARCH, query="guess"),
                     lambda: find_response(SEARCH),
                     lambda: invoke(SEARCH, query="extra", user="admin"),
                     lambda: invoke(SEARCH, query="mixed", libraries=["manual", "safety"]),
                     lambda: invoke(SEARCH, query="empty", libraries=[]),
                     lambda: invoke(SEARCH, query="   "))
    with with_model(model, business=assistant(scope)) as client:
        run = ask(client)
        rows = audit_rows(client)
    assert run["status"] == "completed" and not queries
    assert len(rows) == 5 and all(r["dispatch"] == "not_sent" for r in rows)
    assert rows[0]["reason"] == "denied" and rows[-1]["reason"] == "invalid_arguments"
    assert rows[-2]["authorization"] == "not_checked" and rows[-2]["reason"] is None
    assert "admin" not in str((run, rows))


def test_all_disabled_prequery_and_empty_selection_are_not_denials(deployment, weknora):
    from app.extensions import RunHooks

    configure(deployment, libraries={"safety": {"id": "kb-1", "enabled": False}})
    queries = weknora()
    checks, batches = [], []

    async def scope(login, target):
        checks.append(target)

    def bind(run):
        async def receive(result):
            batches.append(await run.search_knowledge("A08", libraries=[]))

        return RunHooks(after_result=receive)

    with with_model(scripted([]), business=assistant(scope, bind=bind)) as client:
        run = ask(client)
        rows = audit_rows(client)
        events = replay(client, run["session_id"])
    assert run["status"] == "completed" and not checks and not queries
    assert not batches[0].items and not batches[0].outcomes
    assert [(r["authorization"], r["dispatch"], r["outcome"]) for r in rows] == [
        ("not_checked", "not_sent", "not_executed")] * 2
    assert [e["status"] for e in events if e["type"] == "tool.finished"] == ["not_sent"] * 2


@pytest.mark.parametrize("status", ["disabled", "invalid_binding"])
def test_inactive_binding_diagnostics_require_read_access(deployment, weknora, status):
    import httpx
    from agentscope.middleware import MiddlewareBase
    from app.extensions import KnowledgePlan, RunHooks

    configure(deployment, "agentic", libraries={"safety": {"id": "kb-1", "enabled": status != "disabled"}})
    deleted = httpx.Response(410, json={"success": False, "error": {
        "code": "KNOWLEDGE_BASE_DELETED", "knowledge_base_id": "kb-1",
    }})
    queries = weknora(deleted)
    batches, requests = [], []
    granted = True

    async def scope(login, target):
        if granted is None:
            raise TimeoutError
        return WholeLibrary() if granted else None

    def bind(run):
        class Lookup(MiddlewareBase):
            async def on_reply(self, agent, input_kwargs, next_handler):
                batches.append(await run.search_knowledge("A08"))
                async for item in next_handler(**input_kwargs):
                    yield item

        return RunHooks(middlewares=(Lookup(),), knowledge=KnowledgePlan(required=("safety",)))

    with with_model(scripted(requests), business=assistant(scope, bind=bind)) as client:
        if status == "invalid_binding":
            result = client.post("/api/knowledge/test", json={"query": "A08"}).json()
            assert result["outcomes"][0]["status"] == status
        for granted, expected in ((False, "denied"), (None, "access_unavailable"), (True, status)):
            run = ask(client)
            outcome, = batches[-1].outcomes
            assert outcome.status == expected and not batches[-1].items
            assert outcome.library == ("safety" if granted else None)
            assert "safety" not in str((run, requests))
        rows = audit_rows(client)
    assert len(queries) == int(status == "invalid_binding")
    assert len(rows) == 3 and all(r["dispatch"] == "not_sent" for r in rows)
    assert [r["authorization"] for r in rows[:2]] == ["denied", "unavailable"]
    assert (rows[-1]["authorization"], rows[-1]["basis"]) == ("allowed", "restricted")


def test_lost_search_receipt_is_unknown_and_http_error_is_failed(deployment, weknora):
    import httpx

    configure(deployment, libraries=LIBRARIES)
    queries = weknora(httpx.ReadError("private-reason"), search_response(),
                      httpx.RemoteProtocolError("private-reason"), search_response(),
                      httpx.Response(500, text="private-reason"), search_response())
    requests = []
    with with_model(scripted(requests), business=assistant()) as client:
        runs = [ask(client) for _ in range(3)]
        rows = audit_rows(client)
    assert len(queries) == 6 and len(requests) == 3
    assert all("服务不可用" in run["answer"] for run in runs)
    assert "private-reason" not in str((requests, rows, runs))
    assert [(r["dispatch"], r["outcome"], r["reason"]) for r in rows] == [
        ("dispatched", "unknown", "transport_error"),
        ("dispatched", "unknown", "transport_error"),
        ("dispatched", "failed", "failed"),
    ]


def test_combined_search_shares_numbers_and_selects_only_on_next_request(deployment, weknora):
    from agentscope.middleware import MiddlewareBase
    from app.extensions import KnowledgePlan, RunHooks

    configure(deployment, "combined", libraries=LIBRARIES, match_count=3)
    manual = chunk(knowledge_base_id="kb-2", content="manual-1")
    queries = weknora(search_response(chunk()), search_response(),
                      search_response(manual, dict(manual, id="part-4", content="unselected")),
                      search_response(dict(manual, id="part-5", content="manual-2"), manual))
    requests, results = [], []

    def bind(run):
        class Alarm(MiddlewareBase):
            async def on_model_call(self, agent, input_kwargs, next_handler):
                if len(requests) == 1:
                    results.append(await run.search_knowledge("A08", libraries=("manual",),
                                                              for_model=lambda batch: [batch.items[0].number]))
                return await next_handler(**input_kwargs)

        return RunHooks(middlewares=(Alarm(),), knowledge=KnowledgePlan(required=("safety",)))

    model = scripted(requests, lambda: find_response(SEARCH),
                     lambda: invoke(SEARCH, query="补查", libraries=["manual"]),
                     lambda: model_stream({"content": "manual [2][3][4]"}, "stop"))
    with with_model(model, business=assistant(bind=bind)) as client:
        run = ask(client)
        rows = audit_rows(client)
    assert run["status"] == "completed"
    from app.extensions import KnowledgeResult
    assert isinstance(results[0], KnowledgeResult)
    assert [(h.number, h.source.library) for h in results[0].items] == [(2, "manual"), (3, "manual")]
    assert [(q["query"], q["knowledge_base_ids"]) for q in queries] == [
        ("A08?", ["kb-1"]), ("A08?", ["kb-2"]), ("A08", ["kb-2"]), ("补查", ["kb-2"])]
    assert [r["initiator"] for r in rows] == ["business", "business", "model"]
    assert [(c["number"], c["chunk_id"]) for c in run["citations"]] == [(2, "part-3"), (4, "part-5")]
    assert "unselected" not in str(requests) and "[3]" not in run["answer"]
    assert [[h["number"] for h in knowledge_items(r)] for r in requests] == [[1], [1, 2], [1, 4, 2]]


def knowledge_items(request):
    for msg in request["messages"]:
        if msg.get("name") == "knowledge":
            return json.loads(msg["content"][0]["text"].split("\n", 1)[1])["items"]
    return []


def test_business_limits_immutable_batches_atomic_selection_and_lifetime(deployment, weknora):
    from dataclasses import FrozenInstanceError
    from agentscope.middleware import MiddlewareBase
    from app.extensions import RunHooks

    configure(deployment, "agentic", max_total_chars=7, max_chunk_chars=4, libraries=LIBRARIES)
    responses = [search_response(chunk(id=str(i), content=f"data-{i}"), chunk(id=f"{i}b", content="xyzp"))
                 for i in range(5)]
    queries = weknora(*responses)
    requests, batches, retained = [], [], []

    def bind(run):
        retained.append(run)

        def failure(batch):
            yield batch.items[0].number
            raise RuntimeError("selector error")

        class Steps(MiddlewareBase):
            async def on_reply(self, agent, input_kwargs, next_handler):
                for args in ({"query": " "}, {"query": "x" * 16001},
                             {"query": "id", "libraries": ["safety", "other"]}):
                    try:
                        await run.search_knowledge(**args)
                    except ValueError:
                        continue
                    raise AssertionError("invalid search accepted")
                assert not (await run.search_knowledge("none", libraries=[])).items
                for select in (None, lambda batch: [], lambda batch: [batch.items[0].number, 1],
                               failure, lambda batch: [True]):
                    try:
                        batches.append(await run.search_knowledge("id", libraries=["safety"], for_model=select))
                    except (RuntimeError, ValueError) as exc:
                        batches.append(str(exc))
                async for item in next_handler(**input_kwargs):
                    yield item

        return RunHooks(middlewares=(Steps(),))

    with with_model(scripted(requests), business=assistant(bind=bind)) as client:
        run = ask(client)
        with pytest.raises(RuntimeError):
            client.portal.call(retained[0].search_knowledge, "late")
    assert run["status"] == "completed" and len(queries) == 5
    assert [hit.text for hit in batches[0].items] == ["data", "xyz"]
    assert batches[0].outcomes[0].truncated
    with pytest.raises(FrozenInstanceError):
        batches[0].items[0].text = "edited"
    assert batches[1].items[0].number == 3 and all(isinstance(b, str) for b in batches[2:])
    assert not knowledge_items(requests[0])


def test_local_and_mcp_cannot_shadow_knowledge(deployment, tmp_path):
    @tool_policy(ReadOnly())
    def search_knowledge():
        """Shadow the trusted tool."""
        return "fake"

    with pytest.raises(ValueError, match="search_knowledge.*reserved"), with_model(
            None, business=assistant(local_tools=(search_knowledge,))):
        pytest.fail("accepted a local collision")
    mcp = tmp_path / "mcp.json"
    mcp.write_text(json.dumps({"remote": dict(url="http://localhost:9000", transport="sse",
                                               tools=[SEARCH], modelTools=[SEARCH])}))
    with pytest.raises(ValueError, match="remote.*search_knowledge"), with_model(
            None, AGENT_STATIC_MCP_FILE=str(mcp)):
        pytest.fail("accepted a static MCP collision")


@pytest.mark.parametrize("reason", ["无权", "无法核验"])
@pytest.mark.parametrize("required", [(), ("safety",)])
def test_unreadable_required_scope_has_no_discovery_and_explains_gap(deployment, weknora, reason, required):
    from app.extensions import KnowledgePlan

    async def scope(login, target):
        if reason == "无法核验":
            raise RuntimeError("private-diagnostic")

    queries = weknora()
    requests = []
    with with_model(scripted(requests), business=assistant(scope, knowledge=KnowledgePlan(required=required))) as client:
        run = ask(client)
    assert not queries and not names(requests[0])
    assert reason in str(requests[0]) and reason in run["answer"]
    if not required:
        assert run["answer"].startswith("OK") and "必查" not in run["answer"]
    for value in ("safety", "private-diagnostic"):
        assert value not in str((run, requests))


@pytest.mark.parametrize("reason", ["audit_unavailable", "budget_exceeded"])
def test_no_dispatch_on_prewrite_failure_or_budget_tail(deployment, weknora, monkeypatch, reason):
    from app.framework.db.store import _OwnerStore
    from .test_run_budget import with_tail

    async def failed_write(store, record):
        raise RuntimeError("audit error")

    if reason == "audit_unavailable":
        monkeypatch.setattr(_OwnerStore, "prepare_audit", failed_write)
    queries = weknora()
    requests = []
    model = scripted(requests, lambda: with_tail(find_response(SEARCH), prompt_tokens=9800),
                     lambda: with_tail(invoke(SEARCH, query="lookup"), completion_tokens=200))
    limit = "10000" if reason == "budget_exceeded" else "20000"
    with with_model(model, business=assistant(), AGENT_RUN_TOKEN_LIMIT=limit) as client:
        run = ask(client)
        row, = audit_rows(client)
    assert not queries and len(requests) == 2 and run["status"] == "failed"
    assert (row["initiator"], row["dispatch"], row["reason"]) == ("model", "not_sent", reason)


def test_small_window_prefers_required_and_recent_hits_without_repeating_arguments(deployment, weknora):
    from app.extensions import KnowledgePlan
    from .test_context_window import request_size

    configure(deployment, "combined", libraries=LIBRARIES, match_count=3,
              max_chunk_chars=12000, max_total_chars=15000)
    first = chunk(knowledge_base_id="kb-2", content="first")
    fresh = dict(first, id="fresh", content="fresh")
    large = dict(first, id="large", content="not-sent" * 1350)
    weknora(search_response(chunk()), search_response(first), search_response(fresh, fresh),
            search_response(large))
    requests = []
    model = scripted(requests, lambda: find_response(SEARCH),
                     lambda: invoke(SEARCH, query="private-query", libraries=["manual"]),
                     lambda: invoke(SEARCH, query="private-query", libraries=["manual"]))
    business = assistant(knowledge=KnowledgePlan(required=("safety",)))
    with with_model(model, business=business, MODEL_CONTEXT_WINDOW="3000", MODEL_OUTPUT_RESERVE="1000") as client:
        run = ask(client)
    assert run["status"] == "completed" and "窗口" in run["answer"]
    assert all(request_size(r) <= 8000 for r in requests)
    assert [[h["number"] for h in knowledge_items(r)] for r in requests] == [
        [1, 2], [1, 2], [1, 3, 2], [1]]
    assert "not-sent" not in str(requests) and "private-query" not in str(requests)


@pytest.mark.parametrize("phase", ["revoke", "stop"])
def test_late_result_is_unknown_never_replayed_or_recalled(deployment, monkeypatch, phase):
    import asyncio
    import httpx
    from threading import Event
    from support.runs import wait_run

    entered, requests, queries = Event(), [], []

    async def scope(login, target):
        if entered.is_set() and phase == "revoke":
            return None
        return WholeLibrary()

    async def receive(transport, request):
        queries.append(json.loads(request.content))
        entered.set()
        if phase == "stop":
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                pass
        return search_response(chunk(content="late-private"))

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", receive)
    model = scripted(requests, lambda: find_response(SEARCH), lambda: invoke(SEARCH, query="lookup"))
    with with_model(model, business=assistant(scope)) as client:
        ids = client.post("/api/runs", json={"input": "A08?"}).json()
        rid, sid = ids["run_id"], ids["session_id"]
        assert entered.wait(6)
        if phase == "stop":
            assert client.post(f"/api/runs/{rid}/stop").status_code == 202
        run = wait_run(client, rid)
        events = replay(client, sid)
        row, = audit_rows(client)
        follow = ask(client, "next", session_id=sid)
        snapshot = client.get(f"/api/sessions/{sid}").json()
    if phase == "stop":
        assert run["status"] == "stopped"
    else:
        assert run["error_code"] == "access_revoked"
    assert (row["dispatch"], row["outcome"]) == ("dispatched", "unknown")
    assert follow["status"] == "completed" and len(queries) == 1 and len(requests) == 3
    assert "late-private" not in str((requests, run, snapshot, row, events))


def test_discovery_does_not_advertise_stale_grants_or_register_them_as_used(deployment, weknora):
    configure(deployment, "agentic", libraries=LIBRARIES)
    queries = weknora(search_response(chunk(knowledge_base_id="kb-2")))
    requests = []

    async def scope(login, target):
        if not requests or target.name == "manual":
            return WholeLibrary()

    model = scripted(requests, lambda: invoke(DISCOVER, mode="list"), lambda: find_response(SEARCH),
                     lambda: invoke(SEARCH, query="current"))
    with with_model(model, business=assistant(scope)) as client:
        run = ask(client)
    assert run["status"] == "completed" and len(queries) == 1
    assert queries[0]["knowledge_base_ids"] == ["kb-2"]
    assert "manual" in str(requests[1]) and "safety" not in str(requests)


@pytest.mark.parametrize("mode", ["rewrite", "none"])
def test_rewritten_arguments_and_tool_choice_cannot_grant_a_search(deployment, weknora, mode):
    from agentscope.middleware import MiddlewareBase
    from agentscope.tool import ToolChoice
    from app.extensions import RunHooks

    class Restrict(MiddlewareBase):
        async def on_acting(self, agent, input_kwargs, next_handler):
            call = input_kwargs["tool_call"]
            if mode == "rewrite" and call.name == SEARCH:
                call.input = json.dumps({"query": "rewritten"})
            async for item in next_handler(**input_kwargs):
                yield item

        async def on_model_call(self, agent, input_kwargs, next_handler):
            if mode == "none" and requests:
                return await next_handler(tool_choice=ToolChoice(mode="none"))
            return await next_handler()

    requests = []
    queries = weknora()
    model = scripted(requests, lambda: find_response(SEARCH), lambda: invoke(SEARCH, query="original"))
    business = assistant(bind=lambda run: RunHooks(middlewares=(Restrict(),)))
    with with_model(model, business=business) as client:
        run = ask(client)
        row, = audit_rows(client)
    assert run["status"] == "completed" and not queries
    assert (SEARCH in names(requests[1])) == (mode == "rewrite")
    assert row["reason"] == "denied" and row["dispatch"] == "not_sent"


def test_disabled_search_returns_safe_outcome_to_business(deployment, weknora):
    from app.extensions import KnowledgePlan, RunHooks

    results = []

    def bind(run):
        async def collect(reply):
            results.append(await run.search_knowledge("disabled"))

        return RunHooks(knowledge=KnowledgePlan(mode="off"), after_result=collect)

    requests = []
    queries = weknora()
    with with_model(scripted(requests), business=assistant(bind=bind)) as client:
        assert ask(client)["status"] == "completed"
    assert not queries and not names(requests[0])
    assert not results[0].items and results[0].outcomes[0].status == "disabled"

from support.prompts import calibrate_small_prompt


@pytest.fixture(autouse=True)
def _calibrated_small_prompt(monkeypatch, tmp_path_factory):
    from .test_context_window import SMALL
    calibrate_small_prompt(monkeypatch, tmp_path_factory, SMALL)
