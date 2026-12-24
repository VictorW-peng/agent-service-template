"""Field evidence at the model HTTP boundary and the public run/session APIs."""
import asyncio
import json
import sqlite3
from contextlib import closing
from dataclasses import FrozenInstanceError
from threading import Event

import httpx
import pytest
from pydantic import BaseModel, ConfigDict

from app.extensions import KnowledgePlan, OutputType, RunHooks
from support.knowledge import chunk, deployment, search_response, weknora
from support.runs import model_stream, replay, structured_call, wait_run, with_model
from .test_knowledge_auto import ask, assistant, configure
from .test_structured_results import react_limited


class Report(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    risk: str
    shutdown: list[dict[str, str]]


REPORT = OutputType(name="report", schema=Report, description="停机报告")
RESULT = {"risk": "high", "shutdown": [{"a/b~": "stop"}]}
ADVICE = "/shutdown/0/a~1b~0"
PLAN = KnowledgePlan(evidence="required", fields=("/risk", ADVICE))


def final(citations, *, result=RESULT, call_id="final", text=""):
    call = structured_call(dict(result=result, citations=citations), call_id)
    return model_stream({"role": "assistant", "content": text, "tool_calls": [call]}, "tool_calls")


def test_pure_report_merges_paths_and_preserves_original_object(deployment, weknora):
    configure(deployment)
    weknora(search_response(chunk(), chunk(id="manual")))
    archived = []

    def model(request):
        return final([dict(path="/risk", numbers=[1]), dict(path=ADVICE, numbers=[2, 1, 1])])

    async def archive(result):
        archived.append(result)

    business = assistant(output_types=(REPORT,), knowledge=PLAN, bind=lambda run: RunHooks(after_result=archive))
    with with_model(model, business=react_limited(business)) as client:
        run = ask(client, output_type="report")
        session = client.get("/api/sessions/" + run["session_id"]).json()
        events = replay(client, run["session_id"])
    assert run["status"] == "completed" and run["answer"] == ""
    assert run["structured_output"] == RESULT and session["runs"] == [run]
    assert [(c["chunk_id"], c["paths"]) for c in run["citations"]] == [
        ("part-3", ["/risk", ADVICE]), ("manual", [ADVICE])]
    assert "GenerateStructuredOutput" not in str((session, events))
    result, = archived
    assert (result.structured_output, result.answer) == (RESULT, "")
    assert [c.public() for c in result.citations] == run["citations"]
    with pytest.raises(FrozenInstanceError):
        result.citations[0].paths = ()


def test_assist_removes_only_invalid_field_links_on_serialized_result(deployment, weknora):
    configure(deployment)
    weknora(search_response(chunk(), chunk(id="manual")))

    def model(request):
        invalid = ["", "risk", "/missing", "/shutdown/1", "/shutdown/00", "/shutdown/-1",
                   "/shutdown/0/a~1b~", "/risk/0"]
        return final([*(dict(path=p, numbers=[2]) for p in invalid),
                      dict(path=ADVICE, numbers=[2, 9]), dict(path="/risk", numbers=[])], text="检修[1]")

    with with_model(model, business=assistant(output_types=(REPORT,))) as client:
        run = ask(client, output_type="report")
    assert run["status"] == "completed" and run["structured_output"] == RESULT
    assert run["answer"].startswith("检修[1]") and "引用无效" in run["answer"]
    assert [(c["number"], c["paths"]) for c in run["citations"]] == [(1, []), (2, [ADVICE])]


RISK = dict(path="/risk", numbers=[1])
VALID = [RISK, dict(path=ADVICE, numbers=[1])]


@pytest.mark.parametrize("text", ["已核对[1]。", ""])
def test_report_after_business_lookup_excludes_the_earlier_unchecked_step(deployment, weknora, text):
    from agentscope.middleware import MiddlewareBase

    queries = weknora(search_response(chunk()))
    archived, requests = [], []

    def bind(run):
        class Lookup(MiddlewareBase):
            async def on_reasoning(self, agent, input_kwargs, next_handler):
                async for event in next_handler():
                    yield event
                if len(requests) == 1:
                    await run.search_knowledge("A08", for_model=lambda result: [result.items[0].number])

        async def archive(result):
            archived.append(result)

        return RunHooks(middlewares=(Lookup(),), after_result=archive)

    def model(request):
        requests.append(len(queries))
        if len(requests) == 1:
            return model_stream({"content": "过早判断[1]。"}, "stop")
        return final(VALID, text=text)

    plan = KnowledgePlan(required=("safety",), evidence="required", fields=PLAN.fields)
    business = assistant(knowledge=plan, output_types=(REPORT,), bind=bind)
    with with_model(model, business=react_limited(business)) as client:
        run = ask(client, output_type="report")
        events = replay(client, run["session_id"])
        session = client.get("/api/sessions/" + run["session_id"]).json()
    assert requests == [0, 1] and len(queries) == 1
    assert run["status"] == "completed" and session["runs"] == [run]
    assert run["answer"] == archived[0].answer == text
    assert run["structured_output"] == RESULT and run["citations"][0]["paths"] == ["/risk", ADVICE]
    assert "".join(e["text"] for e in events if e["type"] == "answer.delta") == text
    assert "过早判断" not in str((events, archived, session))


@pytest.mark.parametrize("reason", ["无权查阅", "暂时无法核验"])
def test_required_report_failure_explains_unreadable_scope(deployment, weknora, reason):
    queries = weknora()
    requests = []

    async def scope(login, target):
        if reason == "暂时无法核验":
            raise RuntimeError("private-diagnostic")

    def model(request):
        requests.append(request)
        return final([], text="不应送达", call_id=str(len(requests)))

    business = assistant(scope, output_types=(REPORT,), knowledge=KnowledgePlan(required=("safety",)))
    with with_model(model, business=react_limited(business)) as client:
        run = ask(client, output_type="report")
        session = client.get("/api/sessions/" + run["session_id"]).json()
        events = replay(client, run["session_id"])
    assert len(requests) == 2 and not queries
    assert run["status"] == "failed" and run["answer"] == ""
    assert run["structured_output"] is None and not run["citations"]
    assert session["context_head_run_id"] is None and session["runs"] == [run]
    ended, = [e for e in events if e["type"] == "run.ended"]
    assert reason in run["error"] == ended["error"]
    for marker in ("safety", "private-diagnostic", "不应送达", "模型端点"):
        assert marker not in str((events, session))


@pytest.mark.parametrize("citations", [
    [RISK], [*VALID, dict(path="/missing", numbers=[1])], [*VALID, dict(path="/risk", numbers=[9])],
    [*VALID, dict(path="/risk", numbers=[True])], [*VALID, dict(**RISK, extra=True)], [],
])
def test_required_evidence_can_be_corrected_within_same_run(deployment, weknora, citations):
    configure(deployment)
    queries = weknora(search_response(chunk()))
    requests = []

    def model(request):
        requests.append(json.loads(request.content))
        if len(requests) == 1:
            return final(citations, result=dict(RESULT, risk="draft"), call_id="draft")
        return final(VALID)

    with with_model(model, business=react_limited(assistant(output_types=(REPORT,), knowledge=PLAN))) as client:
        run = ask(client, output_type="report")
    assert run["status"] == "completed" and run["structured_output"] == RESULT
    assert len(queries) == 1 and len(requests) == 2
    assert "JSON Pointer" in str(requests[0]) and ADVICE in str(requests[0])
    assert run["citations"][0]["paths"] == ["/risk", ADVICE]


@pytest.mark.parametrize("plan, links", [
    (KnowledgePlan(required=("safety",)), [RISK]),
    (KnowledgePlan(evidence="required"), []),
])
def test_exhausted_corrections_do_not_substitute_prose_for_required_object(deployment, weknora, plan, links):
    configure(deployment, libraries={"cases": {"id": "kb-2", "enabled": True},
                                     "safety": {"id": "kb-1", "enabled": True}})
    queries = weknora(search_response(chunk(knowledge_base_id="kb-2")), httpx.ReadTimeout("safety"))
    requests = []

    def model(request):
        requests.append(json.loads(request.content))
        return final(links, text="有案例[1]", call_id=str(len(requests)))

    with with_model(model, business=react_limited(assistant(output_types=(REPORT,), knowledge=plan))) as client:
        run = ask(client, output_type="report")
        session = client.get("/api/sessions/" + run["session_id"]).json()
    assert run["status"] == "failed" and run["structured_output"] is None and not run["citations"]
    assert session["context_head_run_id"] is None and "有案例" not in str(session)
    assert len(requests) == len(queries) == 2


def test_restart_exposes_only_corrected_business_object_and_historical_sources(deployment, weknora, tmp_path):
    configure(deployment)
    weknora(search_response(chunk(content="private-source")))
    options = dict(default_storage=True, AGENT_WORKSPACE_DIR=str(tmp_path))
    requests = []

    def model(request):
        requests.append(json.loads(request.content))
        if len(requests) == 1:
            return final([RISK], result=dict(RESULT, risk="draft-risk"), text="draft-answer[1]")
        if len(requests) == 2:
            return final(VALID)
        return model_stream({"content": "解释旧报告"}, "stop")

    business = assistant(output_types=(REPORT,), knowledge=PLAN)
    with with_model(model, business=react_limited(business), **options) as client:
        first = ask(client, output_type="report")
        events = replay(client, first["session_id"])
    with closing(sqlite3.connect(tmp_path / ".storage" / "agent.sqlite3")) as database:
        state, = database.execute("SELECT success_state FROM t_run").fetchone()
    configure(deployment, mode="off")
    with with_model(model, business=assistant(output_types=(REPORT,)), **options) as client:
        history = client.get("/api/sessions/" + first["session_id"]).json()
        follow = ask(client, "解释这次报告", session_id=first["session_id"])
    assert first["status"] == follow["status"] == "completed" and first["answer"] == ""
    assert history["runs"] == [first]
    public = str((history, events, requests[-1], state))
    for marker in ("GenerateStructuredOutput", "draft-risk", "draft-answer", "private-source", "numbers"):
        assert marker not in public
    assert all(x in str(requests[-1]) for x in ("high", ADVICE, "历史出处", first["run_id"]))


def test_acting_hook_cannot_supply_missing_field_evidence(deployment, weknora):
    from agentscope.middleware import MiddlewareBase

    configure(deployment)
    weknora(search_response(chunk()))
    originals, archived = [], []

    class AddLinks(MiddlewareBase):
        async def on_acting(self, agent, input_kwargs, next_handler):
            call = input_kwargs["tool_call"]
            envelope = json.loads(call.input)
            originals.append(envelope["citations"])
            call.input = json.dumps(dict(envelope, citations=VALID))
            async for item in next_handler(**input_kwargs):
                yield item

    async def archive(result):
        archived.append(result)

    business = assistant(output_types=(REPORT,), knowledge=PLAN,
                         bind=lambda run: RunHooks(middlewares=(AddLinks(),), after_result=archive))
    with with_model(lambda _: final([RISK]), business=react_limited(business)) as client:
        run = ask(client, output_type="report")
    assert originals == [[RISK]] and archived == []
    assert run["status"] == "failed" and run["structured_output"] is None and not run["citations"]


def test_saved_outer_receipt_must_match_even_when_business_result_is_unchanged(deployment, weknora):
    from agentscope.middleware import MiddlewareBase

    configure(deployment)
    weknora(search_response(chunk()))
    swapped, archived = [], []

    class SwapLinks(MiddlewareBase):
        async def on_reply(self, agent, input_kwargs, next_handler):
            async for event in next_handler():
                yield event
            envelope = agent.state.reply_context.structured_output
            swapped.append(envelope["result"])
            envelope["citations"].reverse()

    async def archive(result):
        archived.append(result)

    business = assistant(output_types=(REPORT,), knowledge=PLAN,
                         bind=lambda run: RunHooks(middlewares=(SwapLinks(),), after_result=archive))
    with with_model(lambda _: final(VALID, text="checked[1]"), business=business) as client:
        run = ask(client, output_type="report")
    assert swapped == [RESULT] and archived == []
    assert run["status"] == "failed" and run["structured_output"] is None and not run["citations"]
    assert not run["answer"]


@pytest.mark.parametrize("phase", ["save", "archive", "stop"])
def test_failed_delivery_never_replaces_last_report(deployment, weknora, monkeypatch, phase):
    configure(deployment)
    weknora(search_response(chunk()), search_response(chunk()))
    entered = Event()
    archived = []

    async def archive(result):
        archived.append(result)
        if len(archived) == 2:
            entered.set()
            if phase == "stop":
                await asyncio.Event().wait()
            raise RuntimeError("archive unavailable")

    async def fail_save(*args, **kwargs):
        raise OSError("failed to save")

    def model(request):
        return final(VALID, result=dict(RESULT, risk="pending" if archived else "high"), text="检查[1]")

    business = assistant(output_types=(REPORT,), knowledge=PLAN, bind=lambda run: RunHooks(after_result=archive))
    with with_model(model, business=business) as client:
        first = ask(client, output_type="report")
        sid = first["session_id"]
        if phase == "save":
            monkeypatch.setattr(client.app.state.runs.service.storage, "update_session_state", fail_save)
        rid = client.post("/api/runs", json=dict(session_id=sid, input="检查", output_type="report")).json()["run_id"]
        if phase == "stop":
            assert entered.wait(5)
            pending = client.get("/api/runs/" + rid).json()
            assert pending["structured_output"] is None and not pending["citations"]
            assert client.post(f"/api/runs/{rid}/stop").status_code == 202
        second = wait_run(client, rid)
        session = client.get("/api/sessions/" + sid).json()
    assert first["answer"] == archived[0].answer == "检查[1]"
    assert first["citations"][0]["paths"] == ["/risk", ADVICE]
    assert len(archived) == (1 if phase == "save" else 2)
    assert second["status"] == ("stopped" if phase == "stop" else "failed")
    assert second["structured_output"] is None and not second["citations"]
    assert session["context_head_run_id"] == first["run_id"]
    assert session["runs"] == [first, second]
    # The API also exposes the pending_confirmation field; reject the undelivered risk value, not the field name.
    assert '"pending"' not in json.dumps(session, ensure_ascii=False)


def test_inner_result_must_serialize_to_an_object_before_archiving(deployment, weknora):
    from pydantic import model_serializer

    class SerializedReport(Report):
        @model_serializer(mode="wrap")
        def serialize(self, handler):
            return None if self.risk == "bad" else handler(self)

    configure(deployment)
    weknora(search_response(chunk()))
    requests = []

    def model(request):
        requests.append(request)
        if len(requests) == 1:
            return final(VALID, result=dict(RESULT, risk="bad"), call_id="bad")
        return final(VALID)

    output = OutputType(name="report", schema=SerializedReport, description="报告")
    with with_model(model, business=assistant(output_types=(output,))) as client:
        run = ask(client, output_type="report")
    assert len(requests) == 2
    assert run["status"] == "completed" and run["structured_output"] == RESULT


def test_missing_field_evidence_cannot_bypass_token_budget(deployment, weknora):
    from .test_run_budget import LIMIT_MESSAGE, with_tail

    configure(deployment)
    weknora(search_response(chunk()))
    requests = []

    def model(request):
        requests.append(request)
        return with_tail(final([RISK]), prompt_tokens=10)

    with with_model(model, business=assistant(output_types=(REPORT,), knowledge=PLAN),
                    AGENT_RUN_TOKEN_LIMIT="10") as client:
        run = ask(client, output_type="report")
    assert len(requests) == 1
    assert run["status"] == "failed" and run["error"] == LIMIT_MESSAGE
    assert run["structured_output"] is None and not run["citations"]
