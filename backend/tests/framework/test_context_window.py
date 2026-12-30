"""Model requests at the HTTP boundary, including the SDK's private summary requests."""
import asyncio
import json
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from threading import Event

import httpx2 as httpx
import pytest
from agentscope.agent import Agent
from agentscope.middleware import MiddlewareBase
from agentscope.tool import ToolChoice

from app.bootstrap import application
from app.extensions import ReadOnly, RunHooks, ToolResultRule, tool_policy
from support.runs import find_first, model_stream, replay, run_metrics, structured_call, wait_run, with_model
from support.tool_audit import audit_rows
from .test_structured_results import DEVICE


@pytest.mark.parametrize(("environment", "fields"), [
    ({"MODEL_CONTEXT_WINDOW": "  "}, ["MODEL_CONTEXT_WINDOW"]),
    ({"MODEL_CONTEXT_WINDOW": "0"}, ["MODEL_CONTEXT_WINDOW"]),
    ({"MODEL_OUTPUT_RESERVE": "-1"}, ["MODEL_OUTPUT_RESERVE"]),
    ({"MODEL_OUTPUT_RESERVE": "3.5"}, ["MODEL_OUTPUT_RESERVE"]),
    ({"MODEL_CONTEXT_WINDOW": "32000", "MODEL_OUTPUT_RESERVE": "32000"},
     ["MODEL_CONTEXT_WINDOW", "MODEL_OUTPUT_RESERVE"]),
    ({"MODEL_OUTPUT_RESERVE": "1000", "MODEL_GENERATION_PARAMS": '{"max_tokens":1001}'},
     ["MODEL_OUTPUT_RESERVE", "max_completion_tokens"]),
    ({"MODEL_GENERATION_PARAMS": '{"max_tokens":0}', "MODEL_MAX_TOKENS_FIELD": "max_tokens"},
     ["max_tokens"]),
    ({"MODEL_COMPRESSION_TRIGGER_RATIO": "nan"}, ["MODEL_COMPRESSION_TRIGGER_RATIO"]),
    ({"MODEL_COMPRESSION_TRIGGER_RATIO": "0.91"}, ["MODEL_COMPRESSION_TRIGGER_RATIO"]),
    ({"MODEL_COMPRESSION_TRIGGER_RATIO": "0.01"},
     ["MODEL_COMPRESSION_TRIGGER_RATIO", "reserve_ratio", "context_buffer_ratio"]),
])
def test_invalid_window_prevents_startup(environment, fields):
    with pytest.raises(ValueError) as error, with_model(None, **environment):
        pytest.fail("Invalid model window accepted")
    for name in fields:
        assert name in str(error.value)


def ask(client, question, **options):
    ids = client.post("/api/runs", json={"input": question, **options}).json()
    return wait_run(client, ids["run_id"])


def test_window_applies_to_agent_and_blocks_oversize_before_network():
    requests, windows = [], []

    class InspectAgent(Agent):
        def __init__(self, **kwargs):
            super().__init__(**kwargs)
            windows.append(self.model.context_size)

    def respond(request):
        requests.append(json.loads(request.content))
        return model_stream({"content": "ok"}, "stop")

    business = replace(application, agent_cls=InspectAgent, generation_defaults={"max_tokens": 950})
    with with_model(respond, business=business) as client:
        assert ask(client, "default")["status"] == "completed"
    with with_model(respond, business=business, MODEL_CONTEXT_WINDOW="2000",
                    MODEL_OUTPUT_RESERVE="900", MODEL_GENERATION_PARAMS='{"max_tokens":null}') as client:
        assert ask(client, "small")["status"] == "completed"
        failed = ask(client, '"' * 3000)
        assert failed["status"] == "failed"
        assert "模型窗口" in failed["error"]
        summary, steps = run_metrics(client, failed["run_id"])
        assert (summary.model_calls, summary.usage_state, summary.input_tokens, summary.output_tokens) == (
            0, "none", None, None)
        assert not steps
    assert windows == [1_000_000, 2000, 2000]
    assert len(requests) == 2
    assert not {"max_tokens", "max_completion_tokens"} & requests[-1].keys()


def request_size(body):
    payload = {key: body[key] for key in ("messages", "tools", "tool_choice") if key in body}
    return len(json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode())


def is_summary(body):
    return any(item["function"]["name"] == "generate_structured_output" for item in body.get("tools", []))


def summary_response(text="只分析 M1，待核温度", *, usage=None):
    value = dict.fromkeys(("task_overview", "current_state", "important_discoveries",
                           "next_steps", "context_to_preserve"), text)
    call = {"index": 0, "id": "same-id", "type": "function",
            "function": {"name": "generate_structured_output", "arguments": json.dumps(value)}}
    return model_stream({"role": "assistant", "tool_calls": [call]}, "tool_calls", usage=usage)


def test_compression_threshold_includes_formatted_request_and_runtime_hint():
    requests = []

    def respond(request):
        body = json.loads(request.content)
        requests.append(body)
        if is_summary(body):
            return summary_response()
        return model_stream({"content": "A" * 82000 if len(requests) == 1 else "ok"}, "stop")

    with with_model(respond, MODEL_CONTEXT_WINDOW="32000", MODEL_OUTPUT_RESERVE="4000",
                    MODEL_COMPRESSION_TRIGGER_RATIO="0.8") as client:
        def followup(padding):
            requests.clear()
            initial = ask(client, "M1")
            run = ask(client, "temperature?" + "x" * padding, session_id=initial["session_id"])
            assert run["status"] == "completed"

        followup(0)
        baseline = request_size(requests[-1])
        followup(22399 * 4 - baseline)
        assert len(requests) == 2
        assert request_size(requests[-1]) == 22399 * 4
        followup(22400 * 4 - baseline)
        initial, summary, final = requests
        assert is_summary(summary)
        assert "temperature?" not in str(summary)
        assert "A" * 82000 in str(summary)
        assert "待核温度" in str(final)
        assert "A" * 82000 not in str(final)
        assert str(final).count("temperature?") == 1
        assert all(request_size(body) <= 28000 * 4 for body in requests)


SMALL = dict(MODEL_CONTEXT_WINDOW="8000", MODEL_OUTPUT_RESERVE="1000", MODEL_COMPRESSION_TRIGGER_RATIO="0.6")


@pytest.mark.parametrize("custom", [False, True])
def test_summary_tracks_template_and_business_prompt_sources(monkeypatch, custom):
    from app import bootstrap

    monkeypatch.setitem(bootstrap.PROJECT, "version", "1.9.8")
    monkeypatch.setattr(bootstrap, "TEMPLATE_VERSION", "0.2.0")
    agent = application.agent.model_copy(deep=True)
    config = agent.chat_config.context_config
    expected = {"compression": "0.2.0"}
    if custom:
        config.compression_prompt = "private-summary-rule {current_time}"
        expected["business_compression"] = "1.9.8"
    requests = []

    def respond(request):
        body = json.loads(request.content)
        requests.append(body)
        if is_summary(body):
            return summary_response()
        return model_stream({"content": "x" * 17000 if len(requests) == 1 else "done"}, "stop")

    with with_model(respond, business=replace(application, agent=agent), **SMALL) as client:
        initial = ask(client, "first")
        run = ask(client, "next", session_id=initial["session_id"])
        assert run["status"] == "completed"
        _, steps = run_metrics(client, run["run_id"])
    request, = [body for body in requests if is_summary(body)]
    assert config.compression_prompt.split("{current_time}")[0].splitlines()[0] in str(request["messages"])
    assert "最新有效" in str(request["messages"])
    summary, = [s for s in steps if s.kind == "model" and s.resources["purpose"] == "summary"]
    assert summary.resources["prompt_sources"] == expected
    assert "private-summary-rule" not in str(steps) and "最新有效" not in str(steps)


@pytest.mark.parametrize("outcome", ["invalid", "rejected", "timeout", "stop"])
def test_summary_failure_preserves_successful_start_and_does_not_retry(outcome):
    requests = []
    waiting = Event()

    async def respond(request):
        body = json.loads(request.content)
        requests.append(body)
        if len(requests) == 1:
            return model_stream({"content": "evidence" + "x" * 17000}, "stop")
        if is_summary(body):
            if len(requests) > 2:
                return summary_response()
            if outcome == "invalid":
                return model_stream({"content": "malformed"}, "stop")
            if outcome == "rejected":
                return httpx.Response(400, json={"error": {"message": "private"}})
            waiting.set()
            await asyncio.Event().wait()
        return model_stream({"content": "ok"}, "stop")

    options = {"MODEL_FIRST_RESPONSE_TIMEOUT_SECONDS": "0.3"} if outcome == "timeout" else {}
    with with_model(respond, **SMALL, **options) as client:
        first = ask(client, "first")
        sid = first["session_id"]
        rid = client.post("/api/runs", json={"input": "lost-attempt", "session_id": sid}).json()["run_id"]
        if outcome == "stop":
            assert waiting.wait(5)
            assert client.post(f"/api/runs/{rid}/stop").status_code == 202
        run = wait_run(client, rid)
        summary, steps = run_metrics(client, rid)
        assert summary.model_calls == len(requests) - 1
        compression, = [s for s in steps if s.kind == "compression"]
        assert compression.status == {"stop": "interrupted", "invalid": "discarded"}.get(outcome, "failed")
        private, = [s for s in steps if s.parent_step_id == compression.step_id]
        assert private.resources["purpose"] == "summary"
        assert private.finished_at
        if outcome == "invalid":
            assert run["status"] == "completed"
            assert len(requests) == 3
            assert "evidence" in str(requests[-1]) and "malformed" not in str(requests[-1])
            return
        assert run["status"] == ("stopped" if outcome == "stop" else "failed")
        if outcome != "stop":
            assert ("超时" if outcome == "timeout" else "拒绝") in run["error"]
        assert len(requests) == 2
        follow = ask(client, "continue", session_id=sid)
        assert follow["status"] == "completed" and follow["base_run_id"] == first["run_id"]
        assert "evidence" in str(requests[2]) and "lost-attempt" not in str(requests[2])


def test_one_run_links_hidden_prequery_compression_and_repeated_calls(capsys):
    requests, calls = [], []

    @tool_policy(ReadOnly())
    async def lookup() -> str:
        """Read the selected record."""
        calls.append("lookup")
        await asyncio.sleep(0.04)
        return "record"

    def bind(run):
        class Query(MiddlewareBase):
            async def on_reply(self, agent, input_kwargs, next_handler):
                if requests:
                    await run.call_local(lookup)
                async for event in next_handler(**input_kwargs):
                    yield event

            async def on_model_call(self, agent, input_kwargs, next_handler):
                choice = ToolChoice(mode="required", tools=["lookup"]) if len(calls) in (1, 2) else ToolChoice(mode="none")
                return await next_handler(tool_choice=choice)

        return RunHooks(middlewares=(Query(),))

    class Answer(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b": keepalive\n\n"
            await asyncio.sleep(0.04)
            yield model_stream({"content": "answer"}, None).content
            await asyncio.sleep(0.04)
            yield model_stream({"content": "!"}, "stop").content

    async def respond(request):
        body = json.loads(request.content)
        requests.append(body)
        if len(requests) == 1:
            return model_stream({"content": "甲" * 6500}, "stop")
        if is_summary(body):
            await asyncio.sleep(0.04)
            return summary_response()
        if len(calls) < 3:
            tool = dict(index=0, id="same", type="function", function=dict(name="lookup", arguments="{}"))
            return model_stream({"tool_calls": [tool]}, "tool_calls")
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, stream=Answer())

    business = replace(application, bind=bind, local_tools=(lookup,))
    # This checks complete step correlations. Queue SQLite writes on one
    # connection so optional observations don't race the mandatory audit.
    with with_model(respond, business=business, single_connection=True, **SMALL) as client:
        sid = ask(client, "previous")["session_id"]
        result = ask(client, "current", session_id=sid)
        assert result["status"] == "completed" and result["answer"] == "answer!"
        rid = result["run_id"]
        summary, steps = run_metrics(client, rid)
        assert summary.details_complete
        audits = audit_rows(client)
    records = [json.loads(line) for line in capsys.readouterr().err.splitlines() if line.startswith("{")]
    current = [r for r in records if r.get("run_id") == rid]
    assert current and all(r["session_id"] == sid and r["agent_id"] == summary.agent_id for r in current)
    assert len(calls) == len(audits) == 3 and len(result["tools"]) == 2
    tools = [s for s in steps if s.kind == "tool"]
    assert [s.step_id for s in tools] == [a["invocation_id"] for a in audits]
    assert [s.step_id for s in tools[1:]] == [t["invocation_id"] for t in result["tools"]]
    assert all(s.duration_ms >= 30 for s in tools)
    models = [s for s in steps if s.kind == "model"]
    compression, = [s for s in steps if s.kind == "compression"]
    assert compression.duration_ms >= 30 and models[0].parent_step_id == compression.step_id
    assert len(models) == len(requests) - 1 == summary.model_calls
    assert models[-1].first_response_ms >= 30
    assert models[-1].duration_ms - models[-1].first_response_ms >= 30
    assert summary.duration_ms >= sum(s.duration_ms for s in [*tools, *models])
    for event, key, expected in (("model.ended", "model_call_id", models), ("tool.ended", "invocation_id", tools)):
        assert [(r[key], r["elapsed_ms"]) for r in current if r["event"] == event] == [
            (s.step_id, s.duration_ms) for s in expected]
    assert [r["elapsed_ms"] for r in current if r["event"] == "run.ended"] == [summary.duration_ms]


def test_oversized_history_is_summarized_in_order_within_budget():
    requests = []
    history = "HEAD-" + "甲" * 9000 + "-MIDDLE-" + "乙" * 9000 + "-TAIL"

    async def respond(request):
        body = json.loads(request.content)
        requests.append(body)
        if is_summary(body):
            await asyncio.sleep(0.04)
            return summary_response(f"summary-{len(requests)}", usage={"prompt_tokens": 51, "completion_tokens": 8})
        return model_stream({"content": history if len(requests) == 1 else "ok"}, "stop")

    with with_model(respond, **SMALL) as client:
        first = ask(client, "earlier")
        follow = ask(client, "follow-up", session_id=first["session_id"])
        assert follow["status"] == "completed"
        summary, steps = run_metrics(client, follow["run_id"])
        assert client.get(f"/api/runs/{first['run_id']}").json()["answer"] == history
    summaries = requests[1:-1]
    assert len(summaries) >= 2 and all(is_summary(body) for body in summaries)
    compression, = [s for s in steps if s.kind == "compression"]
    models = [s for s in steps if s.kind == "model"]
    assert summary.model_calls == len(models) == len(requests) - 1
    assert (summary.input_tokens, summary.output_tokens, summary.usage_state) == (
        51 * len(summaries), 8 * len(summaries), "partial")
    assert compression.status == "success" and compression.duration_ms >= 30 * len(summaries)
    assert compression.input_tokens is compression.output_tokens is None
    assert models[-1].parent_step_id is None
    for model in models[:-1]:
        assert model.resources["purpose"] == "summary"
        assert model.resources["prompt_sources"] == {"compression": summary.template_version}
        assert model.parent_step_id == compression.step_id
        assert 30 <= model.first_response_ms <= model.duration_ms <= compression.duration_ms
        assert (model.input_tokens, model.output_tokens) == (51, 8)
    assert all(request_size(body) <= 28000 for body in requests)
    assert all("follow-up" not in str(body) and "**MUST**" in str(body["messages"][-1]) for body in summaries)
    assert "summary-2" in str(summaries[1])
    assistant_text = "".join(part["text"] for body in requests[1:] for msg in body["messages"]
                             if msg["role"] == "assistant" for part in msg["content"])
    assert assistant_text == history


@pytest.mark.parametrize("keep_recent", [True, False])
def test_recent_target_preserves_newer_correction_and_only_current_business_data(keep_recent):
    requests = []
    updating = []

    def bind(run):
        if run.input.startswith("confirm"):
            run.update_prompt(requirements="only-this-prompt", data={"scope": "only-this-datum"})
            updating.append(run)
        return RunHooks()

    def respond(request):
        body = json.loads(request.content)
        requests.append(body)
        if is_summary(body):
            # The main prompt was assembled before this nested call. Changes apply on the next assembly.
            updating[0].update_prompt(requirements="late-requirement")
            return summary_response("早期范围 M1 M2，待核温度" if keep_recent else "改为只看 M1，待核温度")
        answer = {1: "待核温度" + "a" * 13000, 2: "recent-marker" + "b" * 2100}.get(len(requests), "ok")
        return model_stream({"content": answer}, "stop")

    agent = application.agent.model_copy(deep=True)
    agent.chat_config.context_config.reserve_ratio = 0.1 if keep_recent else 0.01
    with with_model(respond, business=replace(application, agent=agent, bind=bind), **SMALL) as client:
        sid = ask(client, "分析 M1 M2，温度待查")["session_id"]
        assert ask(client, "改为只看 M1", session_id=sid)["status"] == "completed"
        question = "confirm" + "z" * 3000
        run = ask(client, question, session_id=sid)
        assert run["status"] == "completed"
        _, steps = run_metrics(client, run["run_id"])
        assert [s.resources["prompt_revision"] for s in steps if s.kind == "model"] == [0, 1]
        assert ask(client, "然后呢", session_id=sid)["status"] == "completed"
    _, _, summary, current, following = requests
    assert is_summary(summary) and "最新有效" in str(summary)
    assert "分析 M1 M2" in str(summary) and question not in str(summary)
    assert ("recent-marker" in str(summary)) != keep_recent
    if not keep_recent:
        assert str(summary).index("分析 M1 M2") < str(summary).index("改为只看 M1")
    for body in (current, following):
        assert ("recent-marker" in str(body)) == keep_recent
        assert "改为只看 M1" in str(body)
        assert "待核温度" in str(body)
        assert [m["role"] for m in body["messages"] if question in str(m)] == ["user"]
    for marker in ("only-this-prompt", "only-this-datum"):
        assert str(current).count(marker) == 1
        assert marker not in str(summary) and marker not in str(following)


def test_summary_then_structured_correction_stays_private_and_uses_own_ids():
    requests, endpoints = [], set()

    def respond(request):
        body = json.loads(request.content)
        endpoints.add((request.url, request.headers["authorization"], body["model"]))
        requests.append(body)
        if len(requests) == 1:
            return model_stream({"content": "prior" + "x" * 17500}, "stop")
        if is_summary(body):
            return summary_response(usage={"prompt_tokens": 2, "completion_tokens": 3})
        value = {"device_id": "D-final"} if len(requests) == 4 else {"wrong": "bad-draft"}
        call = structured_call(value, "fixed" if len(requests) == 4 else "same-id")
        return model_stream({"role": "assistant", "tool_calls": [call]}, "tool_calls",
                            usage={"prompt_tokens": len(requests), "completion_tokens": 5})

    business = replace(application, output_types=(DEVICE,), generation_defaults={"temperature": 0.5})
    with with_model(respond, business=business, **SMALL) as client:
        sid = ask(client, "earlier")["session_id"]
        path = f"/api/sessions/{sid}"
        cursor = client.get(path).json()["cursor"]
        with ThreadPoolExecutor(1) as pool:
            opened = Event()
            live = pool.submit(replay, client, sid, after=cursor, opened=opened, live=True)
            assert opened.wait(5)
            run = ask(client, "status?", output_type="device_status", session_id=sid)
            assert run["status"] == "completed"
            frames = live.result()
        assert frames[0]["type"] == "stream.ready"
        again = replay(client, sid, after=cursor)
        assert [e["type"] for e in frames[1:]] == [e["type"] for e in again]
        assert frames[-1]["status"] == "completed"
        assert not any(item["type"].startswith("tool.") for item in frames)
        for private in ("D-final", "bad-draft", "generate_structured_output", "GenerateStructuredOutput"):
            assert private not in str((frames, again))
        assert run["structured_output"] == {"device_id": "D-final", "alarm_count": 0}
        assert client.get(path).json()["runs"][-1] == run
        usage, steps = run_metrics(client, run["run_id"])
        models = [s for s in steps if s.kind == "model"]
        assert usage.model_calls == len(models) == len(requests) - 1 == 3
        assert (usage.input_tokens, usage.output_tokens, usage.usage_state) == (9, 13, "complete")
        assert [(s.resources["purpose"], s.input_tokens, s.output_tokens) for s in models] == [
            ("summary", 2, 3), ("structured", 3, 5), ("structured_correction", 4, 5)]
        # SDK preflight rejects the first draft. Only the correction reaches the native tool.
        output, = [s for s in steps if s.kind == "structured_output"]
        assert output.status == "success" and output.parent_step_id == models[2].step_id
    first, summary, draft, corrected = requests
    assert len(endpoints) == 1
    assert is_summary(summary) and "GenerateStructuredOutput" not in str(summary)
    assert "temperature" not in summary and "**MUST**" in str(summary["messages"][-1])
    assert all(body["temperature"] == 0.5 for body in (first, draft, corrected))
    assert "same-id" in str(corrected["messages"]) and "bad-draft" in str(corrected["messages"])
    assert all(request_size(body) <= 28000 for body in requests)


@pytest.mark.parametrize("reject_summary", [False, True])
def test_parallel_tool_results_and_updated_prompt_trigger_recheck_after_narrowing(reject_summary):
    requests, calls = [], []

    @tool_policy(ReadOnly())
    def lookup() -> dict:
        """Get the selected record."""
        calls.append("lookup")
        return {"rows": [1, 2], "private": "not-visible"}

    @tool_policy(ReadOnly())
    def legacy() -> str:
        """Get an old report."""
        calls.append("legacy")
        return "report" * 80 + "unseen-tail"

    @tool_policy(ReadOnly())
    def hidden() -> str:
        """Unselected tool."""
        raise AssertionError

    hidden.__doc__ = "hidden-tool" * 3000

    def bind(run):
        class Narrow(MiddlewareBase):
            async def on_model_call(self, agent, input_kwargs, next_handler):
                if calls and input_kwargs["messages"][-1].has_content_blocks("tool_result"):
                    run.update_prompt(requirements="new-requirement" + "x" * 18000)
                return await next_handler(tool_choice=ToolChoice(mode="auto", tools=["lookup", "legacy"]))

        return RunHooks(middlewares=(Narrow(),))

    @find_first("lookup", "legacy", before=(2,))
    def respond(request):
        body = json.loads(request.content)
        requests.append(body)
        if is_summary(body):
            if reject_summary:
                return httpx.Response(400, json={"error": {"message": "rejected"}})
            return summary_response()
        if len(requests) == 1:
            return model_stream({"content": "old-context" + "o" * 10500}, "stop")
        if len(requests) == 2:
            tools = [{"index": i, "id": name, "type": "function", "function": {"name": name, "arguments": "{}"}}
                     for i, name in enumerate(("lookup", "legacy"))]
            return model_stream({"role": "assistant", "content": "before-tools", "tool_calls": tools}, "tool_calls")
        return model_stream({"content": "ok"}, "stop")

    agent = application.agent.model_copy(deep=True)
    agent.chat_config.context_config.tool_result_limit = 50
    business = replace(application, agent=agent, bind=bind, local_tools=(lookup, legacy, hidden),
                       tool_results={lookup: ToolResultRule(model=lambda run, raw: {"rows": raw["rows"]})})
    with with_model(respond, business=business, **SMALL) as client:
        sid = ask(client, "previous")["session_id"]
        run = ask(client, "inspect", session_id=sid)
        if reject_summary:
            assert len(requests) == 3 and is_summary(requests[-1])
            assert run["status"] == "failed" and "拒绝" in run["error"]
            assert sorted(calls) == ["legacy", "lookup"]
            return
        assert run["status"] == "completed"
        assert run["answer"] == "before-toolsok"
    _, before, summary, final = requests
    assert "hidden-tool" not in str(requests)
    assert "new-requirement" not in str((before, summary))
    assert "old-context" in str(summary) and "old-context" not in str(final)
    assert str(final).count("new-requirement") == 1
    assert sorted(calls) == ["legacy", "lookup"]
    assert all(request_size(body) <= 28000 for body in requests)
    results = {m["tool_call_id"]: m["content"] for m in final["messages"] if m["role"] == "tool"}
    assert json.loads(results["lookup"]) == {"rows": [1, 2]}
    assert "unseen-tail" not in str(final) and "not-visible" not in str(final)
    assert "TRUNCATED" in results["legacy"] and "refer to the file" not in results["legacy"]


@pytest.mark.parametrize(("window", "reserve", "ratio", "expected"), [
    ("8000", "1000", "0.6", True),
    ("9000", "1000", "0.6", False),
    ("8000", "100", "0.6", False),
    ("8000", "1000", "0.8", False),
])
def test_same_history_uses_configured_input_budget(window, reserve, ratio, expected):
    requests = []

    def respond(request):
        body = json.loads(request.content)
        requests.append(body)
        if is_summary(body):
            return summary_response()
        return model_stream({"content": "x" * 16500 if len(requests) == 1 else "ok"}, "stop")

    with with_model(respond, MODEL_CONTEXT_WINDOW=window, MODEL_OUTPUT_RESERVE=reserve,
                    MODEL_COMPRESSION_TRIGGER_RATIO=ratio) as client:
        sid = ask(client, "first")["session_id"]
        assert ask(client, "again", session_id=sid)["status"] == "completed"
    assert sum(map(is_summary, requests)) == int(expected)
    assert all(not {"max_tokens", "max_completion_tokens"} & body.keys() for body in requests)
