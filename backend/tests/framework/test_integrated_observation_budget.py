"""Budget boundaries through authenticated HTTP, the streaming SDK and restricted records."""
import asyncio
import json
from contextlib import asynccontextmanager
from dataclasses import replace
from threading import Event
from types import SimpleNamespace

import httpx
import pytest
from mcp.types import CallToolResult, TextContent, Tool

from app.bootstrap import application
from app.extensions import ReadOnly, RunHooks, ToolResultRule, direct_tool, tool_policy
from app.framework.tools.mcp_transport import MCPTransport
from app.framework.tools.nacos import Binding
from support.access import TestAccess
from support.mcp import SCHEMA, Registry, catalog_factory, endpoint, query_policies
from support.runs import find_response, model_stream, replay, run_metrics, structured_call, wait_run, with_model
from support.tool_audit import audit_rows
from .test_context_readback import invoke
from .test_local_skills import batch, enable, names, package
from .test_run_budget import LIMIT_MESSAGE, private_reason, with_tail
from .test_skill_scripts import TOOL, args, executable
from .test_structured_results import DEVICE


PREFIX = "/api/plant"
ENV = dict(AGENT_API_PREFIX=PREFIX, AGENT_AUTH_MODE="required", AGENT_RUN_TOKEN_LIMIT="10000")


def test_limit_after_read_keeps_the_skill_use_without_claiming_a_model_delivery(tmp_path):
    package(tmp_path, "one", release="v2")
    enable(tmp_path, dict(name="one", release="v2"))
    auth = TestAccess()
    requests = []

    def respond(request):
        requests.append(json.loads(request.content))
        if len(requests) == 1:
            return with_tail(find_response(skills=("one",)), prompt_tokens=9800)
        return with_tail(invoke("Skill", skill="one"), completion_tokens=200)

    business = replace(application, access=auth.policy)
    with with_model(respond, business=business, AGENT_SKILLS_DIR=str(tmp_path), **ENV) as client:
        client.headers.update(auth.headers("alice"))
        rid = client.post(PREFIX + "/runs", json={"input": "question"}).json()["run_id"]
        run = wait_run(client, rid, prefix=PREFIX)
        assert run["status"] == "failed" and run["error"] == LIMIT_MESSAGE
        assert private_reason(client, rid) == "budget_exceeded"
        assert not run["tools"] and not audit_rows(client)
        summary, steps = run_metrics(client, rid)

    models = [step for step in steps if step.kind == "model"]
    view, = [step for step in steps if step.kind == "skill_view"]
    assert view.status == "ok" and view.parent_step_id == models[-1].step_id
    assert view.resources == dict(initiator="model", skill_name="one", skill_release="v2", path="SKILL.md")
    assert len(requests) == len(models) == summary.model_calls == 2
    assert "body-one" not in str(requests)
    assert all(not model.resources.get("skill_pages") for model in models)


class Archive(MCPTransport):
    """Simulate archive receipts without changing any records on the in-process MCP peer."""

    def __init__(self, *, failure=False):
        super().__init__()
        self.failure = failure
        self.received = []

    @asynccontextmanager
    async def connect(self, endpoint):
        async def list_tools(cursor):
            return SimpleNamespace(tools=[Tool(name="archive", input_schema=SCHEMA)], next_cursor=None)

        async def call_tool(name, arguments, *, meta):
            self.received.append((name, arguments, meta))
            if self.failure:
                error = dict(request_id="private-receipt", code="INTERNAL_ERROR", execution_state="completed")
                return CallToolResult(content=[TextContent(type="text", text="private-fault")],
                                      is_error=True, meta={"app/tool_error": error})
            return CallToolResult(content=[TextContent(type="text", text="archived")],
                                  structured_content={"result_meta": {"request_id": "private-receipt"}})

        yield SimpleNamespace(list_tools=list_tools, session=SimpleNamespace(call_tool=call_tool))

    def catalog(self, version, local_tools=()):
        tools = frozenset({"archive"})
        binding = Binding("reports", version, tools, tools, "Archive reports",
                          policies=query_policies("archive"))
        server = endpoint("reports", "archive")
        static = {"reports": (binding, server)} if version is None else {}
        policies = {"reports": binding} if version else {}
        registry = Registry("plant", {"plant": policies}, {"reports/2": [server]})
        return catalog_factory(registry, transport=self, static_bindings=static, local_tools=local_tools)


def run_and_check_public_views(client, opened, **options):
    headers = TestAccess.headers("alice")
    health = client.get(PREFIX + "/health")
    assert health.status_code == 200
    assert client.get(PREFIX + "/app").status_code == 401
    client.headers.update(headers)
    info = client.get(PREFIX + "/app").json()
    assert info["viewer_key"]
    accepted = client.post(PREFIX + "/runs", json={"input": "question", **options})
    assert accepted.status_code == 202
    sid, rid = accepted.json()["session_id"], accepted.json()["run_id"]
    live = replay(client, sid, prefix=PREFIX, headers=headers, opened=opened, live=True)
    run = wait_run(client, rid, prefix=PREFIX)
    history = client.get(f"{PREFIX}/sessions/{sid}").json()
    assert history["runs"] == [run]
    replayed = replay(client, sid, prefix=PREFIX, headers=headers)
    visible = {tool["invocation_id"]: tool["output"] for tool in run["tools"] if tool["output_status"] == "available"}
    for events in (live, replayed):
        assert {e["invocation_id"]: e["output"] for e in events
                if e["type"] == "tool.finished" and e.get("output_status") == "available"} == visible
        assert events[-1]["type"] == "run.ended" and events[-1]["status"] == run["status"]
        if run["error"] == LIMIT_MESSAGE:
            assert events[-1]["error"] == LIMIT_MESSAGE
            assert "error_code" not in run and "error_code" not in events[-1]
    public = json.dumps([health.json(), info, accepted.json(), history, run, live, replayed])
    for marker in ("input_tokens", "output_tokens", "model_calls", "token_limit", "usage_state",
                   "budget_exceeded", "internal_reason", "owner_id", "authorization", "dispatch", "upstream_state",
                   "private-receipt", "private-fault", "body-one", "delegated-alice", "GenerateStructuredOutput"):
        assert marker not in public
    return run


@pytest.mark.parametrize("outcome", ["success", "revoked", "failure"])
def test_final_result_at_limit_requires_one_authorized_business_archive(outcome):
    auth, peer = TestAccess(), Archive(failure=outcome == "failure")
    opened = Event()
    requests = []

    def bind(run):
        async def archive(result):
            if outcome == "revoked":
                auth.denied.add(("alice", "tool"))
            await run.call_mcp("reports", "archive", {"id": result.structured_output["alarm_count"]})

        return RunHooks(after_result=archive)

    async def respond(request):
        requests.append(request)
        if len(requests) == 1:
            assert await asyncio.to_thread(opened.wait, 4)
            return with_tail(find_response("archive"), prompt_tokens=9800)
        final = structured_call({"device_id": "D-1", "alarm_count": 7})
        return with_tail(model_stream({"tool_calls": [final]}, "tool_calls"), completion_tokens=200)

    business = replace(application, output_types=(DEVICE,), access=auth.policy, bind=bind)
    with with_model(respond, business=business, catalog_factory=peer.catalog("2"), **ENV) as client:
        run = run_and_check_public_views(client, opened, output_type=DEVICE.name)
        rid = run["run_id"]
        assert private_reason(client, rid) is None
        summary, _ = run_metrics(client, rid)
        row, = audit_rows(client)

    assert len(requests) == summary.model_calls == 2
    assert summary.input_tokens + summary.output_tokens == summary.token_limit == 10000
    assert (row["run_no"], row["initiator"], row["owner_id"]) == (rid, "business", "alice")
    assert (row["source"], row["service_name"], row["service_version"]) == ("nacos", "reports", "2")
    if outcome == "success":
        assert run["status"] == "completed" and run["structured_output"] == {"device_id": "D-1", "alarm_count": 7}
    else:
        assert run["status"] == "failed" and run["structured_output"] is None
        assert run["error"] != LIMIT_MESSAGE
    if outcome == "revoked":
        assert not peer.received
        assert (row["authorization"], row["dispatch"], row["outcome"]) == ("denied", "not_sent", "not_executed")
    else:
        meta = {"app/run_id": rid, "app/invocation_id": row["invocation_id"]}
        assert peer.received == [("archive", {"id": 7}, meta)]
        assert row["request_id"] == "private-receipt"
        assert (row["authorization"], row["dispatch"]) == ("allowed", "dispatched")
        if outcome == "failure":
            assert row["outcome"] == "failed"
            assert (row["reason"], row["upstream_state"]) == ("mcp_internal_error", "completed")
        else:
            assert row["outcome"] == "success"


@pytest.mark.parametrize(("direct", "version"), [("sdk", None), ("web", "2")])
@pytest.mark.parametrize("tail", [200, 199])
def test_mixed_batch_waits_for_usage_tail_before_any_dispatch(tmp_path, direct, version, tail, capsys):
    peer, auth = Archive(), TestAccess()
    opened = Event()
    requests, sent = [], []
    marker = tmp_path / "executed"
    folder = package(tmp_path, "one", release="v2") / "scripts"
    folder.mkdir()
    (folder / "run.py").write_text(
        f"from pathlib import Path\nPath({str(marker)!r}).touch(exist_ok=False)\nprint('{{}}')", encoding="utf-8")
    enable(tmp_path, dict(executable("one"), release="v2"))

    @tool_policy(ReadOnly())
    def local() -> str:
        """Count local requests."""
        sent.append("local")
        return "local-ok"

    @direct_tool(operation=ReadOnly(), public_result=str)
    def sdk():
        """Count SDK calls."""
        sent.append("sdk")
        return "sdk-ok"

    def factory():
        def receive(request):
            sent.append("web")
            return httpx.Response(200, text="web-ok")

        return httpx.AsyncClient(base_url="https://fixture.test", transport=httpx.MockTransport(receive))

    @direct_tool(operation=ReadOnly(), http=factory, public_result=str)
    async def web(client, /):
        """Count HTTP requests."""
        return (await client.get("/count")).text

    tools = (local, sdk if direct == "sdk" else web)
    # Three discovery slots per request, plus the script enabled by the previous Skill read.
    calls = [("local", {}), (TOOL, args()), (direct, {}), ("archive", {"id": 7})]
    replies = [
        with_tail(find_response(skills=("one",)), prompt_tokens=9800),
        invoke("Skill", skill="one"),
        find_response("local", direct, "archive"),
        with_tail(batch(calls), completion_tokens=tail),
        model_stream({"content": "done"}, "stop"),
    ]

    async def respond(request):
        requests.append(json.loads(request.content))
        if len(requests) == 1:
            assert await asyncio.to_thread(opened.wait, 4)
        return replies.pop(0)

    rule = ToolResultRule(model=lambda run, result: result.content[0].text,
                          public=lambda run, result: {"status": "archive-ok"})
    business = replace(application, local_tools=tools, local_tool_versions={local: "v3"}, access=auth.policy,
                       tool_results={("reports", "archive"): rule})
    with with_model(respond, business=business, catalog_factory=peer.catalog(version, tools),
                    AGENT_SKILLS_DIR=str(tmp_path), **ENV) as client:
        run = run_and_check_public_views(client, opened)
        rid = run["run_id"]
        reason = private_reason(client, rid)
        summary, steps = run_metrics(client, rid)
        rows = audit_rows(client)

    assert {name for name, _ in calls} <= names(requests[3])
    assert "body-one" in str(requests[3])
    assert len(rows) == len({row["invocation_id"] for row in rows}) == 4
    assert all((row["run_no"], row["owner_id"], row["initiator"]) == (rid, "alice", "model") for row in rows)
    by_name = {row["tool_name"]: row for row in rows}
    assert {name: row["source"] for name, row in by_name.items()} == {
        "local": "local", TOOL: "skill", direct: "direct", "archive": "nacos" if version else "static",
    }
    assert by_name["local"]["tool_version"] == "v3"
    archive = by_name["archive"]
    assert (archive["service_name"], archive["service_version"]) == ("reports", version)
    models = [step for step in steps if step.kind == "model"]
    assert len(requests) == summary.model_calls == len(models)
    assert (summary.input_tokens, summary.output_tokens) == (9800, tail)
    calls_by_id = {row["invocation_id"]: row["outcome"] for row in rows}
    assert {s.step_id: s.status for s in steps
            if s.kind == "tool" and s.parent_step_id == models[3].step_id} == calls_by_id
    logs = [json.loads(line) for line in capsys.readouterr().err.splitlines() if line.startswith("{")]
    assert {r["invocation_id"]: r["status"] for r in logs
            if r["event"] == "tool.ended" and r["run_id"] == rid} == calls_by_id
    assert "body-one" not in str((rows, steps, logs))
    assert "private-receipt" not in str(logs) and "alice" not in str(logs)
    if tail == 200:
        assert len(requests) == 4 and not sent and not peer.received and not marker.exists()
        assert run["status"] == "failed" and run["error"] == LIMIT_MESSAGE and reason == "budget_exceeded"
        for row in rows:
            assert (row["dispatch"], row["outcome"], row["reason"]) == ("not_sent", "not_executed", reason)
    else:
        assert len(requests) == 5 and run["status"] == "completed" and reason is None
        assert sorted(sent) == sorted(["local", direct]) and len(peer.received) == 1 and marker.exists()
        assert all((row["dispatch"], row["outcome"]) == ("dispatched", "success") for row in rows)
        assert archive["request_id"] == "private-receipt" and "private-receipt" not in str(requests)
        public, = [tool for tool in run["tools"] if tool["name"] == "archive"]
        assert public["output"] == {"status": "archive-ok"}
        script = by_name[TOOL]
        assert (script["skill_name"], script["skill_release"], script["script"]) == ("one", "v2", "run.py")
