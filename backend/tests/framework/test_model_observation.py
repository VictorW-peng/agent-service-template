"""Compare accepted runs against actual requests at the OpenAI transport."""
import asyncio
import json
from dataclasses import replace
from threading import Event

import httpx2
import pytest
from agentscope.middleware import MiddlewareBase
from agentscope.tool import ToolChoice

from app.bootstrap import application
from app.extensions import ContextPolicy, RunHooks
from app.framework.config.settings import PROJECT, TEMPLATE_VERSION
from support.runs import model_stream, poll_run, read_marker, replay, run_metrics, wait_run, with_model
from support.store_fixture import instrument_development_runs
from support.tool_audit import audit_rows
from .test_history_access import Device, Grants, authorize


def test_one_request_retains_explicit_zero_without_recounting_replay():
    received = []

    def respond(request):
        received.append(json.loads(request.content))
        return model_stream({"content": "answer"}, "stop", usage={"prompt_tokens": 11, "completion_tokens": 0})

    with with_model(respond) as client:
        ids = client.post("/api/runs", json={"input": "question"}).json()
        run = wait_run(client, ids["run_id"])
        assert run["status"] == "completed"
        for _ in range(2):
            assert "input_tokens" not in str(replay(client, ids["session_id"]))
        summary, steps = run_metrics(client, ids["run_id"])
    assert len(received) == summary.model_calls == 1
    assert (summary.input_tokens, summary.output_tokens, summary.usage_state) == (11, 0, "complete")
    model, = steps
    assert (model.input_tokens, model.output_tokens, model.status) == (11, 0, "success")
    assert model.resources["model_call_seq"] == 1
    assert 0 <= model.first_response_ms <= model.duration_ms


@pytest.mark.parametrize(("tails", "expected"), [
    ([], (None, None, "unknown")),
    ([{"total_tokens": 100}], (None, None, "unknown")),
    ([{"prompt_tokens": 0}], (0, None, "partial")),
    ([{"prompt_tokens": 4, "completion_tokens": 8}, {"prompt_tokens": 5},
      {"prompt_tokens": None, "completion_tokens": 9}, {"completion_tokens": 9}], (5, 9, "complete")),
    ([{"prompt_tokens": -1, "completion_tokens": True}], (None, None, "unknown")),
    ([{"prompt_tokens": "10", "completion_tokens": 7.0}], (None, None, "unknown")),
    ([{"prompt_tokens": "N/A", "completion_tokens": 3}], (None, 3, "partial")),
    ([{"prompt_tokens": 7.5, "completion_tokens": 3}], (None, 3, "partial")),
    ([{"prompt_tokens": 4, "completion_tokens": "N/A"}], (4, None, "partial")),
])
def test_independent_usage_frames_report_only_present_fields(tails, expected):
    def respond(request):
        chunks = model_stream({"content": "answer"}, "stop").text.split("data: [DONE]")[0]
        for usage in tails:
            chunk = {"id": "c", "object": "chat.completion.chunk", "created": 1,
                     "model": "test-model", "choices": [], "usage": usage}
            chunks += f"data: {json.dumps(chunk)}\n\n"
        return httpx2.Response(200, headers={"content-type": "text/event-stream"},
                               text=chunks + "data: [DONE]\n\n")

    # Queue observation and answer writes so SQLite lock contention cannot obscure usage parsing.
    with with_model(respond, single_connection=True) as client:
        rid = client.post("/api/runs", json={"input": "question"}).json()["run_id"]
        run = wait_run(client, rid)
        assert (run["status"], run["answer"]) == ("completed", "answer")
        summary, (step,) = run_metrics(client, rid)
    assert summary.details_complete
    assert (summary.input_tokens, summary.output_tokens, summary.usage_state) == expected
    assert (step.input_tokens, step.output_tokens) == expected[:2]


@pytest.mark.parametrize("failure", ["connect", "truncated"])
def test_failed_request_settles_before_or_after_first_response(failure):
    def respond(request):
        if failure == "connect":
            raise httpx2.ConnectError("private-failure")
        return model_stream({"content": "partial"}, None, usage={"prompt_tokens": 5})

    with with_model(respond) as client:
        rid = client.post("/api/runs", json={"input": "question"}).json()["run_id"]
        assert wait_run(client, rid)["status"] == "failed"
        summary, (step,) = run_metrics(client, rid)
    assert summary.model_calls == 1
    assert step.status == "failed"
    assert step.duration_ms >= 0
    assert (step.first_response_ms is None) == (failure == "connect")
    assert step.input_tokens == summary.input_tokens == (None if failure == "connect" else 5)
    assert step.reason == ("model_first_response" if failure == "connect" else "model_stream_idle")
    assert "private-failure" not in str(step)


def test_middleware_abandoning_a_stream_releases_the_response_and_settles_it():
    closed = []

    class Unread(httpx2.AsyncByteStream):
        async def __aiter__(self):
            yield model_stream({"content": "unread"}, "stop").content

        async def aclose(self):
            closed.append(True)

    class StopEarly(MiddlewareBase):
        async def on_model_call(self, agent, input_kwargs, next_handler):
            await next_handler()
            raise RuntimeError("abandon")

    business = replace(application, bind=lambda run: RunHooks(middlewares=(StopEarly(),)))
    with with_model(lambda _: httpx2.Response(200, stream=Unread()), business=business) as client:
        rid = client.post("/api/runs", json={"input": "question"}).json()["run_id"]
        assert wait_run(client, rid)["status"] == "failed"
        summary, (step,) = run_metrics(client, rid)
    assert closed == [True]
    assert summary.model_calls == 1
    assert step.status == "interrupted"
    assert step.first_response_ms is None
    assert step.finished_at is not None


def test_required_tools_and_prompt_updates_follow_the_actual_requests():
    requests = []

    def bind(run):
        class Select(MiddlewareBase):
            async def on_model_call(self, agent, input_kwargs, next_handler):
                if len(requests) == 1:
                    run.update_prompt(requirements="private-requirement")
                if len(requests) == 2:
                    run.update_prompt(data={"field": "private-data"})
                    return await next_handler(tool_choice=ToolChoice(mode="none"))
                return await next_handler(tool_choice=ToolChoice(mode="required", tools=["read_marker"]))
        return RunHooks(middlewares=(Select(),))

    def respond(request):
        requests.append(json.loads(request.content))
        if len(requests) == 3:
            return model_stream({"content": "done"}, "stop", usage={"prompt_tokens": 8})
        call = dict(index=0, id="same", type="function", function=dict(name="read_marker", arguments="{}"))
        usage = {"prompt_tokens": 2, "completion_tokens": 4} if len(requests) == 1 else None
        return model_stream({"tool_calls": [call]}, "tool_calls", usage=usage)

    business = replace(application, bind=bind, local_tools=(read_marker,))
    with with_model(respond, business=business, OPENAI_MODEL="configured") as client:
        rid = client.post("/api/runs", json={"input": "question"}).json()["run_id"]
        assert wait_run(client, rid)["status"] == "completed"
        summary, steps = run_metrics(client, rid)
        audits = audit_rows(client)
    assert len(requests) == summary.model_calls == 3
    assert (summary.input_tokens, summary.output_tokens, summary.usage_state) == (10, 4, "partial")
    assert (summary.app_name, summary.app_version, summary.template_version) == (
        PROJECT["name"], PROJECT["version"], TEMPLATE_VERSION)
    models = [step for step in steps if step.kind == "model"]
    tools = [step for step in steps if step.kind == "tool"]
    assert len(tools) == len(audits) == 2
    assert [step.parent_step_id for step in tools] == [model.step_id for model in models[:2]]
    assert [step.step_id for step in tools] == [row["invocation_id"] for row in audits]
    assert tools[0].step_id != tools[1].step_id
    resources = [step.resources for step in models]
    assert [r["prompt_revision"] for r in resources] == [0, 1, 1]
    assert [r["model_call_seq"] for r in resources] == [1, 2, 3]
    for index, (body, row) in enumerate(zip(requests, resources, strict=True)):
        assert ("private-requirement" in str(body)) == (index >= 1)
        assert ("private-data" in str(body)) == (index == 2)
        assert row["model"] == body["model"] == "configured"
        assert row["model_version"] is None
        assert row["purpose"] == "inference"
        assert row["prompt_sources"]["contract"] == "1.0.0"
        assert row["prompt_sources"]["agent"] == "1.0.0"
        assert row["prompt_sources"]["business"] == "1.0.0"
        assert row["prompt_sources"]["task_context"] == "1.0.0"
        assert ("requirements" in row["prompt_sources"]) == (index >= 1)
        assert row["tools"] == [t["function"]["name"] for t in body.get("tools", [])]
    assert "private-" not in str(resources)


@pytest.mark.parametrize("stage", ["sent", "usage", "closed"])
@pytest.mark.parametrize("fault", ["raise", "hang"])
def test_optional_writes_do_not_delay_the_stream_or_delivery(stage, fault):
    entered, released = Event(), Event()

    def respond(request):
        return model_stream({"content": "done"}, "stop", usage={"prompt_tokens": 15, "completion_tokens": 7})

    with with_model(respond) as client:
        store = instrument_development_runs(client.app.state.runs).store
        save = store.save_observation

        async def faulty(snapshot, step=None):
            if step and step.kind == "model":
                phase = "closed" if step.finished_at else "usage" if step.input_tokens is not None else "sent"
                if stage == phase:
                    entered.set()
                    try:
                        if fault == "hang":
                            await asyncio.Future()
                        raise OSError("connection lost")
                    finally:
                        released.set()
            await save(snapshot, step)

        store.save_observation = faulty
        rid = client.post("/api/runs", json={"input": "question"}).json()["run_id"]
        assert entered.wait(5)
        result = poll_run(client, rid)
        assert (result["status"], result["answer"]) == ("completed", "done")
        if fault == "hang":
            assert not released.is_set()
        wait_run(client, rid)
        assert released.is_set()
        summary, _ = run_metrics(client, rid)
    assert not summary.details_complete
    assert (summary.model_calls, summary.input_tokens, summary.output_tokens, summary.usage_state) == (
        1, 15, 7, "complete")


@pytest.mark.parametrize("cancel", ["stop", "revoke"])
def test_stop_or_revocation_interrupts_a_stream_even_when_usage_write_hangs(monkeypatch, cancel):
    grants = Grants()
    entered, released, cancelled = Event(), Event(), Event()

    class Waiting(httpx2.AsyncByteStream):
        async def __aiter__(self):
            yield model_stream({"content": "partial"}, None, usage={"prompt_tokens": 12}).content
            try:
                await asyncio.Future()
            finally:
                cancelled.set()

    business = replace(application, access=grants.policy, context=ContextPolicy(Device, authorize))
    with with_model(lambda _: httpx2.Response(200, stream=Waiting()), business=business,
                    AGENT_AUTH_MODE="required", AGENT_ACCESS_RECHECK_SECONDS="0.08") as client:
        client.headers.update(grants.headers("alice"))
        owner_store = client.app.state.runs.store.for_owner

        def instrumented(owner):
            store = owner_store(owner)
            save = store.save_observation

            async def delayed(snapshot, step=None):
                if step and step.input_tokens and not step.finished_at:
                    entered.set()
                    try:
                        await asyncio.Future()
                    finally:
                        released.set()
                await save(snapshot, step)

            store.save_observation = delayed
            return store

        monkeypatch.setattr(client.app.state.runs.store, "for_owner", instrumented)
        rid = client.post("/api/runs", json={"input": "inspect", "context": {"name": "A08"}}).json()["run_id"]
        assert entered.wait(5)
        if cancel == "stop":
            assert client.post(f"/api/runs/{rid}/stop").status_code == 202
        else:
            grants.revoked.add("A08")
        assert cancelled.wait(5)
        assert not released.is_set()
        run = wait_run(client, rid)
        assert released.is_set()
        summary, _ = run_metrics(client, rid)
    if cancel == "stop":
        assert run["status"] == "stopped"
    else:
        assert run["error_code"] == "access_revoked"
    assert (summary.model_calls, summary.input_tokens, summary.output_tokens) == (1, 12, None)
    assert not summary.details_complete
