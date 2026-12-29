"""Exercise the documented hard-stop windows. Run from backend with
uv run --locked python tests/check_restart.py.
Set STORE_TEST_POSTGRESQL_URL and STORE_TEST_DATABASE_TARGET_FILE only for a dedicated PostgreSQL test database.
"""
import argparse
import asyncio
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
from uuid import uuid4


OBSERVATION_WINDOWS = ("before-frame", "audit-prepared", "tool-dispatched",
                       "budget-committed", "archive-failed", "stop-committed")
WINDOWS = ("accepted", "partial", "preview", "sdk-saved", "committed",
           "delivered", "candidate", "filtered", "measurement", "measurement-pending") + OBSERVATION_WINDOWS
STRUCTURED_WINDOWS = frozenset(("delivered", "candidate", "filtered"))
PRIVATE_MARKER = "excluded-private-restart-marker"
CANDIDATE_MARKER = "candidate-only-restart-marker"
ORIGINAL_OBJECT = {"total": 12, "high": 4, "note": "original-report"}
DELIVERED_OBJECT = {"total": 12, "high": 4, "note": "delivered-report"}
PUBLIC_ITEMS = [{"id": 11, "level": "low"}, {"id": 12, "level": "high"}]
REPORT_RECORDS = tuple(
    {"id": index, "level": "high" if index % 3 == 0 else "low",
     "detail": PRIVATE_MARKER + str(index)}
    for index in range(1, 13)
)


def wait_until(check, timeout=None):
    if timeout is None:
        timeout = 120 if os.getenv("DATABASE_TYPE") == "postgresql" else 45
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = check()
        if value:
            return value
        time.sleep(0.05)
    raise TimeoutError("Restart scenario did not reach the requested boundary")


def exercise(directory, window):
    env = dict(os.environ, AGENT_AUTH_MODE="required", OPENAI_MODEL="restart-check", OPENAI_API_KEY="fixture",
               OPENAI_BASE_URL="http://fixture.invalid/v1", NACOS_MCP_POLICY_DATA_ID="",
               AGENT_ID="restart-" + uuid4().hex, AGENT_WORKSPACE_DIR=str(directory / "workspace"))
    script = [sys.executable, str(Path(__file__).resolve()), "--worker", str(directory), window]
    env["PYTHON_DOTENV_DISABLED"] = "1"
    env["AGENT_API_PREFIX"] = "/api"
    env["AGENT_PRINCIPAL_ID"] = "restart-check"
    env.pop("APP_ENV_FILE", None)
    env.update(APP_ENV="local", DATABASE_TYPE="sqlite")
    postgres = env.pop("STORE_TEST_POSTGRESQL_URL", None)
    if postgres:
        from support.approved_database import approved_database
        env.update(approved_database(postgres))
    if window in OBSERVATION_WINDOWS:
        env["AGENT_RUN_TOKEN_LIMIT"] = "10"
    create_timeout = 600 if postgres else 90
    with subprocess.Popen([*script, "--phase", "create"], env=env) as child:
        try:
            def stopped_at_boundary():
                if child.poll() is not None:
                    raise RuntimeError(f"Scenario process exited with status {child.returncode}")
                return (directory / "visible.json").exists()
            # Preparing the history for a crash window can exceed 90 seconds
            # over a remote PostgreSQL connection. Keep each run's own deadline.
            wait_until(stopped_at_boundary, timeout=create_timeout)
        finally:
            child.kill()
            child.wait()
    before = (directory / "calls").read_bytes()
    (directory / "at-crash.calls").write_bytes(before)
    for phase in ("first-restart", "second-restart"):
        timeout = 300 if postgres else 90
        if postgres and window.startswith("measurement") and phase == "second-restart":
            # The final phase also makes three follow-ups and a structured retry.
            timeout = 600
        subprocess.run([*script, "--phase", phase], env=env, check=True, timeout=timeout)
        if phase == "first-restart" or window in OBSERVATION_WINDOWS:
            assert (directory / "calls").read_bytes() == before, "Restart replayed an input or tool"
    print(f"PASS {window}", flush=True)


def worker(directory, window, phase):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from contextlib import aclosing
    from dataclasses import replace
    from unittest.mock import patch
    from fastapi.testclient import TestClient
    from pydantic import BaseModel, ConfigDict
    from support.runs import find_response, model_client, model_stream, replay, structured_call
    import httpx2 as httpx
    from app.framework.agentscope.service import AgentService
    from app.main import create_app
    from app.framework.db.store import _OwnerStore as Store
    from app.bootstrap import application as default_app
    from app.extensions import OutputType, ReadOnly, RunHooks, ToolResultRule, tool_policy

    reached = threading.Event()
    armed = threading.Event()
    prefix_saved = asyncio.Event()
    callback_started = threading.Event()
    records_entered = threading.Event()

    async def barrier():
        reached.set()
        await asyncio.Event().wait()

    def log_call(value):
        with (directory / "calls").open("a", encoding="utf-8") as stream:
            stream.write(value + "\n")

    @tool_policy(ReadOnly())
    def lookup(key: str) -> str:
        """Look up a verification value."""
        log_call("tool:" + key)
        return key.upper()

    class Report(BaseModel):
        model_config = ConfigDict(strict=True, extra="forbid")
        total: int
        high: int
        note: str

    REPORT = OutputType(name="report", description="重启报告", schema=Report)

    @tool_policy(ReadOnly())
    async def records():
        """Return all approved records."""
        log_call("tool:records")
        if armed.is_set() and window == "filtered":
            records_entered.set()
            await asyncio.Event().wait()
        return [dict(item) for item in REPORT_RECORDS]

    def model_records(run, value):
        return {"total": len(value), "high": sum(1 for item in value if item["level"] == "high"),
                "checksum": sum(item["id"] for item in value)}

    def public_records(run, value):
        return {"items": [{"id": item["id"], "level": item["level"]} for item in value[-2:]]}

    def replay_all(client, sid):
        target = client.get("/api/sessions/" + sid).json()["cursor"]
        events, cursor = [], None
        while True:
            cursors = []
            batch = replay(client, sid, after=cursor, cursors=cursors, headers=alice)
            assert batch and batch[-1]["type"] == "run.ended", batch
            events.extend(batch)
            cursor = cursors[-1]
            if cursor == target:
                return events

    class PreviewStream(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield model_stream({"content": "prefix"}, None).content
            await prefix_saved.wait()
            yield model_stream({"content": "unconfirmed"}, None).content
            # Keep the SDK from finishing its reply or invoking the archive.
            await asyncio.Event().wait()

    seen_requests = []

    def reply(content):
        return model_stream({"role": "assistant", "content": content}, "stop")

    def user_text(messages):
        for message in reversed(messages):
            if message.get("role") != "user":
                continue
            content = message.get("content")
            if isinstance(content, list):
                content = " ".join(block.get("text", "") for block in content if isinstance(block, dict))
            text = content if isinstance(content, str) else str(content)
            # Structured runs inject user-role reminders after the real input.
            if "<system-reminder>" in text:
                continue
            return text
        return ""

    def model(request):
        body = json.loads(request.content)
        messages = body["messages"]
        prompt = user_text(messages)
        log_call("model")
        seen_requests.append(body)
        available = {t["function"]["name"] for t in body.get("tools", [])}
        if window in STRUCTURED_WINDOWS:
            blob = str(messages)
            if "check-followup" in str(prompt):
                if window == "delivered":
                    ok = ("上一轮结构化结果" in blob and DELIVERED_OBJECT["note"] in blob
                          and "GenerateStructuredOutput" not in blob and PRIVATE_MARKER not in blob)
                    return reply("structured-followup" if ok else "missing-structured-followup")
                if window == "candidate" and CANDIDATE_MARKER in blob:
                    return reply("candidate-leaked")
                if window == "filtered" and PRIVATE_MARKER in blob:
                    return reply("private-leaked")
                return reply("original" if "after-original" in blob else "wrong-context")
            if armed.is_set() and "crash-window" in str(prompt):
                if window == "candidate":
                    return model_stream({"role": "assistant", "tool_calls": [
        structured_call({"total": 1, "high": 1, "note": CANDIDATE_MARKER}, "structured-restart")]}, "tool_calls")
                if not any(m.get("role") == "tool" and m.get("tool_call_id") == "records-1" for m in messages):
                    if "records" not in available:
                        return find_response("records")
                    call = {"index": 0, "id": "records-1", "type": "function",
                            "function": {"name": "records", "arguments": "{}"}}
                    delta = {"role": "assistant", "tool_calls": [call]}
                    if window == "delivered":
                        delta["content"] = "先汇总统计。"
                    return model_stream(delta, "tool_calls")
                return model_stream({"role": "assistant", "tool_calls": [
        structured_call(DELIVERED_OBJECT, "structured-restart")]}, "tool_calls")
            if not armed.is_set() and "crash-window" in str(prompt):
                return model_stream({"role": "assistant", "tool_calls": [
        structured_call(ORIGINAL_OBJECT, "structured-restart")]}, "tool_calls")
            return reply("persisted answer")
        if armed.is_set() and window == "preview":
            return httpx.Response(200, headers={"content-type": "text/event-stream"}, stream=PreviewStream())
        choices = []
        if (armed.is_set() and window == "partial" and "crash-window" in str(prompt)
                and not any(m.get("tool_call_id") == "known" for m in messages)):
            if "lookup" not in available:
                return find_response("lookup")
            calls = [{"index": i, "id": key, "type": "function",
                      "function": {"name": "lookup", "arguments": json.dumps({"key": key})}}
                     for i, key in enumerate(("known", "pending"))]
            choices = [({"role": "assistant", "content": "partial"}, None),
                       ({"tool_calls": calls}, "tool_calls")]
        elif "check-followup" in str(prompt):
            choices = [({"role": "assistant", "content": "original" if "after-original" in str(messages) else "regenerated"}, "stop")]
        else:
            choices = [({"role": "assistant", "content": "persisted answer"}, "stop")]
        frames = []
        for delta, reason in choices:
            chunk = {"id": "restart", "model": "restart", "created": 1, "object": "chat.completion.chunk",
                     "choices": [{"index": 0, "delta": delta, "finish_reason": reason}]}
            frames.append("data: " + json.dumps(chunk) + "\n\n")
        return httpx.Response(200, headers={"content-type": "text/event-stream"},
                              text="".join(frames) + "data: [DONE]\n\n")

    execute, append, finish = AgentService.execute, Store.append, Store.finish

    async def execute_at_boundary(service, *args, **kwargs):
        if armed.is_set() and window == "accepted":
            await barrier()
        return await execute(service, *args, **kwargs)

    async def append_at_boundary(store, rid, event_type, payload, **kwargs):
        preview = armed.is_set() and window == "preview" and event_type == "answer.delta"
        if preview and prefix_saved.is_set():
            await barrier()
        result = await append(store, rid, event_type, payload, **kwargs)
        if preview:
            prefix_saved.set()
        if armed.is_set() and window == "partial" and event_type == "tool.started" and payload["tool_call_id"] == "pending":
            await barrier()
        return result

    async def finish_at_boundary(store, rid, status, **kwargs):
        if armed.is_set() and window == "sdk-saved" and status == "completed":
            await barrier()
        result = await finish(store, rid, status, **kwargs)
        if armed.is_set() and window == "committed" and status == "completed":
            await barrier()
        return result

    def open_client(**kwargs):
        return model_client(model, **kwargs)

    def bind(run):
        if window in STRUCTURED_WINDOWS and run.output_type == "report":
            async def archive_result(result):
                if window == "candidate" and armed.is_set():
                    log_call("callback-started:" + run.run_id)
                    callback_started.set()
                    await asyncio.Event().wait()
                log_call("archive:" + run.run_id)
            return RunHooks(after_result=archive_result)
        async def archive(answer):
            log_call("archive:" + run.run_id)
        return RunHooks(after_saved=archive)

    if window in STRUCTURED_WINDOWS:
        business = replace(default_app, local_tools=(records,), output_types=(REPORT,), bind=bind,
                           tool_results={records: ToolResultRule(model=model_records, public=public_records)})
    else:
        business = replace(default_app, local_tools=(lookup,), bind=bind)
    from app.extensions import AccessPolicy, Login, Permit, Principal

    alice = {"Authorization": "Bearer restart-alpha"}
    bob = {"Authorization": "Bearer restart-beta"}

    async def resolve(request):
        for name, headers in (("alice", alice), ("bob", bob)):
            if request.headers.get("Authorization") == headers["Authorization"]:
                return Login(principal=Principal(user_id=name))
        return None

    async def decide(login, target):
        if window.startswith("measurement"):
            # The measurement scenario keeps its original grants across both restarts.
            if target.kind in ("object", "tool"):
                return Permit(scope_ref="measurement-scope")
            if target.kind == "reuse":
                return Permit() if target.scope_ref == "measurement-scope" else None
        if target.kind == "tool":
            return Permit(scope_ref="report-scope")
        if target.kind == "reuse" and phase != "create":
            return None
        return Permit()

    access_policy = AccessPolicy(resolve=resolve, decide=decide)
    if window.startswith("measurement"):
        from framework.test_long_session import restart_measurement
        return restart_measurement(directory, phase, replay_all, pending=window == "measurement-pending",
                                   access=access_policy, headers=alice)

    if window in OBSERVATION_WINDOWS:
        from support.restart_observation import restart_observation
        return restart_observation(directory, window, phase, access_policy, alice, log_call, wait_until, replay_all)

    if window == "committed":
        from support.restart_observation import check_completed_observation

    application = create_app(business=replace(business, access=access_policy))
    with patch("app.framework.agentscope.model.DefaultAsyncHttpxClient", open_client), patch.object(AgentService, "execute", execute_at_boundary), \
         patch.object(Store, "append", append_at_boundary), patch.object(Store, "finish", finish_at_boundary), \
         TestClient(application) as client:
        client.headers.update(alice)
        backend = client.app.state.runs.store.engine.dialect.name
        assert backend == ("postgresql" if os.getenv("DATABASE_TYPE") == "postgresql" else "sqlite")
        print(f"{window} {phase}: {backend}", flush=True)
        if phase == "create":
            other = client.post("/api/runs", json={"input": "bob-only"}, headers=bob)
            assert other.status_code == 202, other.text
            other_sid, other_rid = other.json()["session_id"], other.json()["run_id"]
            wait_until(lambda: client.get("/api/runs/" + other_rid, headers=bob).json()["status"] == "completed")
            assert client.get("/api/sessions/" + other_sid).status_code == 404
            (directory / "other.json").write_text(json.dumps(other.json()), encoding="utf-8")
            first = client.post("/api/runs", json={"input": "baseline"})
            assert first.status_code == 202, first.text
            sid, baseline = first.json()["session_id"], first.json()["run_id"]
            wait_until(lambda: client.get("/api/runs/" + baseline).json()["status"] == "completed")
            def add_turn(question, output_type=None):
                body = {"input": question, "session_id": sid}
                if output_type is not None:
                    body["output_type"] = output_type
                accepted = client.post("/api/runs", json=body)
                assert accepted.status_code == 202, accepted.text
                run = accepted.json()["run_id"]
                wait_until(lambda: client.get("/api/runs/" + run).json()["status"] == "completed")
                return run
            original = add_turn("crash-window", "report" if window in STRUCTURED_WINDOWS else None)
            head = add_turn("after-original")
            armed.set()
            attempt = client.post("/api/runs/" + original + "/retry")
            assert attempt.status_code == 202, attempt.text
            rid = attempt.json()["run_id"]
            if window in STRUCTURED_WINDOWS:
                if window == "delivered":
                    wait_until(lambda: client.get("/api/runs/" + rid).json()["status"] == "completed", timeout=45)
                elif window == "candidate":
                    assert callback_started.wait(40), "Post-save callback was not reached"
                else:
                    assert records_entered.wait(40), "Filtered tool did not start"
                    wait_until(lambda: client.get("/api/runs/" + rid).json()["tools"], timeout=20)
            else:
                assert reached.wait(120 if backend == "postgresql" else 40), "Crash barrier was not reached"
            visible = client.get("/api/runs/" + rid).json()
            if window == "committed":
                check_completed_observation(client, rid, directory, phase, wait_until)
            if window == "preview":
                assert visible["status"] == "running" and visible["answer"] == "prefix", visible

                async def preview():
                    from app.framework.runtime.access import Access
                    from app.framework.runtime.contracts import Owner

                    access = Access(owner=Owner(app_id=application.state.app_id, kind="user", user_id="alice"),
                                    login=Login(principal=Principal(user_id="alice")), decide=decide,
                                    timeout=5, recheck_seconds=15)
                    runs = application.state.runs.for_access(access)
                    cursor = await runs.revision(sid)
                    async with asyncio.timeout(10), aclosing(runs.subscribe(sid, cursor, live=True)) as stream:
                        ready = await anext(stream)
                        assert ready["active_run_id"] == rid and ready["through"] == 1, ready
                        row = await anext(stream)
                        assert row == dict(type="answer.preview", session_id=sid, run_id=rid,
                                           n=2, text="unconfirmed"), row

                client.portal.call(preview)
            if window in STRUCTURED_WINDOWS:
                if window == "delivered":
                    assert visible["status"] == "completed", visible
                    assert visible["structured_output"] == DELIVERED_OBJECT, visible
                    assert visible["answer"] == "先汇总统计。", visible
                    tools = {tool["name"]: tool for tool in visible["tools"]}
                    assert set(tools) == {"records"}, visible
                    assert tools["records"]["status"] == "success", tools
                    assert tools["records"]["output_status"] == "available", tools
                    assert tools["records"]["output"] == {"items": PUBLIC_ITEMS}, tools
                    blob = json.dumps(seen_requests, ensure_ascii=False)
                    assert "checksum" in blob and "78" in blob, blob
                    assert PRIVATE_MARKER not in blob
                    events_before = replay_all(client, sid)
                    assert PRIVATE_MARKER not in json.dumps(events_before), events_before
                    assert "GenerateStructuredOutput" not in json.dumps(events_before), events_before
                    (directory / "events-before.json").write_text(json.dumps(events_before), encoding="utf-8")
                elif window == "candidate":
                    assert visible["status"] == "running" and visible["structured_output"] is None, visible
                    assert visible["answer"] == "", visible
                    assert client.get("/api/sessions/" + sid).json()["context_head_run_id"] == head
                    assert CANDIDATE_MARKER not in json.dumps(visible)
                    assert (directory / "calls").read_text(encoding="utf-8").splitlines().count(
                        "callback-started:" + rid) == 1
                else:
                    assert visible["status"] == "running" and visible["structured_output"] is None, visible
                    assert len(visible["tools"]) == 1, visible
                    tool = visible["tools"][0]
                    assert tool["name"] == "records" and tool["status"] == "running", tool
                    assert tool.get("output") is None and tool.get("output_status") is None, tool
                    assert PRIVATE_MARKER not in json.dumps(visible)
                    assert client.get("/api/sessions/" + sid).json()["context_head_run_id"] == head
            archived = (directory / "calls").read_text(encoding="utf-8").splitlines().count("archive:" + rid)
            if window in STRUCTURED_WINDOWS:
                assert archived == int(window == "delivered"), archived
            else:
                assert archived == int(window in ("sdk-saved", "committed")), archived
            if window == "partial":
                assert visible["answer"] == "partial", visible
                assert {t["tool_call_id"] for t in visible["tools"]} == {"known", "pending"}, visible
            # Publish the marker only after serialization and fs close.
            staging = directory / "visible.pending"
            staging.write_text(json.dumps([sid, baseline, original, head, rid, visible]), encoding="utf-8")
            staging.replace(directory / "visible.json")
            threading.Event().wait()
        else:
            sid, baseline, original, head, rid, visible = json.loads((directory / "visible.json").read_text(encoding="utf-8"))
            snapshot = client.get("/api/sessions/" + sid).json()
            other = json.loads((directory / "other.json").read_text(encoding="utf-8"))
            other_path = "/api/sessions/" + other["session_id"]
            assert client.get(other_path).status_code == 404
            assert client.get(other_path, headers=bob).json()["runs"][0]["input"] == "bob-only"
            assert client.get("/api/runs/" + rid, headers=bob).status_code == 404
            assert client.get("/api/sessions/" + sid, headers=bob).status_code == 404
            for live in ("0", "1"):
                response = client.get(f"/api/sessions/{sid}/events", headers=bob,
                                      params={"after": snapshot["cursor"], "live": live})
                assert response.status_code == 404
            restored = client.get("/api/runs/" + rid).json()
            assert [r["run_id"] for r in snapshot["runs"]] == [baseline, original, head, rid], snapshot
            assert restored["retry_of_run_id"] == original, restored
            assert restored == snapshot["runs"][-1], restored
            assert restored["base_run_id"] == baseline, restored
            assert snapshot["active_run_id"] is None, snapshot
            successful = window in ("committed", "delivered")
            if window == "committed":
                check_completed_observation(client, rid, directory, phase, wait_until)
            assert snapshot["context_head_run_id"] == (rid if successful else head), snapshot
            assert restored["status"] == ("completed" if successful else "interrupted"), restored
            expected = {"accepted": "", "partial": "partial", "preview": "prefix",
                        "delivered": "先汇总统计。", "candidate": "", "filtered": ""}.get(window, "persisted answer")
            assert restored["answer"] == expected == visible["answer"], restored
            if window == "partial":
                by_id = {t["tool_call_id"]: t for t in restored["tools"]}
                assert by_id["known"]["output"] == "KNOWN", restored
                assert by_id["pending"]["status"] == "unknown", restored
            events = replay_all(client, sid)
            ended = [e for e in events if e["type"] == "run.ended" and e.get("run_id") == rid]
            assert len(ended) == 1 and ended[0].get("status") == restored["status"], ended
            if window == "delivered":
                assert restored == visible, restored
                assert restored["structured_output"] == DELIVERED_OBJECT, restored
                assert snapshot["runs"][-1]["structured_output"] == DELIVERED_OBJECT, snapshot
                tools = {tool["name"]: tool for tool in restored["tools"]}
                assert set(tools) == {"records"}, restored
                assert tools["records"]["status"] == "success", tools
                assert tools["records"]["output_status"] == "available", tools
                assert tools["records"]["output"] == {"items": PUBLIC_ITEMS}, tools
                saved = json.loads((directory / "events-before.json").read_text(encoding="utf-8"))
                assert events == saved, events
                assert any(e["type"] == "run.ended" and e.get("status") == "completed" for e in events), events
            elif window == "candidate":
                assert restored["structured_output"] is None, restored
                assert CANDIDATE_MARKER not in json.dumps(snapshot), snapshot
                assert restored["tools"] == [], restored
                assert any(e["type"] == "run.ended" and e.get("status") == "interrupted" for e in events), events
            elif window == "filtered":
                assert restored["structured_output"] is None, restored
                assert len(restored["tools"]) == 1, restored
                pending = restored["tools"][0]
                assert pending["name"] == "records", restored
                assert pending["status"] == "unknown", restored
                assert pending.get("output_status") is None, restored
                assert pending.get("output") is None, restored
                assert PRIVATE_MARKER not in json.dumps([snapshot, events], ensure_ascii=False)
                assert any(e["type"] == "run.ended" and e.get("status") == "interrupted" for e in events), events
            if window in STRUCTURED_WINDOWS:
                blob = json.dumps([snapshot, restored], ensure_ascii=False)
                assert PRIVATE_MARKER not in blob and CANDIDATE_MARKER not in blob, blob
                assert "GenerateStructuredOutput" not in blob, blob
            checkpoint = directory / "restored.json"
            events_checkpoint = directory / "events-restored.json"
            if phase == "first-restart":
                checkpoint.write_text(json.dumps(snapshot), encoding="utf-8")
                events_checkpoint.write_text(json.dumps(events), encoding="utf-8")
            else:
                assert json.loads(checkpoint.read_text(encoding="utf-8")) == snapshot, snapshot
                assert json.loads(events_checkpoint.read_text(encoding="utf-8")) == events, events
                assert (directory / "calls").read_bytes() == (directory / "at-crash.calls").read_bytes()
                followup = client.post("/api/runs", json={"session_id": sid, "input": "check-followup"}).json()
                def result():
                    run = client.get("/api/runs/" + followup["run_id"]).json()
                    return run["answer"] if run["status"] == "completed" else None
                expected_followup = {"delivered": "structured-followup"}.get(
                    window, "regenerated" if window == "committed" else "original")
                assert wait_until(result) == expected_followup
                assert "bob-only" not in str(seen_requests)
                if window == "delivered":
                    assert "checksum" not in str(seen_requests)
                assert client.delete("/api/sessions/" + sid).status_code == 204
                assert client.delete(other_path, headers=bob).status_code == 204


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--window", choices=WINDOWS)
    parser.add_argument("--worker", nargs=2, metavar=("DIRECTORY", "WINDOW"))
    parser.add_argument("--phase", choices=("create", "first-restart", "second-restart"))
    args = parser.parse_args()
    if args.worker:
        worker(Path(args.worker[0]), args.worker[1], args.phase)
    else:
        for stage in (args.window,) if args.window else WINDOWS:
            with tempfile.TemporaryDirectory() as scratch:
                exercise(Path(scratch), stage)
