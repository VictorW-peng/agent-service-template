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


def test_preference_survives_login_rotation_but_never_crosses_users_or_agents():
    from dataclasses import replace
    from app.bootstrap import application
    from app.extensions import Login, Principal, AccessPolicy
    from support.access import TestAccess

    async def login(request):
        return Login(principal=Principal(user_id=request.headers["user"]), session_ref=request.headers["session"])

    business = replace(application, access=AccessPolicy(resolve=login, decide=TestAccess().decide))

    def info(user, session, agent):
        with with_model(None, AGENT_AUTH_MODE="required", AGENT_ID=agent, business=business,
                        MODEL_THINKING_PARAM="chat_template_kwargs.thinking") as client:
            return client.get("/api/app", headers={"user": user, "session": session}).json()

    first = info("alice", "old", "a")
    fresh = info("alice", "next", "a")
    assert first["viewer_key"] != fresh["viewer_key"]
    key = first["thinking_preference_key"]
    assert key == fresh["thinking_preference_key"]
    assert key != info("bob", "next", "a")["thinking_preference_key"]
    assert key != info("alice", "next", "b")["thinking_preference_key"]


def test_tool_chain_memory_cannot_see_private_reasoning():
    from dataclasses import replace
    from app.bootstrap import application
    from support.runs import find_response, read_marker
    from .test_memory import RecordingMemory

    memory = RecordingMemory()
    requests = []

    def respond(request):
        requests.append(json.loads(request.content))
        if len(requests) == 1:
            return find_response("read_marker")
        if len(requests) == 2:
            call = {"index": 0, "id": "id", "type": "function",
                    "function": {"name": "read_marker", "arguments": "{}"}}
            return streamed_reply({"reasoning_content": "private-chain-marker"}, {"tool_calls": [call]},
                                  finish="tool_calls")
        return model_stream({"content": "ok"}, "stop")

    with with_model(respond, business=replace(application, memory=memory, local_tools=(read_marker,))) as client:
        run = ask(client)
        assert run["status"] == "completed" and len(memory.records) == 6
        assert "private-chain-marker" not in str((memory.records, requests, run))


@pytest.mark.parametrize("legacy_summary", [False, True])
def test_restart_masks_legacy_replay_and_filters_checkpoints(tmp_path, legacy_summary):
    from agentscope.message import ThinkingBlock
    from sqlalchemy import select, update
    from app.framework.db.schema import events, runs

    requests = []
    options = dict(default_storage=True, AGENT_WORKSPACE_DIR=str(tmp_path),
                   MODEL_CONTEXT_WINDOW="6000", MODEL_OUTPUT_RESERVE="1000")

    def respond(request):
        requests.append(json.loads(request.content))
        return streamed_reply({"reasoning": "private-new"}, {"content": "delivered"})

    with with_model(respond, **options) as client:
        first = ask(client)
        sid = first["session_id"]
        block = first["thinking"][0]
        identity = dict(reply_id=block["reply_id"], block_index=0)

        async def inject_legacy():
            async with client.app.state.runs.store.engine.begin() as conn:
                state = (await conn.execute(select(runs.c.success_state))).scalar_one()
                assert state.pop("reasoning_filtered") and "private-new" not in str(state)
                assert "private-new" not in str((await conn.execute(select(events.c.payload))).all())
                message = next(m for m in state["sdk"]["context"] if m["role"] == "assistant")
                old = ThinkingBlock(thinking="private-old" * 9000)
                message["content"].insert(0, old.model_dump(mode="json"))
                if legacy_summary:
                    state["sdk"]["summary"] = "private-derived"
                    state["refs"] = {"old": "private-ref"}
                await conn.execute(update(runs).values(success_state=state))
                await conn.execute(update(events).where(events.c.event_type == "thinking.finished").values(
                    event_type="thinking.delta", payload={**identity, "text": "private-old"}))

        client.portal.call(inject_legacy)

    with with_model(respond, **options) as client:
        snapshot = client.get("/api/sessions/" + sid).json()
        detail = client.get("/api/runs/" + first["run_id"]).json()
        assert snapshot["runs"] == [detail]
        assert detail["thinking"] == [{**identity, "text": "", "status": "interrupted",
                                       "start_seq": block["start_seq"]}]
        for live in (False, True):
            cursors = []
            seq = block["start_seq"]
            frames = replay(client, sid, live=live, after=f"{sid}:{seq}", cursors=cursors)
            assert cursors == [f"{sid}:{n}" for n in range(seq + 1, seq + 4)]
            frame = next(e for e in frames if e["type"] == "thinking.delta")
            assert frame == dict(type="thinking.delta", session_id=sid, run_id=first["run_id"], **identity, text="")
            assert "private-" not in str((frames, snapshot))
        assert ask(client, session_id=sid)["status"] == "completed"
        assert len(requests) == 2 and "delivered" in str(requests[-1])
        assert "private-" not in str(requests[-1])


@pytest.mark.parametrize("name", ["thinking", "enable_thinking"])
@pytest.mark.parametrize("params", ["{}", '{"chat_template_kwargs":null}'])
def test_follow_server_omits_template(name, params):
    sent = []

    def respond(request):
        sent.append(json.loads(request.content))
        return model_stream({"reasoning": "private", "reasoning_content": "private", "content": "ok"}, "stop")

    with with_model(respond, MODEL_THINKING_PARAM="chat_template_kwargs." + name,
                    MODEL_GENERATION_PARAMS=params) as client:
        assert client.get("/api/app").json()["thinking_control"] == {"supported": True, "default_enabled": None}
        run = ask(client)
        assert run["answer"] == "ok" and len(run["thinking"]) == 1
        assert "chat_template_kwargs" not in sent[0]


def test_unknown_or_conflicting_model_declaration_fails_at_startup():
    from dataclasses import replace
    from app.bootstrap import application

    for field, business in [
        ("wrong", application),
        ("chat_template_kwargs.thinking", replace(application, generation_extensions={"chat_template_kwargs": bool})),
    ]:
        with pytest.raises(ValueError, match="MODEL_THINKING_PARAM"):
            with with_model(None, business=business, MODEL_THINKING_PARAM=field):
                pytest.fail("accepted invalid deployment")


@pytest.mark.parametrize("end, expected", [
    (None, None), ("invalid", None), ("00:00:00.000999", None), ("00:00:01.001", 1001),
    ("00:00:01.800", 1800), ("00:00:01Z", None), ("00:00:00", None),
])
def test_only_positive_comparable_durations_in_whole_milliseconds(end, expected):
    from app.framework.agentscope.events import thinking_duration_ms

    start = "2026-12-26T00:00:00"
    finish = "2026-12-26T" + end if end else None
    assert thinking_duration_ms(start, finish) == expected
    assert thinking_duration_ms(finish, start) is None


@pytest.mark.parametrize("gateway", ["discard", "override", 400, 422])
def test_gateway_cannot_trigger_parameter_removal_or_automatic_fallback(gateway):
    import httpx2 as httpx

    sent = []

    def respond(request):
        option = json.loads(request.content)["chat_template_kwargs"]
        sent.append(option.copy())
        if isinstance(gateway, int):
            return httpx.Response(gateway, json={"error": {"message": "rejected"}})
        if gateway == "discard":
            option.clear()
        else:
            option["thinking"] = True
        return model_stream({"reasoning": "private", "content": "ok"}, "stop")

    with with_model(respond, MODEL_THINKING_PARAM="chat_template_kwargs.thinking") as client:
        run = ask(client, thinking_enabled=False)
        assert sent == [{"thinking": False}]
        if isinstance(gateway, int):
            assert run["status"] == "failed"
        else:
            assert run["answer"] == "ok" and run["thinking"]
            assert "private" not in str(run)


@pytest.mark.parametrize("mode", ["none", ""])
def test_fixed_mode_preserves_existing_business_parameters(mode):
    from dataclasses import replace
    from app.bootstrap import application

    requests = []

    def respond(request):
        requests.append(json.loads(request.content))
        return model_stream({"content": "ok"}, "stop")

    business = replace(application, generation_extensions={"top_k": int}, generation_defaults={"top_k": 3})
    with with_model(respond, business=business, MODEL_THINKING_PARAM=mode) as client:
        assert ask(client)["status"] == "completed"
        assert requests[0]["top_k"] == 3
        assert not {"thinking", "chat_template_kwargs", "enable_thinking"} & requests[0].keys()


@pytest.mark.parametrize("field", ["reasoning", "reasoning_content"])
def test_private_tool_context_never_reaches_debug_logs_or_subscribers(field, capsys, caplog):
    from dataclasses import replace
    from app.bootstrap import application
    from app.extensions import ToolResultRule
    from support.runs import find_response, read_marker

    sent = []

    def respond(request):
        sent.append(json.loads(request.content))
        if len(sent) == 1:
            return find_response("read_marker")
        if len(sent) == 2:
            call = {"index": 0, "id": "id", "type": "function",
                    "function": {"name": "read_marker", "arguments": "{"}}
            tail = {"index": 0, "function": {"arguments": "}"}}
            return streamed_reply({field: "private-call", "tool_calls": [call]},
                                  {"tool_calls": [tail]}, finish="tool_calls")
        assert "private-result" in str(sent[-1])
        return streamed_reply({field: "private-result"}, {"content": "ok"})

    rule = ToolResultRule(model=lambda run, raw: "private-result")
    business = replace(application, local_tools=(read_marker,), tool_results={read_marker: rule})
    with with_model(respond, business=business, debug_model_requests=True) as client:
        run = ask(client)
        assert run["answer"] == "ok"
        assert run["tools"][0]["output_status"] == "hidden"
        sid = run["session_id"]
        snapshot = client.get("/api/sessions/" + sid).json()
        for live in (False, True):
            frames = replay(client, sid, live=live)
            assert "private-" not in str((frames, snapshot, run))
            assert all(f["type"] != "thinking.delta" for f in frames)
    output = capsys.readouterr()
    assert "private-" not in str((output, caplog.text))
    assert '"messages"' not in output.out and '"sequence"' in output.out


def test_private_length_does_not_change_sdk_hint_or_request_budget(monkeypatch):
    from agentscope.message import AssistantMsg, TextBlock, ThinkingBlock
    from app.framework.agentscope.model import EnvironmentModel
    from support.runs import run_metrics

    original = EnvironmentModel.request_tokens
    measurements = []

    async def measure(model, messages, tools, choice):
        if not measurements:
            for length in (1, 50000):
                reply = AssistantMsg("assistant", [ThinkingBlock(thinking="x" * length), TextBlock(text="result")])
                hint = await model.count_tokens([reply], [])
                estimate = await original(model, [reply], [], None)
                measurements.append((hint, estimate))
                assert len(reply.content) == 2
        return await original(model, messages, tools, choice)

    monkeypatch.setattr(EnvironmentModel, "request_tokens", measure)

    def respond(request):
        return model_stream({"reasoning": "private", "content": "ok"}, "stop",
                            usage={"prompt_tokens": 12, "completion_tokens": 321, "total_tokens": 333})

    with with_model(respond) as client:
        run = ask(client)
        assert run["status"] == "completed"
        assert run_metrics(client, run["run_id"])[0].output_tokens == 321
    assert len(measurements) == 2 and measurements[0] == measurements[1]
    hint, estimate = measurements[0]
    assert estimate >= hint > 0


def test_required_protocol_field_over_window_stops_before_tool_continuation(monkeypatch):
    from dataclasses import replace
    from agentscope.formatter import OpenAIChatFormatter
    from app.bootstrap import application
    from app.extensions import ReadOnly, tool_policy
    from support.runs import find_response

    requests, calls = [], []
    original = OpenAIChatFormatter.format

    async def simulated_format(formatter, messages, *args, **kwargs):
        payload = await original(formatter, messages, *args, **kwargs)
        # Simulate a protocol requiring an additional field for this tool chain.
        for item in payload:
            if any(call["function"]["name"] == "lookup" for call in item.get("tool_calls", [])):
                item["reasoning_content"] = "synthetic" * 6000
        return payload

    monkeypatch.setattr(OpenAIChatFormatter, "format", simulated_format)

    @tool_policy(ReadOnly())
    def lookup() -> str:
        """Read the current value."""
        calls.append(1)
        return "ok"

    def respond(request):
        requests.append(json.loads(request.content))
        if len(requests) == 1:
            return find_response("lookup")
        call = {"index": 0, "id": "id", "type": "function", "function": {"name": "lookup", "arguments": "{}"}}
        return model_stream({"tool_calls": [call]}, "tool_calls")

    with with_model(respond, business=replace(application, local_tools=(lookup,)),
                    MODEL_CONTEXT_WINDOW="6000", MODEL_OUTPUT_RESERVE="1000") as client:
        run = ask(client)
        assert run["status"] == "failed" and "模型窗口" in run["error"]
        assert calls == [1] and len(requests) == 2
        assert "synthetic" not in str((run, requests))


def test_unverified_route_with_split_reasoning_in_content_is_ineligible():
    # A synthetic route probe. An intact, non-sensitive canary in the answer
    # disqualifies the deployment, even when the gateway returned HTTP 200.
    def respond(request):
        return streamed_reply({"content": "<thi"}, {"content": "nk>route-"},
                              {"content": "canary</think>"}, {"content": "ok"})

    with with_model(respond, MODEL_THINKING_PARAM="none") as client:
        run = ask(client)
        assert run["status"] == "completed" and not run["thinking"]
        assert "route-canary" in run["answer"]
        assert client.get("/api/app").json()["thinking_control"]["supported"] is False
