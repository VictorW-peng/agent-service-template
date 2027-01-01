"""Native delivery through real admission, SDK, SQL projection and SSE replay."""
import json

import pytest

from support.runs import replay, streamed_reply, wait_run, with_model
from .test_thinking import ask

ROUTE = {"MODEL_THINKING_PARAM": "chat_template_kwargs.enable_thinking"}


def test_thinking_grant_expires_on_next_call_or_settlement():
    from app.framework.runtime.run_access import BoundAccess

    access = BoundAccess(None, "session", "run", None)
    first = access.begin_thinking("reply", b"same request")
    second = access.begin_thinking("reply", b"same request")
    assert not access.allows_thinking("reply", first)
    assert not access.allows_thinking("other", second)
    access.end_thinking(first)
    assert access.allows_thinking("reply", second)
    access.end_thinking(second)
    assert not access.allows_thinking("reply", second)
    third = access.begin_thinking("reply", b"same request")
    assert access.begin_thinking("reply", None) is None
    assert not access.allows_thinking("reply", third)


def test_request_debug_is_metadata_only(capsys):
    with with_model(lambda _: streamed_reply({"content": "ok"}), debug_model_requests=True) as client:
        assert ask(client, input="sensitive-field-96")["status"] == "completed"
    output = capsys.readouterr()
    assert "sensitive-field-96" not in str(output)
    record = next(json.loads(line) for line in output.out.splitlines() if line.startswith('{"run_id"'))
    assert record["message_count"] > 0


@pytest.mark.parametrize("change", ["system", "definition", "unchanged"])
def test_changed_prompt_or_offered_schema_blocks_native_text(monkeypatch, change):
    from copy import deepcopy
    from dataclasses import replace
    from app.bootstrap import application
    from app.framework.agentscope.context import window
    from support.runs import read_marker

    prepare = window.prepare

    async def change_after_selection(*args, **kwargs):
        messages, tools, choice = await prepare(*args, **kwargs)
        if change == "system":
            messages[0].content[0].text += " changed-fixture"
        elif change == "definition":
            tools = deepcopy(tools)
            tools[0]["function"]["description"] += " changed-fixture"
        return messages, tools, choice

    def respond(request):
        assert (b"changed-fixture" in request.content) == (change != "unchanged")
        return streamed_reply({"reasoning": "hidden-fixture"}, {"content": "ok"})

    monkeypatch.setattr(window, "prepare", change_after_selection)
    with with_model(respond, business=replace(application, local_tools=(read_marker,)), **ROUTE) as client:
        run = ask(client)
        assert run["answer"] == "ok"
        expected = "available" if change == "unchanged" else "status_only"
        assert run["thinking"][0]["body_status"] == expected
        assert ("hidden-fixture" in str(replay(client, run["session_id"]))) == (change == "unchanged")


def test_private_history_created_while_thinking_disabled(tmp_path):
    from dataclasses import replace
    from app.bootstrap import application

    private = replace(application, prompts=replace(application.prompts, public_instructions=False))
    config = dict(default_storage=True, AGENT_WORKSPACE_DIR=str(tmp_path), **ROUTE)
    with with_model(lambda _: streamed_reply({"content": "private-derived"}), business=private,
                    MODEL_GENERATION_PARAMS='{"chat_template_kwargs":{"enable_thinking":false}}', **config) as client:
        first = ask(client)

    def respond(request):
        assert b"private-derived" in request.content
        return streamed_reply({"reasoning_content": "hidden-fixture"}, {"content": "ok"})

    with with_model(respond, **config) as client:
        follow = ask(client, session_id=first["session_id"])
        assert follow["answer"] == "ok"
        assert follow["thinking"][0]["body_status"] == "status_only"
        assert "hidden-fixture" not in str(replay(client, first["session_id"]))


@pytest.mark.parametrize("control", ["thinking_enabled", "reasoning_effort", "extra_body"])
def test_server_only(control):
    requests = []

    def model(request):
        requests.append(json.loads(request.content))
        return streamed_reply({"content": "answer"})

    with with_model(model, **ROUTE) as client:
        assert "thinking_control" not in client.get("/api/app").json()
        run = ask(client)
        retry = f"/api/runs/{run['run_id']}/retry"
        for path, body in [("/api/runs", {"input": "hey"}), (retry, {})]:
            assert client.post(path, json={**body, control: True}).status_code == 422
            assert client.post(path, params={control: "1"}, json=body).status_code == 422
        again = client.post(retry).json()
        assert wait_run(client, again["run_id"])["input"] == "hello"
    assert len(requests) == 2
    assert all(r["chat_template_kwargs"] == {"enable_thinking": True} for r in requests)


@pytest.mark.parametrize("field", ["reasoning_content", "reasoning"])
def test_native_replay_and_pages(field):
    sent = []

    def model(request):
        sent.append(json.loads(request.content))
        return streamed_reply({field: "first "}, {field: " line\n"}, {"content": "bridge"},
                              {field: "second", "content": "answer"})

    with with_model(model, **ROUTE) as client:
        run = ask(client)
        assert run["answer"] == "bridgeanswer", run
        events = replay(client, run["session_id"])
        assert [e["text"] for e in events if e["type"] == "thinking.delta"] == ["first ", " line\n", "second"]
        assert [e["type"] for e in events if e["type"].startswith(("thinking.", "answer."))] == [
            "thinking.started", "thinking.delta", "thinking.delta", "thinking.finished", "answer.delta",
            "thinking.started", "thinking.delta", "thinking.finished", "answer.delta"]
        for i, block in enumerate(run["thinking"]):
            assert block["text"] == "" and block["body_status"] == "available"
            url = f"/api/runs/{run['run_id']}/thinking/{block['reply_id']}/{i}"
            res = client.get(url, params={"after": 0, "through": block["through"]})
            assert res.headers["cache-control"] == "no-store"
            assert "".join(p["text"] for p in res.json()["parts"]) == ("first  line\n", "second")[i]
        follow = ask(client, session_id=run["session_id"])
        assert follow["thinking"][0]["body_status"] == "available"
        assert len(sent) == 2 and "first " not in str(sent[1])

@pytest.mark.parametrize(("public", "legacy", "exclude"), [
    (True, False, False), (False, False, False), (True, True, False), (False, True, False),
    (False, False, True),
])
def test_scope_is_rechecked_after_tool_and_followup(public, legacy, exclude, monkeypatch):
    from dataclasses import replace
    from app.bootstrap import application
    from app.extensions import ContextPolicy, Permit
    from pydantic import BaseModel
    from support.access import TestAccess
    from support.runs import read_marker

    access = TestAccess()
    requests = []

    async def decide(login, target):
        if target.kind == "reuse":
            return Permit(public=public)
        if target.kind == "tool" and not public:
            return Permit(scope_ref="restricted")
        return await access.decide(login, target)

    def respond(request):
        requests.append(json.loads(request.content))
        if len(requests) < 3:
            discovery = len(requests) == 1
            name = "discover_capabilities" if discovery else "read_marker"
            args = {"mode": "find", "query": "read_marker"} if discovery else {}
            return streamed_reply({"tool_calls": [dict(index=0, id=name, type="function",
                function=dict(name=name, arguments=json.dumps(args)))]}, finish="tool_calls")
        return streamed_reply({"reasoning": "native-test"}, {"content": "ok"})

    business = replace(application, access=replace(access.policy, decide=decide),
                       local_tools=(read_marker,), public_thinking_tools=(read_marker,))
    if exclude:
        class Reference(BaseModel, strict=True, frozen=True, extra="forbid"):
            number: int

        async def authorize(request, context):
            async def read(target):
                return target.source != ("local", "read_marker") or target.run_id == target.origin_run_id
            return read
        business = replace(business, context=ContextPolicy(Reference, authorize))
    with with_model(respond, business=business, AGENT_AUTH_MODE="required", **ROUTE) as client:
        client.headers.update(access.headers("alice"))
        first = ask(client)
        assert first["status"] == "completed", first
        if legacy:
            from app.framework.agentscope import outline
            delivered = outline.delivered

            async def old_projection(attempt, message):
                attempt.retention.history[message.id].pop("native_projection_v1", None)
                return await delivered(attempt, message)

            monkeypatch.setattr(outline, "delivered", old_projection)
        second = ask(client, session_id=first["session_id"])
        assert len(requests) == 4
        assert first["thinking"][0]["body_status"] == ("available" if public else "status_only")
        if exclude:
            assert "sample-marker" not in str(requests[-1]) and "ok" not in [
                m.get("content") for m in requests[-1]["messages"]]
        assert second["thinking"][0]["body_status"] == ("available" if public or exclude else "status_only")
        assert ("native-test" in str(replay(client, first["session_id"], headers=access.headers("alice")))) == public
        block = first["thinking"][0]
        path = f"/api/runs/{first['run_id']}/thinking/{block['reply_id']}/0?through=1"
        assert client.get(path, headers=access.headers("bob")).status_code == 404

@pytest.mark.parametrize("days", [1, 30])
def test_expiry_deletes_content_and_keeps_boundary(monkeypatch, days):
    from app.framework.db import thinking
    from app.framework.db.schema import events, thinking_parts
    from sqlalchemy import select

    instant = thinking.now_ms()
    monkeypatch.setattr(thinking, "now_ms", lambda: instant)

    def respond(request):
        return streamed_reply({"reasoning": "unique-db-marker" + "界" * 24000}, {"content": "ok"})

    config = {"THINKING_RETENTION_DAYS": "1"} if days == 1 else {}
    with with_model(respond, **ROUTE, **config) as client:
        run = ask(client)
        sid = run["session_id"]
        store = client.app.state.runs.store
        block, = run["thinking"]
        path = f"/api/runs/{run['run_id']}/thinking/{block['reply_id']}/0?through={block['through']}"
        deadline = instant + days * 86400000
        assert block["expires_at"] == deadline
        assert block["remaining_ms"] == days * 86400000
        instant = deadline - 1
        snapshot = client.get("/api/sessions/" + sid).json()
        assert snapshot["runs"][0]["thinking"][0]["remaining_ms"] == 1
        frames = [e for e in replay(client, sid) if e["type"] in ("thinking.started", "thinking.delta")]
        assert {e["type"] for e in frames} == {"thinking.started", "thinking.delta"}
        assert all(e["remaining_ms"] == 1 for e in frames)
        page = client.get(path).json()
        assert page["remaining_ms"] == 1
        assert page["next_after"] < block["through"]
        assert sum(len(p["text"].encode()) for p in page["parts"]) <= 65536

        async def check_storage(removed):
            async with store.engine.connect() as conn:
                assert "unique-db-marker" not in str((await conn.execute(select(events.c.payload))).all())
                assert bool(await conn.scalar(select(thinking_parts.c.id))) is not removed
                for table in ("messages", "sessions", "t_run"):
                    stored = (await conn.exec_driver_sql("SELECT * FROM " + table)).all()
                    assert stored
                    assert all("unique-db-marker" not in str(value) for row in stored for value in row)

        client.portal.call(check_storage, False)
        instant = deadline
        expired = client.get(path).json()
        assert expired["body_status"] == "expired" and not expired["parts"]
        assert "remaining_ms" not in expired
        assert "unique-db-marker" not in str(replay(client, sid))
        assert client.portal.call(thinking.sweep, store)
        assert not client.portal.call(thinking.sweep, store)
        client.portal.call(check_storage, True)
        expired_block, = client.get("/api/sessions/" + sid).json()["runs"][0]["thinking"]
        assert expired_block["body_status"] == "expired" and expired_block["status"] == "finished"
        assert "through" not in expired_block
        assert replay(client, sid)[-1]["type"] == "reset"

def test_verified_route_rejects_mixed_content_and_preserves_alias():
    sent = []

    def respond(request):
        sent.append((request.url.host, json.loads(request.content)))
        return streamed_reply({"content": "<thi"}, {"content": "nk>confidential-in-content</think>"})

    with with_model(respond, **ROUTE, MODEL_GENERATION_PARAMS='{"reasoning_effort":"medium"}') as client:
        run = ask(client)
        assert run["status"] == "failed"
        assert "confidential-in-content" not in str((run, replay(client, run["session_id"])))
    assert len(sent) == 1 and sent[0][0] == "test.invalid"
    assert sent[0][1]["reasoning_effort"] == "medium"


def test_debug_injected_private_data(capsys, caplog):
    from dataclasses import replace
    from app.bootstrap import application
    from app.extensions import RunHooks

    from agentscope.middleware import MiddlewareBase

    def bind(run):
        class Inject(MiddlewareBase):
            async def on_reply(self, agent, input_kwargs, next_handler):
                await run.authorize_data("internal")
                run.update_prompt(data={"marker": "only-in-business-input"})
                async for event in next_handler(**input_kwargs):
                    yield event

        return RunHooks(middlewares=(Inject(),))

    def respond(request):
        assert "only-in-business-input" in request.content.decode()
        return streamed_reply({"reasoning": "hidden-body-97"}, {"content": "ok"})

    with with_model(respond, business=replace(application, bind=bind), **ROUTE, debug_model_requests=True) as client:
        run = ask(client)
        assert run["answer"] == "ok", run
        assert run["thinking"][0]["body_status"] == "status_only"
        visible = str((capsys.readouterr(), caplog.text, run, replay(client, run["session_id"])))
        assert "only-in-business-input" not in visible and "hidden-body-97" not in visible

@pytest.mark.parametrize("reason", ["policy", "invalid", "revoked"])
def test_stale_segment_proof_is_never_projected(reason):
    from sqlalchemy import update
    from app.framework.db.schema import thinking_segments, runs

    with with_model(lambda _: streamed_reply({"reasoning": "discard-clip"}, {"content": "ok"}), **ROUTE) as client:
        run = ask(client)
        store = client.app.state.runs.store
        block, = run["thinking"]
        path = f"/api/runs/{run['run_id']}/thinking/{block['reply_id']}/0?through=1"
        assert client.get(path).json()["parts"]

        async def change():
            async with store.engine.begin() as conn:
                if reason == "invalid":
                    await conn.execute(update(thinking_segments).values(proof="v1:" + "0" * 64))
                elif reason == "revoked":
                    await conn.execute(update(runs).values(error_code="access_revoked"))
                else:
                    store.thinking_policy = "changed"

        client.portal.call(change)
        assert client.get(path).json()["parts"] == []
        detail = client.get("/api/runs/" + run["run_id"]).json()
        assert detail["thinking"][0]["body_status"] == "status_only"
        assert "discard-clip" not in str(replay(client, run["session_id"]))

@pytest.mark.parametrize("manifest", [None, {"version": 1, "sources": []}])
@pytest.mark.anyio
async def test_uncertain_summary_uses_independent_manifest_for_last_turn(manifest):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock
    from app.framework.runtime.runs import UserRuns
    run = dict(input="question", answer="answer", structured_output={"value": 1}, citations=[])
    service = SimpleNamespace(can_restore=lambda _: False, rebuild=lambda sid, turns: turns)
    history = SimpleNamespace(run=AsyncMock(return_value=run))
    bound = SimpleNamespace(service=service, history=history)
    info = dict(base_state={"summary": "must be discarded"}, base_manifest=manifest,
                base_branch=["r"], session_id="s")
    turns = await UserRuns._starting_point(bound, info, SimpleNamespace(check_active=lambda: None))
    if manifest is None:
        assert not turns
    else:
        turn, = turns
        assert (turn.question, turn.answer, turn.structured_output) == ("question", "answer", {"value": 1})

def test_fixed_template_sends_no_switch_and_still_requires_separate_native_field():
    sent = []

    def respond(request):
        sent.append(json.loads(request.content))
        return streamed_reply({"reasoning_content": "fixed"}, {"content": "ok"})

    with with_model(respond, MODEL_THINKING_PARAM="fixed") as client:
        run = ask(client)
        assert run["thinking"][0]["body_status"] == "available"
        assert "fixed" in str(replay(client, run["session_id"]))
    assert len(sent) == 1 and not {"reasoning_effort", "thinking", "chat_template_kwargs"} & sent[0].keys()

@pytest.mark.parametrize(("field", "route"), [
    ("reasoning_content", ROUTE), ("reasoning", ROUTE),
    ("reasoning_content", {"OPENAI_BASE_URL": "https://api.deepseek.com"}),
])
def test_live_each_segment_is_readable_before_upstream_answer(field, route):
    import asyncio
    import httpx2 as httpx
    from support.runs import model_stream

    sent = []
    signals = [asyncio.Event() for _ in range(4)]
    fragments = [{field: "first"}, {field: " part"}, {"content": "bridge"}, {field: "second"}]

    class ClockedStream(httpx.AsyncByteStream):
        async def __aiter__(self):
            for fragment, signal in zip(fragments, signals):
                yield model_stream(fragment, None).content
                await asyncio.wait_for(signal.wait(), 3)
            yield model_stream({"content": "final"}, "stop").content

    def respond(request):
        sent.append(1)
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, stream=ClockedStream())

    def received(event):
        if event["type"] in ("thinking.delta", "answer.delta", "answer.preview"):
            for i, fragment in enumerate(fragments):
                if event["text"] in fragment.values():
                    signals[i].set()

    with with_model(respond, **route) as client:
        ids = client.post("/api/runs", json={"input": "check ordering"}).json()
        frames = replay(client, ids["session_id"], live=True, on_frame=received)
        assert frames[-1]["status"] == "completed"
        assert len(sent) == 1
        assert [f["text"] for f in frames if f["type"] in ("thinking.delta", "answer.delta")] == [
            "first", " part", "bridge", "second", "final"]
        assert all(f["remaining_ms"] > 0 for f in frames if f["type"] == "thinking.delta")
        ends = [f for f in frames if f["type"] == "thinking.finished"]
        assert [f["block_index"] for f in ends] == [0, 1]
        assert all(f["duration_ms"] > 0 for f in ends)


@pytest.mark.parametrize("rule_source", ["unchanged", "mapping", "decorator"])
def test_restart_rechecks_effective_tool_visibility(tmp_path, monkeypatch, rule_source):
    from dataclasses import replace

    from app.bootstrap import application
    from app.extensions import ReadOnly, ToolResultRule, tool_policy
    from app.framework.db.store import _OwnerStore
    from support.runs import find_response

    def business(source):
        hidden = ToolResultRule(model=lambda value, context: value, public=None)

        @tool_policy(ReadOnly(), result=hidden if source == "decorator" else None)
        def marker() -> str:
            """Read one test value."""
            return "test-result"

        return replace(application, local_tools=(marker,), public_thinking_tools=(marker,),
                       local_tool_versions={marker: "1"}, tool_results={marker: hidden} if source == "mapping" else {})

    call = dict(index=0, id="tool", type="function", function=dict(name="marker", arguments="{}"))
    responses = iter([find_response("marker"), streamed_reply({"tool_calls": [call]}, finish="tool_calls"),
                      streamed_reply({"reasoning_content": "old-public-segment"}, {"content": "ok"})])
    config = dict(default_storage=True, AGENT_WORKSPACE_DIR=str(tmp_path), **ROUTE)
    with with_model(lambda _: next(responses), business=business("unchanged"), **config) as client:
        run = ask(client)
        sid, rid = run["session_id"], run["run_id"]
        block, = run["thinking"]
        assert block["body_status"] == "available" and run["tools"][0]["output"] == "test-result"
        path = f"/api/runs/{rid}/thinking/{block['reply_id']}/0?through=1"
        assert client.get(path).json()["parts"][0]["text"] == "old-public-segment"

    visible = rule_source == "unchanged"
    expected = "available" if visible else "status_only"
    with with_model(lambda _: pytest.fail("history must not invoke a model"), business=business(rule_source),
                    **config) as client:
        detail = client.get("/api/runs/" + rid).json()
        snapshot = client.get("/api/sessions/" + sid).json()["runs"][0]
        for view in (detail, snapshot):
            assert view["thinking"][0]["body_status"] == expected
            assert ("through" in view["thinking"][0]) == visible
            assert view["answer"] == "ok"
        page = client.get(path).json()
        assert page["body_status"] == expected and bool(page["parts"]) == visible
        assert ("old-public-segment" in str(replay(client, sid))) == visible

        # A page fetched before revocation must also pass the final send-time check.
        original = _OwnerStore.event_page

        async def prefetched(self, *args, **kwargs):
            rows = await original(self, *args, **kwargs)
            for row in rows:
                if row["type"] == "thinking.delta":
                    row.update(body_status="available", text="old-public-segment", n=1,
                               expires_at=block["expires_at"], remaining_ms=block["remaining_ms"])
            return rows

        monkeypatch.setattr(_OwnerStore, "event_page", prefetched)
        delta, = [e for e in replay(client, sid, live=True) if e["type"] == "thinking.delta"]
        assert delta["body_status"] == expected
        assert ("remaining_ms" in delta) == visible
        assert delta["text"] == ("old-public-segment" if visible else "")


OFFICIAL = "https://api.deepseek.com"


@pytest.mark.parametrize(("url", "field", "switch", "visible"), [
    (OFFICIAL, None, "enabled", True),
    (OFFICIAL + ":443/v1/", None, "enabled", True),
    (OFFICIAL, "none", None, False),
    (OFFICIAL, "fixed", None, True),
    (OFFICIAL + ".invalid", None, None, False),
    ("https://apı.deepseek.com", None, None, False),
    (OFFICIAL + ":444", None, None, False),
    (OFFICIAL + "/v1?proxy=1", None, None, False),
    (OFFICIAL + "/v1#fragment", None, None, False),
    ("http://api.deepseek.com", None, None, False),
    ("https://user@api.deepseek.com", None, None, False),
    ("https://gateway.invalid/v1", "thinking.type", "enabled", True),
])
def test_official_default_is_limited_to_exact_endpoint(monkeypatch, url, field, switch, visible):
    monkeypatch.delenv("MODEL_THINKING_PARAM", raising=False)
    options = {"MODEL_THINKING_PARAM": field} if field else {}
    sent = []

    def respond(request):
        sent.append(json.loads(request.content))
        return streamed_reply({"reasoning_content": "official-marker"}, {"content": "ok"})

    with with_model(respond, OPENAI_BASE_URL=url, **options) as client:
        run = ask(client)
        assert run["answer"] == "ok"
        assert len(sent) == 1 and "reasoning_effort" not in sent[0]
        assert sent[0].get("thinking") == ({"type": switch} if switch else None)
        assert run["thinking"][0]["body_status"] == ("available" if visible else "status_only")
        assert ("official-marker" in str(replay(client, run["session_id"]))) is visible


@pytest.mark.parametrize(("mode", "switch", "effort"), [
    (None, "enabled", "high"), ("auto", None, None), ("on", "enabled", None),
    ("off", "disabled", None), ("low", "enabled", "low"), ("medium", "enabled", "high"),
    ("high", "enabled", "high"), ("max", "enabled", "max"),
])
def test_official_policy_is_chosen_once_per_run(mode, switch, effort):
    from dataclasses import replace
    from app.bootstrap import application
    from app.extensions import Thinking, ThinkingContext

    calls, sent = [], []

    def decide(context):
        assert isinstance(context, ThinkingContext) and not hasattr(context, "input")
        calls.append(context)
        return getattr(Thinking, mode)() if mode else None

    def respond(request):
        sent.append(json.loads(request.content))
        return streamed_reply({"reasoning_content": "sample"}, {"content": "ok"})

    with with_model(respond, business=replace(application, resolve_thinking=decide), OPENAI_BASE_URL=OFFICIAL,
                    MODEL_GENERATION_PARAMS='{"reasoning_effort":"high","max_tokens":512}') as client:
        first = ask(client)
        assert first["answer"] == "ok"
        retry = client.post(f"/api/runs/{first['run_id']}/retry").json()
        assert wait_run(client, retry["run_id"])["answer"] == "ok"
        assert [c.run_id for c in calls] == [first["run_id"], retry["run_id"]]
        assert calls[-1].retry_of_run_id == first["run_id"]
        assert len(sent) == 2
        for body in sent:
            assert body.get("thinking") == ({"type": switch} if switch else None)
            assert body.get("reasoning_effort") == effort
            assert body["max_completion_tokens"] == 512
        assert first["thinking"][0]["body_status"] == ("status_only" if mode == "off" else "available")


@pytest.mark.parametrize("case", ["invalid", "error", "unknown", "fixed", "gateway"])
def test_incompatible_run_policy_fails_before_model(case):
    from dataclasses import replace
    from app.bootstrap import application
    from app.extensions import Thinking

    sent = []

    def decide(context):
        if case == "invalid":
            return "private-value"
        if case == "error":
            raise RuntimeError("private-value")
        return Thinking.off() if case == "fixed" else Thinking.max()

    field = {"unknown": "none", "fixed": "fixed"}.get(case, "thinking.type")
    with with_model(lambda request: sent.append(1), business=replace(application, resolve_thinking=decide),
                    MODEL_THINKING_PARAM=field) as client:
        run = ask(client)
        assert run["status"] == "failed" and "思考" in run["error"]
        assert not sent and "private-value" not in str(run)


@pytest.mark.parametrize("cause", ["off", "restart", "oversize", "missing", "expired"])
def test_official_unpaired_history_uses_authorized_summary(tmp_path, cause, capsys, monkeypatch):
    from app.framework.db import thinking
    from dataclasses import replace
    from app.bootstrap import application
    from app.extensions import Thinking
    from support.runs import read_marker
    from .test_context_window import is_summary, summary_response

    decisions, sent = [], []

    def resolve(context):
        decisions.append(context.run_id)
        return Thinking.off() if cause == "off" and len(decisions) == 1 else Thinking.max()

    def respond(request):
        body = json.loads(request.content)
        sent.append(body)
        if len(sent) == 1:
            if cause == "missing":
                return streamed_reply({"content": "old-answer"})
            size = 130000 if cause == "oversize" else 2
            return streamed_reply({"reasoning_content": "history-marker" + "z" * size}, {"content": "old-answer"})
        if is_summary(body):
            return summary_response("safe-summary")
        return streamed_reply({"reasoning_content": "new-marker"}, {"content": "ok"})

    business = replace(application, local_tools=(read_marker,), resolve_thinking=resolve)
    options = dict(business=business, OPENAI_BASE_URL=OFFICIAL, default_storage=True,
                   AGENT_WORKSPACE_DIR=str(tmp_path), MODEL_CONTEXT_WINDOW="34710", MODEL_OUTPUT_RESERVE="4000",
                   debug_model_requests=True)
    with with_model(respond, **options) as client:
        first = ask(client)
        assert first["status"] == "completed"
        if cause == "expired":
            monkeypatch.setattr(thinking, "now_ms", lambda: first["thinking"][0]["expires_at"])
        if cause != "restart":
            second = ask(client, session_id=first["session_id"])
    if cause == "restart":
        with with_model(respond, **options) as client:
            second = ask(client, session_id=first["session_id"])
    assert second["answer"] == "ok", second["error"]
    assert len(decisions) == 2
    initial, summary, final = sent
    assert is_summary(summary) and "old-answer" in str(summary)
    assert "reasoning_effort" not in summary and "history-marker" not in str(sent)
    assert final["reasoning_effort"] == "max" and final["tools"] and "safe-summary" in str(final)
    assert not any(m["role"] == "assistant" for m in final["messages"])
    assert "history-marker" not in str(capsys.readouterr())


def test_concurrent_run_policies_are_isolated_across_tool_steps():
    import asyncio
    from dataclasses import replace
    from app.bootstrap import application
    from app.extensions import Thinking
    from support.runs import read_marker

    decisions = {}
    sent = {"first-work": [], "second-work": []}
    both = asyncio.Event()

    def decide(context):
        decisions[context.run_id] = Thinking.max() if not decisions else Thinking.off()
        return decisions[context.run_id]

    async def respond(request):
        body = json.loads(request.content)
        key = next(k for k in sent if k in str(body["messages"]))
        sent[key].append(body)
        step = len(sent[key])
        if step == 1:
            if all(sent.values()):
                both.set()
            await asyncio.wait_for(both.wait(), 5)
        if step <= 2:
            name = "discover_capabilities" if step == 1 else "read_marker"
            args = {"mode": "find", "query": "read_marker"} if step == 1 else {}
            call = dict(index=0, id=name, type="function", function=dict(name=name, arguments=json.dumps(args)))
            return streamed_reply({"reasoning_content": f"test-{step}"}, {"tool_calls": [call]}, finish="tool_calls")
        return streamed_reply({"reasoning_content": "last"}, {"content": "ok"})

    business = replace(application, resolve_thinking=decide, local_tools=(read_marker,),
                       public_thinking_tools=(read_marker,))
    with with_model(respond, business=business, OPENAI_BASE_URL=OFFICIAL) as client:
        ids = {k: client.post("/api/runs", json={"input": k}).json()["run_id"] for k in sent}
        for key, rid in ids.items():
            run = wait_run(client, rid)
            assert run["status"] == "completed" and len(sent[key]) == 3
            active = decisions[rid] == Thinking.max()
            for body in sent[key]:
                assert body["thinking"]["type"] == ("enabled" if active else "disabled")
                assert body.get("reasoning_effort") == ("max" if active else None)
                for msg in body["messages"]:
                    if msg["role"] == "assistant":
                        assert ("reasoning_content" in msg) == active
            assert {b["body_status"] for b in run["thinking"]} == {"available" if active else "status_only"}
        assert set(decisions.values()) == {Thinking.max(), Thinking.off()}


@pytest.mark.parametrize("field", [None, "", "x" * 30000], ids=["absent", "empty", "too-big"])
def test_live_tool_protocol_requires_complete_pair(field):
    from dataclasses import replace
    from app.bootstrap import application
    from support.runs import read_marker

    sent = []

    def respond(request):
        sent.append(json.loads(request.content))
        if len(sent) == 1:
            call = dict(index=0, id="find", type="function", function=dict(
                name="discover_capabilities", arguments=json.dumps({"mode": "find", "query": "read_marker"})))
            first = {} if field is None else {"reasoning_content": field}
            return streamed_reply(first, {"tool_calls": [call]}, finish="tool_calls")
        assert sent[1]["messages"][-2]["reasoning_content"] == ""
        return streamed_reply({"reasoning_content": "new"}, {"content": "ok"})

    with with_model(respond, OPENAI_BASE_URL=OFFICIAL, business=replace(application, local_tools=(read_marker,)),
                    MODEL_CONTEXT_WINDOW="6000", MODEL_OUTPUT_RESERVE="1000") as client:
        run = ask(client)
        if field == "":
            assert run["answer"] == "ok" and len(sent) == 2
        else:
            assert run["status"] == "failed" and len(sent) == 1


@pytest.mark.parametrize("level,expected", [("max", "max"), ("medium", "high"), (None, None)])
def test_deployment_effort_is_endpoint_scoped(level, expected):
    sent = []

    def respond(request):
        sent.append(json.loads(request.content))
        return streamed_reply({"content": "answer"})

    params = json.dumps({"reasoning_effort": level})
    with with_model(respond, OPENAI_BASE_URL=OFFICIAL, MODEL_GENERATION_PARAMS=params) as client:
        assert ask(client)["status"] == "completed"
        assert sent[0].get("reasoning_effort") == expected
    if level == "max":
        with pytest.raises(ValueError, match="reasoning_effort"):
            with with_model(None, MODEL_THINKING_PARAM="thinking.type", MODEL_GENERATION_PARAMS=params):
                pytest.fail("unverified max")


@pytest.mark.parametrize("official,tools", [(True, False), (False, True)])
def test_official_history_exception_requires_both_conditions(official, tools):
    from dataclasses import replace
    from app.bootstrap import application
    from support.runs import read_marker
    sent = []

    def respond(request):
        sent.append(json.loads(request.content))
        return streamed_reply({"reasoning_content": "history-marker"}, {"content": "ok"})

    business = replace(application, local_tools=(read_marker,) if tools else ())
    url = OFFICIAL if official else "https://gateway.invalid/v1"
    with with_model(respond, business=business, MODEL_THINKING_PARAM="thinking.type", OPENAI_BASE_URL=url) as client:
        first = ask(client)
        assert ask(client, session_id=first["session_id"])["status"] == "completed"
        assert bool(sent[1].get("tools")) == tools
        assert "history-marker" not in str(sent[1]) and "reasoning_content" not in str(sent[1])


def test_official_redirect_never_follows_to_another_origin():
    import httpx2
    hosts = []

    def respond(request):
        hosts.append(request.url.host)
        return httpx2.Response(307, headers={"Location": "https://wrong.invalid/v1/chat/completions"})

    with with_model(respond, OPENAI_BASE_URL=OFFICIAL) as client:
        assert ask(client)["status"] == "failed"
        assert hosts == ["api.deepseek.com"]


@pytest.mark.parametrize("initial,changed", [(OFFICIAL, "https://gateway.invalid/v1"),
                                             ("https://gateway.invalid/v1", OFFICIAL)])
def test_run_cannot_switch_deployment_protocol(initial, changed, monkeypatch):
    sent = []

    def respond(request):
        sent.append(request.url.host)
        return streamed_reply({"content": "ok"})

    with with_model(respond, OPENAI_BASE_URL=initial) as client:
        monkeypatch.setenv("OPENAI_BASE_URL", changed)
        assert ask(client)["status"] == "failed"
        assert not sent
