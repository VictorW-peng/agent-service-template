"""Structured final results combined with filtered business tools (ticket 04: C08)."""
import json
from contextlib import asynccontextmanager
from dataclasses import replace
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from pydantic import BaseModel, ConfigDict

from app.bootstrap import application
from app.extensions import ContextPolicy, Keep, OutputType, ReadOnly, RunHooks, ToolResultRule, direct_tool, tool_policy
from support.runs import find_first, model_stream, replay, structured_call, wait_run, with_model


PRIVATE = "private-detail-marker-"
RECORDS = tuple(
    {"id": index, "level": "high" if index % 3 == 0 else "low", "detail": PRIVATE + str(index)}
    for index in range(1, 13)
)
PUBLIC_ITEMS = [{"id": 11, "level": "low"}, {"id": 12, "level": "high"}]
EXPECTED = {"total": 12, "high": 4, "note": "aggregate-complete"}


class Report(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    total: int
    high: int
    note: str


TOTALS = (Keep(scope="session", fields=("/total", "/high")),)
REPORT = OutputType(name="report", description="记录报告", schema=Report, retain=TOTALS)


class Reference(BaseModel):
    model_config = ConfigDict(strict=True, frozen=True, extra="forbid")
    id: str


def observe_sources(sources):
    async def authorize(request, reference):
        async def recheck(target):
            sources.add(target.source)
            return True
        return recheck
    return ContextPolicy(Reference, authorize)


def tool_call(name, arguments, call_id):
    return {"index": 0, "id": call_id, "type": "function",
            "function": {"name": name, "arguments": json.dumps(arguments)}}


def model_stats(run, records):
    return {"total": len(records), "high": sum(1 for item in records if item["level"] == "high"),
            "checksum": sum(item["id"] for item in records)}


def public_items(run, records):
    return {"items": [{"id": item["id"], "level": item["level"]} for item in records[-2:]]}


def text(messages):
    return str(messages)


class StructuredToolIntegrationTests(TestCase):
    """C08: one structured delivery over several business tool adapters."""

    def assert_structured_run(self, client, run, sid, *, tools, expected, archived):
        self.assertEqual(run["status"], "completed")
        self.assertEqual(run["output_type"], "report")
        self.assertEqual(run["structured_output"], expected)
        self.assertEqual(run["answer"], "先汇总统计。")
        session = client.get("/api/sessions/" + sid).json()
        self.assertEqual(session["runs"][-1], run)
        self.assertEqual(session["context_head_run_id"], run["run_id"])
        self.assertEqual([item.structured_output for item in archived], [expected])
        self.assertEqual(archived[0].output_type, "report")
        self.assertEqual(archived[0].answer, run["answer"])
        self.assertEqual({item["name"] for item in run["tools"]}, tools)
        for item in run["tools"]:
            self.assertEqual(item["status"], "success")
            self.assertEqual(item["output_status"], "available")
        events = replay(client, sid)
        names = {event["name"] for event in events if event["type"] in ("tool.started", "tool.finished")}
        self.assertEqual(names, tools)
        self.assertEqual([event for event in events if event["type"] == "tool.output"], [])
        finished = [event for event in events if event["type"] == "tool.finished"]
        self.assertEqual(len(finished), len(tools))
        public = {item["name"]: (item["output_status"], item["output"]) for item in run["tools"]}
        self.assertEqual({item["name"]: (item["output_status"], item["output"]) for item in finished}, public)
        for blob in (run, session, events):
            self.assertNotIn("GenerateStructuredOutput", json.dumps(blob, ensure_ascii=False))
            self.assertNotIn("Structured Output Requirement", json.dumps(blob, ensure_ascii=False))
            self.assertNotIn("ValidationError", json.dumps(blob, ensure_ascii=False))
            self.assertNotIn(PRIVATE, json.dumps(blob, ensure_ascii=False))
        info = client.get("/api/app").json()
        self.assertEqual(info["output_types"], [{"name": "report", "description": "记录报告"}])
        self.assertNotIn("GenerateStructuredOutput", [item["name"] for item in info["tools"]])
        self.assertTrue(tools <= {item["name"] for item in info["tools"]})
        return events

    def test_structured_run_combines_local_and_nacos_mcp_tools(self):
        from app.framework.tools.nacos import Binding
        from mcp.types import CallToolResult, TextContent, Tool
        from support.mcp import Registry, catalog_factory, endpoint, query_policies

        @tool_policy(ReadOnly())
        def local_records():
            """Return the complete approved records."""
            return [dict(item) for item in RECORDS]

        binding = Binding("records", "1", None, None, "Records", policies=query_policies("read"))
        remote = endpoint("records/1", "read")
        registry = Registry("records", {"records": {"records": binding}}, {"records/1": [remote]})
        calls, requests, archived = [], [], []
        sources, selections = set(), []

        def select_local(run, records):
            selections.append("local")
            return model_stats(run, records)

        def connect(endpoint_):
            @asynccontextmanager
            async def opened():
                async def list_tools(cursor):
                    tools = [Tool(name="read", input_schema=remote.schemas["read"])]
                    return SimpleNamespace(tools=tools, next_cursor=None)
                async def call_tool(name, arguments, *, meta):
                    calls.append((name, arguments))
                    return CallToolResult(
                        content=[TextContent(type="text", text="supplement " + PRIVATE + "supplement")],
                        is_error=False, structured_content={"records": [dict(item) for item in RECORDS]})
                yield SimpleNamespace(list_tools=list_tools, session=SimpleNamespace(call_tool=call_tool))
            return opened()

        @find_first("local_records", "read")
        def respond(request):
            body = json.loads(request.content)
            requests.append(body)
            if len(requests) == 1:
                calls_arg = [tool_call("local_records", {}, "local-1"),
                             tool_call("read", {"id": 1}, "mcp-1")]
                calls_arg[1]["index"] = 1
                return model_stream({"role": "assistant", "content": "先汇总统计。",
                                     "tool_calls": calls_arg}, "tool_calls")
            return model_stream({"role": "assistant", "tool_calls": [
                structured_call(EXPECTED)]}, "tool_calls")

        def select_remote(run, result):
            selections.append("mcp")
            self.assertEqual([item.text for item in result.content][0], "supplement " + PRIVATE + "supplement")
            return model_stats(run, result.structured_content["records"])

        def public_remote(run, result):
            return {"items": [{"id": item["id"]} for item in result.structured_content["records"][-1:]]}

        def bind(run):
            if run.output_type != "report":
                return RunHooks()
            async def save(result):
                archived.append(result)
            return RunHooks(after_result=save)

        business = replace(
            application,
            output_types=(REPORT,), context=observe_sources(sources),
            local_tools=(local_records,),
            tool_results={
                local_records: ToolResultRule(model=select_local, public=public_items, retain=TOTALS),
                ("records", "read"): ToolResultRule(model=select_remote, public=public_remote, retain=TOTALS),
            },
            bind=bind,
        )
        factory = catalog_factory(registry, recovery_interval=30, local_tools=(local_records,))
        with patch("app.framework.tools.mcp_transport.MCPTransport.connect", staticmethod(connect)):
            with with_model(respond, data_id="records", catalog_factory=factory, business=business) as client:
                created = client.post("/api/runs", json={"input": "统计", "output_type": "report"}).json()
                run = wait_run(client, created["run_id"])
                events = self.assert_structured_run(client, run, created["session_id"],
                                                    tools={"local_records", "read"}, expected=EXPECTED,
                                                    archived=archived)
        self.assertCountEqual(selections, ["local", "mcp"])
        self.assertEqual(sources, {("local", "local_records"), ("mcp", "records", "read")})
        by_name = {item["name"]: item for item in run["tools"]}
        self.assertEqual(by_name["local_records"]["output"], {"items": PUBLIC_ITEMS})
        self.assertEqual(by_name["read"]["output"], {"items": [{"id": 12}]})
        self.assertEqual(calls, [("read", {"id": 1})])
        second = text(requests[-1]["messages"])
        for stats in ('"total":12', '"high":4', '"checksum":78'):
            self.assertIn(stats, second)
        self.assertEqual(second.count('"checksum":78'), 2)
        for request in requests:
            self.assertNotIn(PRIVATE, text(request["messages"]))
        requested = [item["function"]["name"] for item in requests[0]["tools"]]
        self.assertIn("GenerateStructuredOutput", requested)
        self.assertIn("local_records", requested)
        self.assertIn("read", requested)
        self.assertNotIn("supplement", json.dumps([run, events], ensure_ascii=False))

    def test_structured_run_combines_direct_and_static_mcp_tools(self):
        from app.framework.tools.nacos import Binding
        from mcp.types import CallToolResult, TextContent, Tool
        from support.mcp import Registry, catalog_factory, endpoint, query_policies

        @direct_tool(operation=ReadOnly(), timeout=10)
        async def direct_records():
            """Return the complete approved records."""
            return [dict(item) for item in RECORDS]

        binding = Binding("records", "1", None, None, "Records", policies=query_policies("read"))
        remote = endpoint("records/1", "read")
        registry = Registry("none", {}, {})
        calls, requests, archived = [], [], []
        sources, selections = set(), []

        def select_local(run, records):
            selections.append("local")
            return model_stats(run, records)

        def connect(endpoint_):
            @asynccontextmanager
            async def opened():
                async def list_tools(cursor):
                    return SimpleNamespace(
                        tools=[Tool(name="read", input_schema=remote.schemas["read"])], next_cursor=None)
                async def call_tool(name, arguments, *, meta):
                    calls.append((name, arguments))
                    return CallToolResult(
                        content=[TextContent(type="text", text="supplement " + PRIVATE)],
                        is_error=False, structured_content={"records": [dict(item) for item in RECORDS]})
                yield SimpleNamespace(list_tools=list_tools, session=SimpleNamespace(call_tool=call_tool))
            return opened()

        @find_first("direct_records", "read")
        def respond(request):
            body = json.loads(request.content)
            requests.append(body)
            if len(requests) == 1:
                calls_arg = [tool_call("direct_records", {}, "direct-1"),
                             tool_call("read", {"id": 2}, "mcp-1")]
                calls_arg[1]["index"] = 1
                return model_stream({"role": "assistant", "content": "先汇总统计。",
                                     "tool_calls": calls_arg}, "tool_calls")
            return model_stream({"role": "assistant", "tool_calls": [
                structured_call(EXPECTED)]}, "tool_calls")

        def select_remote(run, result):
            selections.append("mcp")
            return model_stats(run, result.structured_content["records"])

        def public_remote(run, result):
            return {"items": [{"id": item["id"]} for item in result.structured_content["records"][-1:]]}

        def bind(run):
            if run.output_type != "report":
                return RunHooks()
            async def save(result):
                archived.append(result)
            return RunHooks(after_result=save)

        business = replace(
            application,
            output_types=(REPORT,), context=observe_sources(sources),
            local_tools=(direct_records,),
            tool_results={
                direct_records: ToolResultRule(model=select_local, public=public_items, retain=TOTALS),
                ("records", "read"): ToolResultRule(model=select_remote, public=public_remote, retain=TOTALS),
            },
            bind=bind,
        )
        fixed = replace(binding, version=None, tools=frozenset({"read"}), model_tools=frozenset({"read"}))
        factory = catalog_factory(registry, recovery_interval=30, local_tools=(direct_records,),
                                  static_bindings={"records": (fixed, remote)})
        with patch("app.framework.tools.mcp_transport.MCPTransport.connect", staticmethod(connect)):
            with with_model(respond, data_id="none", catalog_factory=factory, business=business) as client:
                created = client.post("/api/runs", json={"input": "统计", "output_type": "report"}).json()
                run = wait_run(client, created["run_id"])
                events = self.assert_structured_run(client, run, created["session_id"],
                                                    tools={"direct_records", "read"}, expected=EXPECTED,
                                                    archived=archived)
        self.assertCountEqual(selections, ["local", "mcp"])
        self.assertEqual(sources, {("local", "direct_records"), ("mcp", "records", "read")})
        by_name = {item["name"]: item for item in run["tools"]}
        self.assertEqual(by_name["direct_records"]["output"], {"items": PUBLIC_ITEMS})
        self.assertEqual(by_name["read"]["output"], {"items": [{"id": 12}]})
        self.assertEqual(calls, [("read", {"id": 2})])
        second = text(requests[-1]["messages"])
        for stats in ('"total":12', '"high":4', '"checksum":78'):
            self.assertIn(stats, second)
        self.assertEqual(second.count('"checksum":78'), 2)
        for request in requests:
            self.assertNotIn(PRIVATE, text(request["messages"]))
