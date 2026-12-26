"""Exercise private reasoning and the public stream through the HTTP boundary."""
import json

import pytest

from support.runs import model_stream, replay, streamed_reply, wait_run, with_model


def ask(client, **values):
    response = client.post("/api/runs", json={"input": "hello", **values})
    assert response.status_code == 202, response.text
    return wait_run(client, response.json()["run_id"])


@pytest.mark.parametrize("field", ["reasoning_content", "reasoning"])
def test_private_history_does_not_force_compression(field):
    requests = []

    def respond(request):
        requests.append(json.loads(request.content))
        if len(requests) == 1:
            return streamed_reply({field: "private" * 9000}, {"content": "delivered"})
        return model_stream({"content": "ok"}, "stop")

    with with_model(respond, MODEL_CONTEXT_WINDOW="6000", MODEL_OUTPUT_RESERVE="1000") as client:
        first = ask(client)
        assert first["status"] == "completed"
        assert "private" not in str((first, replay(client, first["session_id"])))
        second = ask(client, session_id=first["session_id"])
        assert second["status"] == "completed"
        assert len(requests) == 2
        assert "delivered" in str(requests[-1]) and "privateprivate" not in str(requests[-1])


@pytest.mark.parametrize("name", ["thinking", "enable_thinking"])
def test_per_run_option_and_retry(name):
    sent = []

    def respond(request):
        sent.append(json.loads(request.content).get("chat_template_kwargs"))
        return model_stream({"content": "ok"}, "stop")

    with with_model(respond, MODEL_THINKING_PARAM="chat_template_kwargs." + name,
                    MODEL_GENERATION_PARAMS=json.dumps({"chat_template_kwargs": {name: True}})) as client:
        control = client.get("/api/app").json()["thinking_control"]
        assert control == {"supported": True, "default_enabled": True}
        first = ask(client, thinking_enabled=False)
        path = "/api/runs/" + first["run_id"] + "/retry"
        for bad in [None, "true", 0, {}, []]:
            assert client.post("/api/runs", json={"input": "hi", "thinking_enabled": bad}).status_code == 422
            assert client.post(path, json={"thinking_enabled": bad}).status_code == 422
        for bad in ["input", "context", "output_type", "chat_template_kwargs"]:
            assert client.post(path, json={bad: "replace"}).status_code == 422
        for kwargs in [{"json": {"thinking_enabled": True}}, {}, {"json": {"thinking_enabled": False}}]:
            result = client.post(path, **kwargs)
            assert result.status_code == 202
            assert wait_run(client, result.json()["run_id"])["input"] == "hello"
        ask(client)
        assert sent == [{name: value} for value in (False, True, True, False, True)]


def test_unsupported_control_rejected_before_admission():
    with with_model(None) as client:
        assert client.get("/api/app").json()["thinking_control"] == {"supported": False, "default_enabled": None}
        assert client.post("/api/runs", json={"input": "hi", "thinking_enabled": False}).status_code == 422


@pytest.mark.parametrize("params", [{"thinking": 0}, {"thinking": True, "enable_thinking": False}, {"other": 3}])
def test_strict_template_parameter(params):
    with pytest.raises(ValueError, match="MODEL_GENERATION_PARAMS.chat_template_kwargs"):
        with with_model(None, MODEL_THINKING_PARAM="chat_template_kwargs.thinking",
                        MODEL_GENERATION_PARAMS=json.dumps({"chat_template_kwargs": params})):
            pytest.fail("accepted invalid deployment")


def test_interleaved_steps_recover_order_and_hide_text():
    def respond(request):
        return streamed_reply({"reasoning_content": "", "reasoning": "private-A"}, {"content": "one"},
                              {"reasoning": "private-B"}, {"content": "two"})

    with with_model(respond) as client:
        run = ask(client)
        events = replay(client, run["session_id"])
        assert run["answer"] == "onetwo"
        assert "private-" not in str((run, events))
        assert [(b["block_index"], b["status"], b["text"]) for b in run["thinking"]] == [
            (0, "finished", ""), (1, "finished", "")]
        assert [b["start_seq"] for b in run["thinking"]] == [
            i for i, e in enumerate(events, 1) if e["type"] == "thinking.started"]
        assert client.get("/api/sessions/" + run["session_id"]).json()["runs"] == [run]


def test_control_does_not_override_history_compression():
    from .test_context_window import SMALL, is_summary, summary_response

    requests = []

    def respond(request):
        body = json.loads(request.content)
        requests.append(body)
        if is_summary(body):
            return summary_response()
        return model_stream({"content": "x" * 17000 if len(requests) == 1 else "ok"}, "stop")

    with with_model(respond, MODEL_THINKING_PARAM="chat_template_kwargs.thinking", **SMALL) as client:
        first = ask(client, thinking_enabled=False)
        second = ask(client, thinking_enabled=True, session_id=first["session_id"])
        assert second["status"] == "completed"
        assert [r.get("chat_template_kwargs") for r in requests] == [{"thinking": False}, None, {"thinking": True}]
        assert is_summary(requests[1])


def test_concurrent_choices_continue_across_tools():
    import asyncio
    from dataclasses import replace
    from app.bootstrap import application
    from support.runs import find_response, read_marker

    requests = {"mode-a": [], "mode-b": []}
    both = asyncio.Event()

    async def respond(request):
        body = json.loads(request.content)
        key = next(k for k in requests if k in str(body["messages"]))
        calls = requests[key]
        calls.append(body["chat_template_kwargs"]["thinking"])
        if len(calls) == 1:
            if all(requests.values()):
                both.set()
            await asyncio.wait_for(both.wait(), 5)
            return find_response("read_marker")
        if len(calls) == 2:
            call = {"index": 0, "id": "id", "type": "function",
                    "function": {"name": "read_marker", "arguments": "{}"}}
            return model_stream({"reasoning": "private", "tool_calls": [call]}, "tool_calls")
        return model_stream({"content": "ok"}, "stop")

    business = replace(application, local_tools=(read_marker,))
    with with_model(respond, business=business, MODEL_THINKING_PARAM="chat_template_kwargs.thinking") as client:
        runs = [client.post("/api/runs", json={"input": k, "thinking_enabled": k == "mode-a"}).json()
                for k in requests]
        for ids in runs:
            run = wait_run(client, ids["run_id"])
            assert run["status"] == "completed"
            assert run["tools"][0]["name"] == "read_marker"
            assert run["thinking"][0]["start_seq"] < run["tools"][0]["start_seq"]
            assert "private" not in str(run)
        assert requests == {"mode-a": [True] * 3, "mode-b": [False] * 3}


def test_conflicting_fields_are_never_delivered():
    def respond(request):
        return model_stream({"reasoning_content": "private1", "reasoning": "private2"}, "stop")

    with with_model(respond) as client:
        run = ask(client)
        assert run["status"] == "failed"
        assert "private" not in str((run, replay(client, run["session_id"])))
