"""Complete request budgeting after compression and reversible offload."""
import json
from dataclasses import replace
from tempfile import TemporaryDirectory

import pytest

from app.bootstrap import application
from app.extensions import ReadOnly, ToolResultRule, tool_policy
from support.runs import find_first, model_stream, run_metrics, with_model
from .test_context_readback import directory_entries, invoke, tool_result
from .test_context_window import ask, is_summary, request_size, summary_response
from support.prompts import install_small_prompt_bundle


@pytest.fixture(autouse=True)
def small_prompt(monkeypatch, tmp_path):
    install_small_prompt_bundle(monkeypatch, tmp_path)


def test_summary_without_net_savings_keeps_the_original_request():
    requests = []
    original = "A" * 1062
    question = "B" * 5050

    def respond(request):
        body = json.loads(request.content)
        requests.append(body)
        if is_summary(body):
            return summary_response("s" * 130, usage={"prompt_tokens": 31, "completion_tokens": 6})
        return model_stream({"content": original if len(requests) == 1 else "ok"}, "stop")

    with with_model(respond, MODEL_CONTEXT_WINDOW="2500", MODEL_OUTPUT_RESERVE="500",
                    MODEL_COMPRESSION_TRIGGER_RATIO="0.8") as client:
        sid = ask(client, "first")["session_id"]
        run = ask(client, question, session_id=sid)
        assert run["status"] == "completed", run["error"]
        summary, steps = run_metrics(client, run["run_id"])
    compression, = [s for s in steps if s.kind == "compression"]
    assert compression.status == "discarded"
    assert summary.model_calls == len(requests) - 1
    assert (summary.input_tokens, summary.output_tokens) == (31, 6)
    assert any(map(is_summary, requests))
    assert original in str(requests[-1]) and str(requests[-1]).count(question) == 1
    assert "read_context" not in str(requests[-1])
    assert all(request_size(body) <= 8000 for body in requests)


def test_previous_answer_readable_when_summary_overhead_exceeds_window(tmp_path):
    requests = []
    original = "old-text" + "x" * 4100

    def respond(request):
        body = json.loads(request.content)
        requests.append(body)
        if len(requests) == 1:
            return model_stream({"content": original}, "stop")
        if len(requests) == 2:
            ref = directory_entries(body)[0]["ref"]
            return invoke("read_context", ref=ref, start=0, count=8)
        return model_stream({"content": "ok"}, "stop")

    options = dict(default_storage=True, AGENT_WORKSPACE_DIR=str(tmp_path))
    with with_model(respond, **options) as client:
        sid = ask(client, "first")["session_id"]
    with with_model(respond, **options, MODEL_CONTEXT_WINDOW="1300", MODEL_OUTPUT_RESERVE="500") as client:
        run = ask(client, "next", session_id=sid)
        assert run["status"] == "completed", run["error"]
    assert not any(map(is_summary, requests))
    assert tool_result(requests[-1])["data"] == "old-text"
    assert all(request_size(body) <= 3200 for body in requests[1:])


def test_bad_summary_can_still_offload_a_new_observation():
    requests, calls = [], []
    old = "old-evidence" + "y" * 3000

    @tool_policy(ReadOnly())
    def lookup():
        """Measure."""
        calls.append(1)
        return "new-result" + "x" * 21000

    @find_first("lookup", before=(2,))
    def respond(request):
        body = json.loads(request.content)
        requests.append(body)
        if is_summary(body):
            return model_stream({"content": "not a summary"}, "stop")
        if len(requests) == 1:
            return model_stream({"content": old}, "stop")
        if not calls:
            return invoke("lookup")
        return model_stream({"content": "ok"}, "stop")

    agent = application.agent.model_copy(deep=True)
    agent.chat_config.context_config.tool_result_limit = 8000
    business = replace(application, agent=agent, local_tools=(lookup,),
                       tool_results={lookup: ToolResultRule(model=lambda run, raw: raw)})
    with with_model(respond, business=business, MODEL_CONTEXT_WINDOW="7000", MODEL_OUTPUT_RESERVE="1000") as client:
        sid = ask(client, "first")["session_id"]
        run = ask(client, "inspect", session_id=sid)
        assert run["status"] == "completed", run["error"]
    assert calls == [1] and any(map(is_summary, requests))
    assert old in str(requests[-1]) and directory_entries(requests[-1])[0]["total"] == 21010
    assert all(request_size(body) <= 24000 for body in requests)


@pytest.mark.parametrize("lengths", [(2410, 26, 26), (600, 600, 600)])
def test_parallel_results_remain_identifiable_under_a_shared_budget(lengths):
    requests, calls = [], []

    @tool_policy(ReadOnly())
    def lookup(n: int):
        """Look up one value."""
        calls.append(n)
        return str(n) * lengths[n-1]

    @find_first("lookup")
    def respond(request):
        body = json.loads(request.content)
        requests.append(body)
        if len(requests) == 1:
            batch = [dict(index=i, id=f"call-{i}", type="function",
                          function=dict(name="lookup", arguments=json.dumps({"n": i+1}))) for i in range(3)]
            return model_stream({"role": "assistant", "tool_calls": batch}, "tool_calls")
        if len(requests) == 2:
            return invoke("read_context", ref=directory_entries(body)[0]["ref"], start=0, count=5)
        return model_stream({"content": "ok"}, "stop")

    business = replace(application, local_tools=(lookup,), tool_results={lookup: ToolResultRule(model=lambda run, raw: raw)})
    with with_model(respond, business=business, MODEL_CONTEXT_WINDOW="1590", MODEL_OUTPUT_RESERVE="500") as client:
        run = ask(client, "inspect")
        assert run["status"] == "completed", run["error"]
    entries = directory_entries(requests[1])
    results = {m["tool_call_id"]: m["content"] for m in requests[1]["messages"] if m["role"] == "tool"}
    for i, length in enumerate(lengths):
        content = results[f"call-{i}"]
        if length == 26 or "已卸载" not in content:
            assert content == str(i+1) * length
        else:
            assert len(content.split()[1]) == 32
    entry = entries[0]
    index, = [i for i in range(3) if entry["ref"] in results[f"call-{i}"]]
    assert entry["total"] == lengths[index]
    assert sorted(calls) == [1, 2, 3]
    assert tool_result(requests[-1]).get("data") == str(index+1) * 5, (request_size(requests[-1]), tool_result(requests[-1]))
    assert all(request_size(body) <= 4360 for body in requests)


def test_delivered_answer_after_reading_can_move_without_the_skill_copy(tmp_path):
    from .test_local_skills import enable, package

    package(tmp_path / "skills", "method", body="internal-guide")
    enable(tmp_path / "skills", "method")
    requests = []

    @find_first(skills=("method",))
    def respond(request):
        body = json.loads(request.content)
        requests.append(body)
        if len(requests) == 1:
            return invoke("Skill", skill="method")
        if len(requests) == 2:
            return model_stream({"content": "analysis" + "x" * 4100}, "stop")
        if len(requests) == 3:
            entry, = directory_entries(body)
            return invoke("read_context", ref=entry["ref"], start=0, count=8)
        return model_stream({"content": "ok"}, "stop")

    # AgentScope's nested skill staging paths can exceed Windows limits under xdist's tmp_path.
    with TemporaryDirectory() as workspace:
        options = dict(default_storage=True, AGENT_WORKSPACE_DIR=workspace)
        with with_model(respond, **options, AGENT_SKILLS_DIR=str(tmp_path / "skills")) as client:
            first = ask(client, "inspect")
            assert first["status"] == "completed", first["error"]
        with with_model(respond, **options, MODEL_CONTEXT_WINDOW="1300", MODEL_OUTPUT_RESERVE="500") as client:
            follow = ask(client, "again", session_id=first["session_id"])
            assert follow["status"] == "completed", follow["error"]
    assert "internal-guide" in str(requests[1]) and "internal-guide" not in str(requests[2:])
    assert tool_result(requests[3])["data"] == "analysis"
