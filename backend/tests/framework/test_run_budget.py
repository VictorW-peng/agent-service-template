"""Run-level token limits through the HTTP API and real SDK dispatch."""
import asyncio
import json
from dataclasses import replace
from threading import Event

import httpx2
import pytest
from sqlalchemy import select

from app.bootstrap import application
from app.extensions import ReadOnly, RunHooks, tool_policy
from app.framework.db.schema import runs
from support.access import TestAccess
from support.store_fixture import instrument_development_runs
from support.runs import (
    find_response, model_stream, read_marker, replay, run_metrics, structured_call, wait_run, with_model,
)
from support.tool_audit import audit_rows
from .test_context_window import SMALL, ask, is_summary, summary_response
from .test_structured_results import DEVICE, react_limited


@pytest.mark.parametrize(("app_limit", "business_limit", "expected"), [
    ("", None, None), ("12", None, 12), ("", 7, 7), ("12", 7, 7), ("4", 7, 4),
])
def test_run_uses_the_tighter_trusted_limit(app_limit, business_limit, expected):
    def respond(request):
        return model_stream({"content": "answer"}, "stop", usage={"prompt_tokens": 3})

    business = replace(application, bind=lambda run: RunHooks(token_limit=business_limit))
    with with_model(respond, business=business, AGENT_RUN_TOKEN_LIMIT=app_limit) as client:
        assert client.post("/api/runs", json={"input": "question", "token_limit": 900}).status_code == 422
        rid = client.post("/api/runs", json={"input": "question"}).json()["run_id"]
        assert wait_run(client, rid)["status"] == "completed"
        summary, _ = run_metrics(client, rid)
    assert summary.token_limit == expected
    assert summary.input_tokens == 3


@pytest.mark.parametrize("value", [True, 0, -1, 2**63, "10", 1.5])
def test_invalid_hook_limit_fails_before_any_model_request(value):
    received = []

    def respond(request):
        received.append(request)
        return model_stream({"content": "answer"}, "stop")

    business = replace(application, bind=lambda run: RunHooks(token_limit=value))
    with with_model(respond, business=business) as client:
        rid = client.post("/api/runs", json={"input": "question"}).json()["run_id"]
        assert wait_run(client, rid)["status"] == "failed"
    assert not received


LIMIT_MESSAGE = "本次任务已达到执行限制，请缩小问题范围后重试。"


def private_reason(client, rid):
    async def read():
        async with client.app.state.business_transaction() as conn:
            return await conn.scalar(select(runs.c.internal_reason).where(runs.c.run_no == rid))
    return client.portal.call(read)


def call(name, index=0, **kwargs):
    return dict(index=index, id=f"call-{index}", type="function",
                function=dict(name=name, arguments=json.dumps(kwargs)))


def with_tail(response, **usage):
    chunks = response.text.split("data: [DONE]")[0]
    tail = {"id": "c", "object": "chat.completion.chunk", "created": 1,
            "model": "test-model", "choices": [], "usage": usage}
    return httpx2.Response(200, headers={"content-type": "text/event-stream"},
                           text=chunks + f"data: {json.dumps(tail)}\n\ndata: [DONE]\n\n")


def test_late_usage_blocks_every_pending_call_including_a_business_tool_named_like_the_finalizer():
    requests = []
    sent = []

    @tool_policy(ReadOnly())
    def GenerateStructuredOutput(token_limit: int) -> str:
        """A business operation with no special privileges."""
        sent.append(token_limit)
        return "published"

    def respond(request):
        requests.append(request)
        if len(requests) == 1:
            return with_tail(find_response("GenerateStructuredOutput"), prompt_tokens=9800)
        if len(requests) == 2:
            calls = [call("GenerateStructuredOutput", i, token_limit=20000) for i in range(2)]
            calls.append(call("discover_capabilities", 2, mode="list", kind="tool"))
            return with_tail(model_stream({"tool_calls": calls}, "tool_calls"), completion_tokens=200)
        return model_stream({"content": "unexpected"}, "stop")

    business = replace(application, local_tools=(GenerateStructuredOutput,))
    with with_model(respond, business=business, AGENT_RUN_TOKEN_LIMIT="10000") as client:
        rid = client.post("/api/runs", json={"input": "question"}).json()["run_id"]
        run = wait_run(client, rid)
        assert not sent
        assert run["status"] == "failed" and run["error"] == LIMIT_MESSAGE
        assert private_reason(client, rid) == "budget_exceeded"
        rows = audit_rows(client)
        summary, _ = run_metrics(client, rid)
    assert summary.model_calls == len(requests) == 2
    assert summary.token_limit == 10000 and summary.usage_state == "partial"
    assert len(rows) == len({row["invocation_id"] for row in rows}) == 2
    for row in rows:
        assert row["tool_name"] == "GenerateStructuredOutput"
        assert (row["dispatch"], row["outcome"], row["reason"]) == ("not_sent", "not_executed", "budget_exceeded")


@pytest.mark.parametrize("reply", ["explanation", "invalid", "exhausted"])
def test_a_structured_run_needs_a_valid_object_before_delivery(reply):
    requests = []
    archived = []

    async def archive(result):
        archived.append(result)

    def respond(request):
        requests.append(request)
        if reply == "exhausted" and len(requests) == 1:
            return model_stream({"content": "first"}, "stop")
        if reply == "invalid":
            return model_stream({"tool_calls": [structured_call({"device_id": 42})]}, "tool_calls",
                                usage={"prompt_tokens": 10})
        return model_stream({"content": "incomplete"}, "stop", usage={"prompt_tokens": 10})

    business = replace(application, output_types=(DEVICE,), bind=lambda run: RunHooks(after_result=archive))
    if reply == "exhausted":
        business = react_limited(business)
    with with_model(respond, business=business, AGENT_RUN_TOKEN_LIMIT="10") as client:
        rid = client.post("/api/runs", json={"input": "question", "output_type": DEVICE.name}).json()["run_id"]
        run = wait_run(client, rid)
        assert run["status"] == "failed" and run["error"] == LIMIT_MESSAGE
        assert run["structured_output"] is None and not archived
        assert private_reason(client, rid) == "budget_exceeded"
    assert len(requests) == (2 if reply == "exhausted" else 1)


@pytest.mark.parametrize(("valid", "oversized"), [(True, False), (False, False), (False, True)])
def test_summary_usage_stops_later_batches_and_main_inference_even_on_summary_fallback(valid, oversized):
    requests = []

    def respond(request):
        body = json.loads(request.content)
        requests.append(body)
        if is_summary(body):
            if valid:
                return summary_response(usage={"prompt_tokens": 8, "completion_tokens": 2})
            return model_stream({"content": "unusable summary"}, "stop", usage={"prompt_tokens": 10})
        return model_stream({"content": "甲" * 18000}, "stop")

    with with_model(respond, **SMALL, AGENT_RUN_TOKEN_LIMIT="10") as client:
        first = ask(client, "earlier")
        follow = ask(client, "大" * 13000 if oversized else "follow-up", session_id=first["session_id"])
        assert follow["status"] == "failed" and follow["error"] == LIMIT_MESSAGE
        assert private_reason(client, follow["run_id"]) == "budget_exceeded"
        summary, _ = run_metrics(client, follow["run_id"])
    assert len(requests) == 2 and is_summary(requests[-1])
    assert summary.model_calls == 1 and summary.input_tokens + (summary.output_tokens or 0) == 10


@pytest.mark.parametrize(("structured", "last"), [(False, 200), (False, 500), (True, 200), (True, 500)])
def test_completed_answer_and_authorized_archive_survive_the_last_request(structured, last):
    requests = []
    archived = []

    @tool_policy(ReadOnly())
    def persist(value: str) -> str:
        """Return a synthetic archive receipt for the supplied answer."""
        archived.append(value)
        return "saved"

    def bind(run):
        async def archive(result):
            value = result.structured_output["device_id"] if structured else result.answer
            await run.call_local(persist, value=value)

        return RunHooks(after_result=archive)

    def respond(request):
        requests.append(request)
        if len(requests) == 1:
            return with_tail(find_response("persist"), prompt_tokens=9600, completion_tokens=200)
        if structured:
            response = model_stream({"tool_calls": [structured_call({"device_id": "D-1"})]}, "tool_calls")
        else:
            response = model_stream({"content": "confirmed"}, "stop")
        return with_tail(response, prompt_tokens=100, completion_tokens=last - 100)

    business = replace(application, bind=bind, local_tools=(persist,), output_types=(DEVICE,))
    with with_model(respond, business=business, AGENT_RUN_TOKEN_LIMIT="10000") as client:
        result = ask(client, "question", **({"output_type": DEVICE.name} if structured else {}))
        assert result["status"] == "completed"
        if structured:
            assert result["structured_output"] == {"device_id": "D-1", "alarm_count": 0}
        else:
            assert result["answer"] == "confirmed"
        assert private_reason(client, result["run_id"]) is None
        summary, _ = run_metrics(client, result["run_id"])
        row, = audit_rows(client)
    assert archived == ["D-1" if structured else "confirmed"]
    assert (row["initiator"], row["dispatch"], row["outcome"]) == ("business", "dispatched", "success")
    assert (summary.input_tokens, summary.output_tokens) == (9700, last + 100)
    assert len(requests) == summary.model_calls == 2


@pytest.mark.parametrize("outcome", ["revoked", "failure", "timeout", "stop"])
def test_delivery_failure_at_the_limit_keeps_its_own_cause(outcome):
    auth = TestAccess()
    entered = Event()
    sent = []

    @tool_policy(ReadOnly())
    def persist() -> str:
        """Simulate archive availability without storing an answer."""
        sent.append(True)
        return "saved"

    def bind(run):
        async def archive(result):
            entered.set()
            if outcome == "revoked":
                auth.denied.add(("alice", "tool"))
                await run.call_local(persist)
            elif outcome == "failure":
                raise OSError("private-error")
            else:
                await asyncio.Future()

        return RunHooks(after_result=archive)

    def respond(request):
        return model_stream({"tool_calls": [structured_call({"device_id": "D-1"})]}, "tool_calls",
                            usage={"prompt_tokens": 10})

    business = replace(application, bind=bind, local_tools=(persist,), output_types=(DEVICE,), access=auth.policy)
    with with_model(respond, business=business, AGENT_RUN_TOKEN_LIMIT="10", AGENT_AUTH_MODE="required",
                    RUN_TIMEOUT_SECONDS="2" if outcome == "timeout" else "10") as client:
        client.headers.update(auth.headers("alice"))
        rid = client.post("/api/runs", json={"input": "question", "output_type": DEVICE.name}).json()["run_id"]
        assert entered.wait(5)
        if outcome == "stop":
            assert client.post(f"/api/runs/{rid}/stop").status_code == 202
        result = wait_run(client, rid)
        assert result["status"] == ("stopped" if outcome == "stop" else "failed")
        assert result["structured_output"] is None and not sent
        assert result["error"] != LIMIT_MESSAGE and private_reason(client, rid) is None
        if outcome == "timeout":
            assert "超时" in result["error"]
        if outcome == "revoked":
            row, = audit_rows(client)
            assert (row["authorization"], row["dispatch"]) == ("denied", "not_sent")


def test_failure_keeps_text_and_previous_tool_but_never_publishes_usage_or_advances_history():
    requests = []
    entered, opened = Event(), Event()

    async def respond(request):
        requests.append(json.loads(request.content)["messages"])
        match len(requests):
            case 1:
                return model_stream({"content": "stable"}, "stop")
            case 2:
                entered.set()
                assert await asyncio.to_thread(opened.wait, 4)
                return find_response("read_marker")
            case 3:
                return model_stream({"tool_calls": [call("read_marker")]}, "tool_calls",
                                    usage={"total_tokens": 50000})
            case 4:
                return model_stream({"content": "partial answer"}, "stop", usage={"completion_tokens": 10})
            case 5:
                return model_stream({"content": "next"}, "stop")
            case _:
                return model_stream({"tool_calls": [structured_call({"device_id": "D-2"})]}, "tool_calls",
                                    usage={"prompt_tokens": 5})

    def bind(run):
        return RunHooks(token_limit=5 if run.retry_of_run_id else 10)

    business = replace(application, local_tools=(read_marker,), output_types=(DEVICE,), bind=bind)
    with with_model(respond, business=business) as client:
        first = ask(client, "earlier")
        sid = first["session_id"]
        path = f"/api/sessions/{sid}"
        cursor = client.get(path).json()["cursor"]
        rid = client.post("/api/runs", json={
            "input": "limited question", "session_id": sid, "output_type": DEVICE.name,
        }).json()["run_id"]
        assert entered.wait(5)
        live = replay(client, sid, after=cursor, live=True, opened=opened)
        failed = wait_run(client, rid)
        history = client.get(path).json()
        assert history["runs"][-1] == failed and history["context_head_run_id"] == first["run_id"]
        assert failed["status"] == "failed" and failed["error"] == LIMIT_MESSAGE
        assert failed["answer"] == "partial answer" and failed["structured_output"] is None
        assert failed["tools"][0]["status"] == "success"
        replayed = replay(client, sid, after=cursor)
        for events in (live, replayed):
            assert events[-1]["type"] == "run.ended" and events[-1]["error"] == LIMIT_MESSAGE
        public = json.dumps([history, failed, live, replayed])
        for name in ("token_limit", "input_tokens", "output_tokens", "usage", "model_calls", "internal_reason",
                     "error_code", "agent_error", "budget_exceeded"):
            assert name not in public
        before, _ = run_metrics(client, rid)
        assert (before.model_calls, before.input_tokens, before.output_tokens) == (3, None, 10)
        follow = ask(client, "continue", session_id=sid)
        assert follow["base_run_id"] == first["run_id"] and follow["status"] == "completed"
        assert "stable" in str(requests[4]) and "limited question" not in str(requests[4])
        retried = client.post(f"/api/runs/{rid}/retry").json()["run_id"]
        assert retried != rid and wait_run(client, retried)["status"] == "completed"
        summary, _ = run_metrics(client, retried)
        assert (summary.token_limit, summary.model_calls, summary.input_tokens) == (5, 1, 5)
        assert client.get(f"/api/runs/{rid}").json() == failed
        assert private_reason(client, rid) == "budget_exceeded" and run_metrics(client, rid)[0] == before
    assert len(requests) == 6


@pytest.mark.parametrize("fault", ["exception", "hang", "stale"])
def test_concurrent_runs_keep_separate_budgets_when_model_details_are_unreliable(fault):
    first_sent, second_sent, interrupted = Event(), Event(), Event()
    requests = []

    async def respond(request):
        body = json.loads(request.content)
        requests.append(body)
        if "blocked-question" in str(body):
            first_sent.set()
            assert await asyncio.to_thread(second_sent.wait, 4)
            return with_tail(find_response("read_marker"), prompt_tokens=10)
        if not second_sent.is_set():
            second_sent.set()
            return with_tail(find_response("read_marker"), prompt_tokens=9)
        return model_stream({"content": "done"}, "stop", usage={"completion_tokens": 1})

    with with_model(respond, business=replace(application, local_tools=(read_marker,)),
                    AGENT_RUN_TOKEN_LIMIT="10") as client:
        store = instrument_development_runs(client.app.state.runs).store
        save = store.save_observation
        old = {}

        async def faulty(snapshot, step=None):
            if step and step.kind == "model" and step.input_tokens == 10:
                if fault == "hang":
                    try:
                        await asyncio.Future()
                    finally:
                        interrupted.set()
                if fault == "exception":
                    interrupted.set()
                    raise OSError("private-error")
                await save(snapshot, step)
                await save(*old[snapshot.run_id])
                interrupted.set()
            else:
                if step and step.kind == "model":
                    old.setdefault(snapshot.run_id, (snapshot, step))
                await save(snapshot, step)

        store.save_observation = faulty
        blocked = client.post("/api/runs", json={"input": "blocked-question"}).json()["run_id"]
        assert first_sent.wait(5)
        allowed = ask(client, "other question")
        assert allowed["status"] == "completed" and allowed["answer"] == "done"
        result = wait_run(client, blocked)
        assert result["status"] == "failed" and result["error"] == LIMIT_MESSAGE
        assert private_reason(client, blocked) == "budget_exceeded" and interrupted.is_set()
        summary, _ = run_metrics(client, blocked)
        assert (summary.model_calls, summary.input_tokens) == (1, 10)
        # Concurrent SQLite transactions may lose other optional details.
        # The stale pair completed above and must not roll back known usage.
        if fault != "stale":
            assert not summary.details_complete
        other, _ = run_metrics(client, allowed["run_id"])
        assert (other.model_calls, other.input_tokens, other.output_tokens) == (2, 9, 1)
        assert not audit_rows(client)
    assert len(requests) == 3
