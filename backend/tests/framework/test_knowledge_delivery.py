"""Compare verified citations at the streaming, business and persisted boundaries."""
import pytest

from app.extensions import ReadOnly, RunHooks, tool_policy
from support.knowledge import chunk, deployment, search_response, weknora
from support.runs import model_stream, replay, wait_run, with_model
from .test_knowledge_auto import ask, assistant, configure


def test_only_used_sources_reach_callbacks_run_and_session(deployment, weknora):
    configure(deployment)
    used = chunk(content="private-passage", source_locators=[dict(type="pdf", page=8)],
                 url="https://private.test", metadata={"api_key": "private-marker"})
    weknora(search_response(chunk(id="unused"), used, used, chunk(id="extra")))
    results = []

    async def receive(value):
        results.append(value)

    def model(request):
        return model_stream({"content": "检查[3][2]。复核[2]。"}, "stop")

    with with_model(model, business=assistant(bind=lambda run: RunHooks(after_result=receive))) as client:
        run = ask(client)
        snapshot = client.get(f"/api/sessions/{run['session_id']}").json()
        events = replay(client, run["session_id"])
    assert run["status"] == "completed"
    assert run == snapshot["runs"][0]
    assert run["answer"] == results[0].answer == "检查[3][2]。复核[2]。"
    assert run["citations"] == [
        dict(number=2, library="safety", document_id="doc-7", chunk_id="part-3", title="规程",
             location={"page": 8}, paths=[]),
        dict(number=3, library="safety", document_id="doc-7", chunk_id="extra", title="规程", paths=[]),
    ]
    assert tuple(c.public() for c in results[0].citations) == tuple(run["citations"])
    assert "private" not in str((run, events, results))


def test_citations_keep_document_links_behind_the_original_endpoint(deployment, weknora):
    import json
    from app.extensions import WholeLibrary

    configure(deployment)
    url = "https://documents.test/reader/doc-7"
    queries = weknora(search_response(
        chunk(knowledge_title=url, knowledge_filename="A08.pdf"),
        chunk(id="p2", knowledge_title="", knowledge_filename=url, content="no-name"),
    ))
    requests, results = [], []
    allowed = True

    async def scope(login, target):
        return WholeLibrary() if allowed else None

    async def original(login, source):
        assert source.title == "A08.pdf"
        return url

    async def receive(value):
        results.append(value)

    def model(request):
        requests.append(json.loads(request.content))
        return model_stream({"content": "检查[1]。" if len(requests) == 1 else "OK"}, "stop")

    app = assistant(scope, bind=lambda run: RunHooks(after_result=receive), open_original=original)
    with with_model(model, business=app) as client:
        first = ask(client)
        path = f"/api/runs/{first['run_id']}/citations/1/original"
        assert client.get(path).json() == {"url": url}
        allowed = False
        assert client.get(path).status_code == 403
        follow = ask(client, "解释上次回答", session_id=first["session_id"])
        snapshot = client.get(f"/api/sessions/{first['session_id']}").json()
    assert first["status"] == follow["status"] == "completed"
    assert len(queries) == 1
    assert first["citations"][0]["title"] == results[0].citations[0].title == "A08.pdf"
    assert len(requests) == 2 and all("A08.pdf" in str(request) for request in requests)
    for private in (url, "no-name"):
        assert private not in str((requests, results, first, follow, snapshot))


@pytest.mark.parametrize("rerank,has_row,expected", [
    (dict(outcome="ok", result_count=1), False, "unavailable"),
    (dict(outcome="ok", result_count=0), False, "unavailable"),
    (dict(outcome="no_candidates", result_count=1), True, "unavailable"),
    (dict(outcome="all_below_threshold", result_count=1), True, "unavailable"),
    pytest.param(dict(outcome="all_below_threshold", candidate_count=0, result_count=0), False,
                 "unavailable", id="zero-candidates-below-threshold"),
    (dict(outcome="all_below_threshold", candidate_count=2, result_count=0), False, "empty"),
    pytest.param(dict(outcome="all_below_threshold", candidate_count=2, result_count=1, images_kept=1),
                 False, "hit", id="below-threshold-with-kept-image-only"),
    (dict(outcome="no_candidates", candidate_count=1, result_count=0), False, "unavailable"),
    (dict(outcome="ok", candidate_count=0, result_count=1), True, "unavailable"),
    (dict(outcome="no_candidates", candidate_count=0, result_count=0), False, "empty"),
    (dict(outcome="ok", candidate_count=3, result_count=1), True, "hit"),
    pytest.param(dict(outcome="fallback_top1", candidate_count=2, result_count=2, images_kept=1),
                 True, "hit", id="top-one-with-kept-image"),
    (None, False, "empty"),
    (None, True, "hit"),
])
def test_required_library_checks_rerank_diagnostics(deployment, weknora, rerank, has_row, expected):
    import json
    from app.extensions import KnowledgePlan

    configure(deployment, libraries={"cases": {"id": "kb-2", "enabled": True},
                                     "safety": {"id": "kb-1", "enabled": True}})
    cases = chunk(knowledge_base_id="kb-2", content="维修案例")
    rows = [chunk(content="安全条款")] if has_row else []
    if rerank and rerank.get("images_kept"):
        rows.append(chunk(id="fig", knowledge_id="doc-8", chunk_type="image_vector",
                          metadata={"kept_by": "image_vector"}, content="图注说明"))
    fields = {"meta": {"rerank": rerank}} if rerank is not None else {}
    queries = weknora(search_response(cases), search_response(*rows, **fields))
    requests = []

    def model(request):
        requests.append(json.loads(request.content))
        return model_stream({"content": "需要停机[1]。"}, "stop")

    with with_model(model, business=assistant(knowledge=KnowledgePlan(required=("safety",)))) as client:
        run = ask(client)
        events = replay(client, run["session_id"])
        assert client.get(f"/api/sessions/{run['session_id']}").json()["runs"] == [run]
    assert run["status"] == "completed"
    assert len(queries) == 2 and len(requests) == 1
    assert "维修案例" in str(requests[0])
    for row in rows:
        assert (row["content"] in str(requests[0])) == (expected == "hit")
    if expected == "unavailable":
        assert "返回异常" in run["answer"]
        assert "需要停机" not in str((run, events)) and not run["citations"]
    else:
        assert "需要停机[1]" in run["answer"]
        assert ("未找到匹配" in run["answer"]) == (expected == "empty")
        assert [item["library"] for item in run["citations"]] == ["cases"]


def test_partial_markers_hold_only_the_number_and_reject_unsent_sources(deployment, weknora):
    import asyncio
    import time
    from threading import Event

    import httpx2

    configure(deployment, match_count=1)
    weknora(search_response(chunk(), chunk(id="unseen")))
    waiting, resume = Event(), Event()

    class Frames(httpx2.AsyncByteStream):
        async def __aiter__(self):
            yield model_stream({"content": "检查[1"}, None).content
            waiting.set()
            assert await asyncio.to_thread(resume.wait, 8)
            yield model_stream({"content": "]继续[2][9"}, None).content
            yield model_stream({"content": "9][0][-1][01]。"}, "stop").content

    def model(request):
        return httpx2.Response(200, headers={"content-type": "text/event-stream"}, stream=Frames())

    with with_model(model, business=assistant()) as client:
        rid = client.post("/api/runs", json=dict(input="A08")).json()["run_id"]
        try:
            assert waiting.wait(5)
            deadline = time.monotonic() + 4
            while time.monotonic() < deadline:
                partial = client.get(f"/api/runs/{rid}").json()
                if partial["answer"]:
                    break
                time.sleep(0.02)
        finally:
            resume.set()
        run = wait_run(client, rid)
        events = replay(client, run["session_id"])
    assert partial["answer"] == "检查" and partial["citations"] == []
    assert run["status"] == "completed"
    assert run["answer"].startswith("检查[1]继续。\n\n") and "引用" in run["answer"]
    assert [c["number"] for c in run["citations"]] == [1]
    assert "location" not in run["citations"][0]
    assert "".join(e["text"] for e in events if e["type"] == "answer.delta") == run["answer"]


def test_restart_uses_delivery_even_without_citations_or_short_term_events(deployment, weknora, tmp_path):
    import json
    import sqlite3
    from contextlib import closing

    configure(deployment)
    weknora(search_response(chunk()), search_response(), search_response())
    requests = []

    def model(request):
        requests.append(json.loads(request.content))
        return model_stream({"content": "检查[1][66]。"}, "stop")

    options = dict(business=assistant(), default_storage=True, AGENT_WORKSPACE_DIR=str(tmp_path))
    with with_model(model, **options) as client:
        first = ask(client)
        sid = first["session_id"]
        second = ask(client, session_id=sid)
    assert first["citations"] and second["citations"] == []
    assert "未找到匹配" in second["answer"]
    path = tmp_path / ".storage" / "agent.sqlite3"
    with closing(sqlite3.connect(path)) as db:
        db.execute("DELETE FROM log_session_event WHERE event_type='answer.delta'")
        db.commit()
        rows = [json.loads(row[0]) for row in db.execute("SELECT knowledge_delivery FROM t_run ORDER BY id")]
    assert rows[0]["origins"] == {"1": dict(instance="https://knowledge.test/api/v1", library_id="kb-1")}
    assert rows[1] == dict(answer=second["answer"], citations=[], origins={})
    with with_model(model, **options) as client:
        assert client.get(f"/api/sessions/{sid}").json()["runs"] == [first, second]
        assert client.get(f"/api/runs/{first['run_id']}").json() == first
        assert client.get(f"/api/runs/{second['run_id']}").json() == second
        assert ask(client, session_id=sid)["base_run_id"] == second["run_id"]
        assert client.delete(f"/api/sessions/{sid}").status_code == 204
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("SELECT knowledge_delivery FROM t_run").fetchall() == []
    assert "[66]" not in str(requests[1:])
    assert any(first["answer"] in block["text"] for message in requests[1]["messages"]
               if message["role"] == "assistant" for block in message["content"] if block["type"] == "text")


def test_mixed_scope_preserves_business_tool_and_callback_failure_discards_citations(deployment, weknora):
    from app.extensions import BusinessFailure, Documents
    from support.runs import find_response, read_marker

    configure(deployment)
    restricted = chunk(knowledge_id="other", content="unapproved", knowledge_title="unapproved")
    weknora(search_response(chunk(), restricted), search_response(chunk()))
    responses = iter([
        find_response("read_marker"),
        model_stream({"content": "先查[1]。", "tool_calls": [
            dict(index=0, id="marker", type="function", function=dict(name="read_marker", arguments="{}")),
        ]}, "tool_calls"),
        model_stream({"content": "再查[2]。"}, "stop"),
        model_stream({"content": "未交付[1]。"}, "stop"),
    ])
    callbacks = []

    async def scope(login, target):
        return Documents(frozenset({"doc-7"}))

    async def receive(value):
        callbacks.append(value)
        if len(callbacks) > 1:
            raise BusinessFailure()

    business = assistant(scope, local_tools=(read_marker,), bind=lambda run: RunHooks(after_result=receive))
    with with_model(lambda request: next(responses), business=business) as client:
        run = ask(client)
        sid = run["session_id"]
        events = replay(client, sid)
        failed = ask(client, session_id=sid)
        snapshot = client.get(f"/api/sessions/{sid}").json()
    assert snapshot["runs"] == [run, failed]
    assert snapshot["context_head_run_id"] == run["run_id"]
    assert "unapproved" not in str((events, snapshot, callbacks))
    assert run["answer"].startswith("先查[1]。再查。")
    assert [c["number"] for c in run["citations"]] == [1]
    assert "location" not in run["citations"][0]
    assert next(t for t in run["tools"] if t["name"] == "read_marker")["output"] == "sample-marker"
    assert failed["status"] == "failed" and failed["citations"] == []
    assert callbacks[1].citations[0].number == 1


def test_later_model_step_cannot_cite_evidence_lost_to_window(deployment, weknora):
    import json
    from support.runs import find_response

    configure(deployment, max_chunk_chars=6000, max_total_chars=6000)
    weknora(search_response(chunk(content="evidence-" + "a" * 5100)))
    requests = []

    @tool_policy(ReadOnly())
    def lookup() -> str:
        """Read device logs."""
        return "b" * 5100

    def model(request):
        requests.append(json.loads(request.content))
        if len(requests) == 1:
            return find_response("lookup")
        if len(requests) == 2:
            return model_stream({"content": "查记录[1]。", "tool_calls": [
                dict(index=0, id="log", type="function", function=dict(name="lookup", arguments="{}")),
            ]}, "tool_calls")
        return model_stream({"content": "复核[1]。"}, "stop")

    with with_model(model, business=assistant(local_tools=(lookup,)),
                    MODEL_CONTEXT_WINDOW="3800", MODEL_OUTPUT_RESERVE="1000") as client:
        run = ask(client)
    assert run["status"] == "completed"
    assert "[n]" in str(requests[1]["messages"][0])
    assert "evidence-" in str(requests[1]) and "evidence-" not in str(requests[2])
    assert run["answer"].startswith("查记录[1]。复核。")
    assert "引用" in run["answer"] and "窗口" in run["answer"]
    assert [c["number"] for c in run["citations"]] == [1]

from support.prompts import calibrate_small_prompt


@pytest.fixture(autouse=True)
def _calibrated_small_prompt(monkeypatch, tmp_path_factory):
    from .test_context_window import SMALL
    calibrate_small_prompt(monkeypatch, tmp_path_factory, SMALL)
