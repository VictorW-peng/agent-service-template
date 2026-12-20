"""Complete request budgeting after compression and reversible offload."""
import json
from dataclasses import replace

from app.bootstrap import application
from app.extensions import ToolResultRule
from support.runs import model_stream, with_model
from .test_context_readback import directory_entries, invoke, tool_result
from .test_context_window import ask, is_summary, request_size, summary_response


def test_summary_without_net_savings_keeps_the_original_request():
    requests = []
    original = "A" * 1062
    question = "B" * 5050

    def respond(request):
        body = json.loads(request.content)
        requests.append(body)
        if is_summary(body):
            return summary_response("s" * 130)
        return model_stream({"content": original if len(requests) == 1 else "ok"}, "stop")

    with with_model(respond, MODEL_CONTEXT_WINDOW="2500", MODEL_OUTPUT_RESERVE="500",
                    MODEL_COMPRESSION_TRIGGER_RATIO="0.8") as client:
        sid = ask(client, "first")["session_id"]
        run = ask(client, question, session_id=sid)
        assert run["status"] == "completed", run["error"]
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

    def lookup():
        """Measure."""
        calls.append(1)
        return "new-result" + "x" * 21000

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


def test_parallel_call_keeps_small_results_and_identifies_large_result():
    requests, calls = [], []

    def lookup(n: int):
        """Look up one value."""
        calls.append(n)
        return str(n) * (2410 if n == 1 else 26)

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
    with with_model(respond, business=business, MODEL_CONTEXT_WINDOW="1250", MODEL_OUTPUT_RESERVE="500") as client:
        run = ask(client, "inspect")
        assert run["status"] == "completed", run["error"]
    entry, = directory_entries(requests[1])
    results = {m["tool_call_id"]: m["content"] for m in requests[1]["messages"] if m["role"] == "tool"}
    assert entry["ref"] in results["call-0"] and entry["total"] == 2410
    assert results["call-1"] == "2" * 26 and results["call-2"] == "3" * 26
    assert sorted(calls) == [1, 2, 3]
    assert tool_result(requests[-1]).get("data") == "11111", (request_size(requests[-1]), tool_result(requests[-1]))
    assert all(request_size(body) <= 3000 for body in requests)
