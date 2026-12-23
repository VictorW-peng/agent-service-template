"""Management trial searches through the real read and HTTP boundaries."""
import json
from dataclasses import replace

import httpx

from app.bootstrap import application
from app.extensions import Documents, WholeLibrary
from support.access import TestAccess
from support.knowledge import chunk, configuration, deployment, search_response, weknora
from support.runs import with_model

PATH = "/api/knowledge/test"


async def whole(login, target):
    return WholeLibrary()


def trial_client(scope=whole, auth=None, **options):
    policy = replace((auth or TestAccess()).policy, knowledge_scope=scope)
    return with_model(None, business=replace(application, access=policy), **options)


def test_trial_uses_only_the_callers_grant(deployment, weknora):
    auth = TestAccess()

    async def scope(login, target):
        assert target.context is None
        assert (target.name, target.library_id) == ("safety", "kb-1")
        return WholeLibrary() if login.principal.user_id == "alice" else Documents(frozenset({"doc-7"}))

    original = deployment.read_text("utf-8")
    requests = weknora(search_response(chunk()), search_response(chunk()))
    with trial_client(scope, auth, AGENT_AUTH_MODE="required") as client:
        for user in ("alice", "bob"):
            response = client.post(PATH, headers=auth.headers(user), json={"query": " A08 "})
            assert response.json() == {"outcomes": [
                {"library": "safety", "status": "hit", "truncated": False},
            ], "items": [{"text": "A08 停机", "source": {
                "library": "safety", "document_id": "doc-7", "chunk_id": "part-3", "title": "规程",
            }}]}
    assert requests == [
        {"query": "A08", "knowledge_base_ids": ["kb-1"], "match_count": 6, "vector_threshold": 0.2},
        {"query": "A08", "knowledge_ids": ["doc-7"], "match_count": 6, "vector_threshold": 0.2},
    ]
    assert deployment.read_text("utf-8") == original


def test_missing_or_unverifiable_grants_do_not_send_or_disclose_bindings(deployment, weknora):
    requests = weknora()
    with trial_client(None) as client:
        assert client.post(PATH, json={"query": "A08"}).json() == {
            "outcomes": [{"status": "denied", "truncated": False}], "items": [],
        }

    grants = iter([None, Documents(frozenset()), True, TimeoutError("private-marker")])

    async def scope(login, target):
        result = next(grants)
        if isinstance(result, Exception):
            raise result
        return result

    with trial_client(scope) as client:
        for status in ("denied", "denied", "access_unavailable", "access_unavailable"):
            assert client.post(PATH, json={"query": "A08"}).json() == {
                "outcomes": [{"status": status, "truncated": False}], "items": [],
            }
    assert not requests


def test_trial_rechecks_earlier_sources_after_the_last_search(deployment, weknora):
    deployment.write_text(json.dumps(configuration(libraries={
        "safety": {"id": "kb-1", "enabled": True},
        "manual": {"id": "kb-2", "enabled": True},
    })), "utf-8")
    requests = weknora(search_response(chunk(content="revoked-marker")), search_response())

    async def scope(login, target):
        if len(requests) == 2:
            if target.name == "safety":
                return Documents(frozenset({"other"}))
            raise TimeoutError
        return WholeLibrary()

    with trial_client(scope) as client:
        assert client.post(PATH, json={"query": "A08"}).json() == {"outcomes": [
            {"status": "denied", "truncated": False},
            {"status": "access_unavailable", "truncated": False},
        ], "items": []}
    assert [body["knowledge_base_ids"] for body in requests] == [["kb-1"], ["kb-2"]]


def test_trial_accepts_only_query_and_selected_logical_libraries(deployment, weknora):
    deployment.write_text(json.dumps(configuration(libraries={
        "safety": {"id": "kb-1", "enabled": True},
        "manual": {"id": "kb-2", "enabled": True},
        "old": {"id": "kb-3", "enabled": False},
    })), "utf-8")
    requests = weknora(search_response())
    with trial_client() as client:
        for invalid in ({"query": ""}, {"query": " "}, {"query": "a" * 16001}, {"query": 42},
                        {"libraries": None}, {"libraries": "safety"}, {"libraries": ["safety", "kb-2"]},
                        {"knowledge_ids": ["private-marker"]}, {"base_url": "private-marker"}):
            response = client.post(PATH, json={"query": "A08", **invalid})
            assert response.status_code == 422
            assert "private-marker" not in response.text
        assert client.post(PATH + "?id=kb-3", json={"query": "A08"}).status_code == 422
        assert client.post(PATH, json={"query": "A08", "libraries": []}).json() == {"outcomes": [], "items": []}
        result = client.post(PATH, json={"query": "A08", "libraries": ["old", "manual"]})
        assert result.json() == {"outcomes": [
            {"library": "manual", "status": "empty", "truncated": False},
            {"library": "old", "status": "disabled", "truncated": False},
        ], "items": []}
    assert [body["knowledge_base_ids"] for body in requests] == [["kb-2"]]


def test_search_errors_never_widen_scope_or_disable_a_binding(deployment, weknora):
    async def files(login, target):
        return Documents(frozenset({"doc-7"}))

    responses = [
        httpx.Response(401, text="private-marker"), httpx.Response(403, text="private-marker"),
        httpx.Response(404), httpx.Response(500), httpx.ConnectError("private-marker"),
        httpx.Response(200, text="invalid"), search_response(success=False), search_response(data={}),
        search_response(meta={"rerank": {"outcome": "model_error", "error": "private-marker"}}),
        search_response(meta={"rerank": {"outcome": "model_unavailable"}}),
    ]
    requests = weknora(*responses, httpx.ReadTimeout("private-marker"),
                       search_response(meta={"rerank": {"outcome": "no_candidates"}}))
    with trial_client(files) as client:
        for status in ["unavailable"] * len(responses) + ["timeout", "empty"]:
            assert client.post(PATH, json={"query": "A08"}).json() == {
                "outcomes": [{"library": "safety", "status": status, "truncated": False}], "items": [],
            }
    assert len(requests) == len(responses) + 2
    assert all(body.get("knowledge_ids") == ["doc-7"] and "knowledge_base_ids" not in body for body in requests)


def test_mixed_sources_keep_only_verified_chunks_and_report_protocol_failure(deployment, weknora):
    async def files(login, target):
        return Documents(frozenset({"doc-7"}))

    invalid = [
        chunk(knowledge_id="doc-private"), chunk(knowledge_base_id="kb-2"),
        chunk(knowledge_base_id=None), chunk(knowledge_id=[]), chunk(id=" "), chunk(content=123),
        chunk(knowledge_title=""), None,
    ]
    requests = weknora(*(search_response(chunk(content="safe"), row) for row in invalid),
                       search_response(chunk(knowledge_id="doc-private")))
    with trial_client(files) as client:
        for _ in invalid:
            result = client.post(PATH, json={"query": "A08"}).json()
            assert [item["text"] for item in result["items"]] == ["safe"]
            assert result["outcomes"] == [{"library": "safety", "status": "unavailable", "truncated": False}]
        assert client.post(PATH, json={"query": "A08"}).json() == {
            "outcomes": [{"library": "safety", "status": "unavailable", "truncated": False}], "items": [],
        }
    assert len(requests) == len(invalid) + 1


def test_locations_and_text_are_bounded_in_upstream_order(deployment, weknora):
    deployment.write_text(json.dumps(configuration(max_chunk_chars=4, max_total_chars=7, match_count=2)), "utf-8")
    weknora(search_response(
        chunk(content="first", score=0.1, knowledge_title="", knowledge_filename="规程.pdf",
              source_locators=[{"type": "pdf", "page": 8, "quote": "hidden", "source_hash": "hidden"}],
              metadata={"version": "hidden"}, knowledge_source="https://hidden"),
        chunk(content="second", id="p2", score=0.9, source_locators=[{"type": "section", "section": 2}]),
        chunk(content="third", id="p3"),
    ), search_response(chunk(content="a"), chunk(id="p2", content="b"), chunk(id="p3", content="c")))
    with trial_client() as client:
        assert client.post(PATH, json={"query": "A08"}).json() == {
            "outcomes": [{"library": "safety", "status": "hit", "truncated": True}],
            "items": [
                {"text": "firs", "source": {"library": "safety", "document_id": "doc-7", "chunk_id": "part-3",
                                            "title": "规程.pdf", "location": {"page": 8}}},
                {"text": "sec", "source": {"library": "safety", "document_id": "doc-7", "chunk_id": "p2",
                                           "title": "规程", "location": {"section": 2}}},
            ],
        }
        result = client.post(PATH, json={"query": "A08"}).json()
        assert [item["text"] for item in result["items"]] == ["a", "b"]
        assert result["outcomes"][0]["truncated"] is True


def test_trial_requires_a_document_name_without_a_link(deployment, weknora):
    url = "https://private.test/manual?source=test"
    weknora(search_response(
        chunk(knowledge_title=url, knowledge_filename="规程.pdf"),
        chunk(id="p2", knowledge_filename=url),
        chunk(id="p3", knowledge_title=f"[规程]({url})", content="no-name"),
        chunk(id="p4", knowledge_title="", knowledge_filename=url, content="no-name"),
        chunk(id="p5", knowledge_title="//private.test/manual", content="no-name"),
        chunk(id="p6", knowledge_title="A//B",
              source_locators=[dict(type="sheet", sheet=url, row_start=1, row_end=2)]),
        chunk(id=url),
        chunk(knowledge_id=url),
    ))
    with trial_client() as client:
        result = client.post(PATH, json={"query": "A08"}).json()
    assert [item["source"]["title"] for item in result["items"]] == ["规程.pdf", "规程", "A//B"]
    assert "location" not in result["items"][-1]["source"]
    assert result["outcomes"][0]["status"] == "unavailable"
    assert url not in str(result) and "no-name" not in str(result)


def test_trial_matches_rerank_count_before_local_deduplication(deployment, weknora):
    weknora(search_response(meta={"rerank": {"outcome": "ok", "result_count": 1}}),
            search_response(chunk(), meta={"rerank": {"result_count": True}}),
            search_response(meta={"rerank": {"outcome": []}}),
            search_response(meta={"rerank": {"candidate_count": -1}}),
            search_response(meta={"rerank": {"candidate_count": False}}),
            search_response(chunk(), chunk(), meta={"rerank": {"outcome": "ok", "result_count": 2}}),
            search_response(meta={"rerank": {"outcome": "no_candidates", "result_count": 0}}),
            search_response())
    with trial_client() as client:
        for status in ("unavailable",) * 5 + ("hit", "empty", "empty"):
            result = client.post(PATH, json={"query": "A08"}).json()
            assert result["outcomes"][0]["status"] == status
            assert len(result["items"]) == int(status == "hit")


def test_trial_checks_rerank_outcome_even_without_result_count(deployment, weknora):
    cases = [
        ("no_candidates", 1, "unavailable"), ("all_below_threshold", 1, "unavailable"),
        ("ok", 0, "unavailable"), ("threshold_degraded", 0, "unavailable"),
        ("fallback_top1", 0, "unavailable"), ("fallback_top1", 2, "unavailable"),
        ("all_below_threshold", 0, "empty"), ("threshold_degraded", 1, "hit"),
        ("fallback_top1", 1, "hit"), ("disabled", 0, "empty"), ("disabled", 1, "hit"),
        ("no_model", 0, "empty"), ("no_model", 1, "hit"),
    ]
    weknora(*(search_response(*([chunk()] * size), meta={"rerank": {"outcome": outcome}})
              for outcome, size, _ in cases))
    with trial_client() as client:
        for outcome, size, status in cases:
            result = client.post(PATH, json={"query": "A08"}).json()
            assert result["outcomes"][0]["status"] == status, (outcome, size)
            assert len(result["items"]) == int(status == "hit"), (outcome, size)


def test_trial_distinguishes_kept_images_from_reranked_rows(deployment, weknora):
    text = chunk()
    caption = chunk(id="fig", knowledge_id="doc-8", content="图注说明", chunk_type="image_vector",
                    metadata={"kept_by": "image_vector"})
    fallback = dict(outcome="fallback_top1", candidate_count=2, result_count=2, images_kept=1)
    below = dict(outcome="all_below_threshold", candidate_count=2, result_count=1, images_kept=1)
    cases = [
        (fallback, [text, caption], "hit"),
        (below, [caption], "hit"),
        (fallback, [text, chunk(id="other")], "unavailable"),
        (below, [dict(caption, metadata={})], "unavailable"),
        (below, [dict(caption, chunk_type="text")], "unavailable"),
        (dict(fallback, result_count=1), [text, caption], "unavailable"),
        (dict(below, candidate_count=0, result_count=0, images_kept=0), [], "unavailable"),
    ]
    weknora(*(search_response(*rows, meta={"rerank": rerank}) for rerank, rows, _ in cases))
    with trial_client() as client:
        for rerank, rows, status in cases:
            result = client.post(PATH, json={"query": "A08"}).json()
            assert result["outcomes"][0]["status"] == status, (rerank, rows)
            expected = [row["content"] for row in rows] if status == "hit" else []
            assert [item["text"] for item in result["items"]] == expected


def test_trial_limits_unique_chunks_and_checks_conflicts_after_the_limit(deployment, weknora):
    deployment.write_text(json.dumps(configuration(match_count=2)), "utf-8")
    first, second = chunk(content="a"), chunk(id="p2", content="b")
    weknora(search_response(first, first, second), search_response(first, second, chunk(content="conflict")))
    with trial_client() as client:
        for status in ("hit", "unavailable"):
            result = client.post(PATH, json={"query": "A08"}).json()
            assert [item["text"] for item in result["items"]] == ["a", "b"]
            assert result["outcomes"] == [{"library": "safety", "status": status, "truncated": False}]


def test_only_explicit_deletion_of_the_bound_id_stops_future_searches(deployment, monkeypatch):
    original = json.dumps(configuration(libraries={
        "safety": {"id": "kb-1", "enabled": True},
        "manual": {"id": "kb-2", "enabled": True},
    }))
    deployment.write_text(original, "utf-8")
    searches = []
    deleted = iter(["kb-other", "kb-1"])

    async def receive(transport, request):
        if request.method == "GET":
            return httpx.Response(200, json={"success": True, "data": []})
        library, = json.loads(request.content)["knowledge_base_ids"]
        searches.append(library)
        if library == "kb-1":
            # Simulated deployment extension, not a stock v0.9.1 error.
            return httpx.Response(410, json={"success": False, "error": {
                "code": "KNOWLEDGE_BASE_DELETED", "knowledge_base_id": next(deleted),
            }})
        return search_response(chunk(knowledge_base_id="kb-2", content="manual-hit"))

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", receive)
    with trial_client() as client:
        assert client.get("/api/knowledge/libraries").json()["libraries"] == []
        for status in ("unavailable", "invalid_binding", "invalid_binding"):
            result = client.post(PATH, json={"query": "A08"}).json()
            assert [item["status"] for item in result["outcomes"]] == [status, "hit"]
            assert [item["text"] for item in result["items"]] == ["manual-hit"]
        assert client.post("/api/knowledge/check").json()["bindings"] == [
            {"library": "safety", "status": "invalid_binding"},
        ]
    assert searches == ["kb-1", "kb-2", "kb-1", "kb-2", "kb-2"]
    assert deployment.read_text("utf-8") == original


def test_original_positions_are_typed_and_never_expose_locator_text(deployment, weknora):
    positions = [
        {"type": "sheet", "sheet": "A", "row_start": 7, "row_end": 8},
        {"type": "text", "start": 4, "end": 10},
        {"type": "time", "start_ms": 25, "end_ms": 150},
        {"type": "slide", "slide": 3}, {"type": "docx", "block": 2}, {"type": "pdf", "page": True},
    ]
    weknora(search_response(*(chunk(id=str(i), source_locators=[dict(locator, quote="hidden")])
                              for i, locator in enumerate(positions))))
    with trial_client() as client:
        items = client.post(PATH, json={"query": "A08"}).json()["items"]
        assert [item["source"].get("location") for item in items] == [
            {"sheet": "A", "row_start": 7, "row_end": 8}, {"start": 4, "end": 10},
            {"start_ms": 25, "end_ms": 150}, {"slide": 3}, {"block": 2}, None,
        ]
