import asyncio
import json
from contextlib import AsyncExitStack, asynccontextmanager, contextmanager, nullcontext
from dataclasses import replace
from threading import Event
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

import httpx
from mcp.types import CallToolResult, TextContent, Tool

from app.tools.catalog import ToolCallError, open_catalog
from app.tools.nacos import Binding, Endpoint, RegistryError
from test_runs import model_stream, wait_run, with_model, replay


SCHEMA = {"type": "object", "properties": {"id": {"type": "integer"}}, "required": ["id"]}
EQUIPMENT = Binding("equipment", "1.2", None, None, "设备状态")
ORDERS = Binding("orders", "2", None, None, "工单")


class Registry:
    namespace = "plant"
    configured = True

    def __init__(self, data_id, policies, endpoints):
        self.data_id = data_id
        self.policies = policies
        self.endpoints = endpoints
        self.listeners = {}
        self.discovered = []

    def watch(self, key, callback):
        self.listeners[key] = callback
        handle = AsyncExitStack()
        handle.callback(self.listeners.pop, key)
        return handle

    async def watch_bindings(self, on_change):
        return self.watch(self.data_id, on_change)

    async def watch_service(self, key, on_change):
        return self.watch(key, on_change)

    async def read_bindings(self):
        policy = self.policies.get(self.data_id, {})
        if isinstance(policy, RegistryError):
            raise policy
        return policy.copy()

    async def resolve(self, binding):
        key = f"{binding.name}/{binding.version}"
        self.discovered.append(key)
        endpoints = self.endpoints.get(key)
        if not endpoints:
            raise RegistryError("missing version", retryable=True)
        if isinstance(endpoints, RegistryError):
            raise endpoints
        return endpoints


def endpoint(path, *names):
    return Endpoint(f"https://fixture.test/{path}", "streamable_http",
                    {"Authorization": "private-test-key"}, dict.fromkeys(names, SCHEMA))


async def wait_for_tools(catalog, *names):
    async with asyncio.timeout(2):
        while True:
            run = await catalog.for_run("observe")
            if run.remote_model_names == set(names):
                return run
            await asyncio.sleep(0)


class AcceptanceTests(TestCase):
    def setUp(self):
        self.policies = {"general": {"equipment": EQUIPMENT},
                         "limited": {"equipment": replace(EQUIPMENT, tools=frozenset({"status"}))}}
        self.endpoints = {"equipment/1.2": [endpoint("equipment/1.2", "status", "alarms")],
                          "orders/2": [endpoint("orders/2", "order")]}
        self.listed = {key: group[0].schemas.copy() for key, group in self.endpoints.items()}
        self.calls = []
        self.visible = []
        self.failed_calls = set()
        self.offline = set()

    @asynccontextmanager
    async def connect(self, endpoint):
        key = httpx.URL(endpoint.url).path.lstrip("/")
        if key in self.offline:
            raise ConnectionError()

        async def list_tools(cursor):
            tools = [Tool(name=n, input_schema=schema) for n, schema in self.listed[key].items()]
            return SimpleNamespace(tools=tools, next_cursor=None)

        async def call_tool(name, arguments):
            self.calls.append((key, name, arguments))
            failed = name in self.failed_calls
            text = "upstream detail" if failed else f"{key}/{name} {arguments['id']}"
            return CallToolResult(content=[TextContent(type="text", text=text)], is_error=failed,
                                  structured_content=getattr(self, "structured_result", None))
        yield SimpleNamespace(list_tools=list_tools, session=SimpleNamespace(call_tool=call_tool))

    def model_response(self, request):
        payload = json.loads(request.content)
        history = payload["messages"]
        if history[-1]["role"] == "tool":
            answer = " ".join(json.dumps(m["content"], ensure_ascii=False) for m in history if m["role"] == "tool")
            return model_stream({"role": "assistant", "content": answer}, "stop")
        self.visible.append({t["function"]["name"] for t in payload.get("tools", [])})
        names = self.requested_tools
        calls = [{"index": i, "id": f"call-{i}", "type": "function",
                  "function": {"name": name, "arguments": '{"id":7}'}}
                 for i, name in enumerate(names)]
        return model_stream({"role": "assistant", "tool_calls": calls}, "tool_calls")

    @contextmanager
    def agent(self, data_id, *, respond=None, recovery_interval=30, **timeouts):
        self.registry = Registry(data_id, self.policies, self.endpoints)

        def catalog():
            return open_catalog(registry=nullcontext(self.registry), recovery_interval=recovery_interval, **timeouts)
        with patch("app.tools.mcp_transport.MCPTransport.connect", staticmethod(self.connect)):
            with with_model(respond or self.model_response, data_id=data_id, catalog_factory=catalog) as client:
                yield client

    def ask(self, client, question, stream=False, *, requested_tools=None):
        self.requested_tools = requested_tools if requested_tools is not None else question.split()
        response = client.post("/api/runs", json={"input": question})
        self.assertEqual(response.status_code, 202, response.text)
        ids = response.json()
        run = wait_run(client, ids["run_id"])
        self.assertEqual(run["status"], "completed", run)
        if stream:
            events = replay(client, ids["session_id"])
            return "".join(e["text"] for e in events if e["type"] == "answer.delta")
        return run["answer"]

    def test_mixed_tools_preserve_structured_mcp_result_and_local_text(self):
        def format_id(id: int) -> str:
            """Format a test record identifier."""
            return f"T-{id}"

        self.structured_result = {"machine": 7, "active": True}
        with self.agent("general", local_tools=[format_id]) as client:
            self.requested_tools = ["status", "format_id"]
            ids = client.post("/api/runs", json={"input": "mixed tools"}).json()
            run = wait_run(client, ids["run_id"])
            self.assertEqual(run["status"], "completed", run)
            self.assertEqual(self.visible[-1], {"format_id", "status", "alarms"})
            calls = {tool["name"]: tool for tool in run["tools"]}
            self.assertEqual((calls["status"]["source"], calls["status"]["output"]), ("mcp", self.structured_result))
            self.assertEqual((calls["format_id"]["source"], calls["format_id"]["output"]), ("local", "T-7"))
            finished = [e for e in replay(client, ids["session_id"]) if e["type"] == "tool.finished"]
            self.assertEqual(next(e for e in finished if e["name"] == "status")["output"], self.structured_result)

    def test_unregistered_call_and_local_execution_have_distinct_audits(self):
        def lookup(id: int) -> str:
            """Find a local identifier."""
            return str(id)

        self.failed_calls.add("alarms")
        with self.agent("general", local_tools=[lookup]) as client, self.assertLogs("uvicorn.error.mcp_audit", "INFO") as logs:
            self.requested_tools = ["lookup", "absent", "alarms"]
            ids = client.post("/api/runs", json={"input": "inspect"}).json()
            run = wait_run(client, ids["run_id"])
            self.assertEqual(run["status"], "completed", run)
            self.assertEqual(self.calls, [("equipment/1.2", "alarms", {"id": 7})])
            expected = {"lookup": ("local", "success"), "absent": ("unknown", "denied"), "alarms": ("mcp", "failed")}
            self.assertCountEqual([t["name"] for t in run["tools"]], expected)
            for t in run["tools"]:
                source, outcome = expected[t["name"]]
                self.assertEqual(t["source"], source)
                records = [line for line in logs.output if "invocation_id=" + t["invocation_id"] in line]
                self.assertEqual(len(records), 2)
                self.assertIn("status=" + outcome, records[1])
                self.assertIn("initiator=model source=" + source, records[1])

    def test_version_switch_and_rollback_are_isolated_by_data_id(self):
        async def switch():
            other = Registry("limited", self.policies, self.endpoints)
            async with open_catalog(registry=nullcontext(other)) as catalog:
                await self.registry.listeners["general"]()
                await wait_for_tools(client.app.state.catalog, "status", "events")
                run = await catalog.for_run("limited")
                self.assertEqual(run.remote_model_names, {"status"})
                result = await run.call("equipment", "status", {"id": 5})
                self.assertEqual(result.content[0].text, "equipment/1.2/status 5")
                self.assertEqual(set(other.discovered), {"equipment/1.2"})

        with self.agent("general") as client:
            self.assertEqual(self.registry.discovered, ["equipment/1.2"])
            self.assertIn("equipment/1.2/alarms 7", self.ask(client, "alarms"))
            self.assertEqual(self.visible[-1], {"status", "alarms"})
            self.endpoints["equipment/1.3"] = [endpoint("equipment/1.2", "status", "events")]
            self.listed["equipment/1.2"]["events"] = SCHEMA
            self.assertIn("equipment/1.2/status 7", self.ask(client, "status"))
            self.assertNotIn("events", self.visible[-1])
            self.policies["general"] = {"equipment": replace(EQUIPMENT, version="1.3")}
            client.portal.call(switch)
            self.assertNotIn(("plant", "equipment", "1.2"), self.registry.listeners)
            with self.assertLogs("uvicorn.error.mcp_audit", "INFO") as logs:
                self.assertIn("equipment/1.2/events 7", self.ask(client, "events"))
            self.assertEqual(self.visible[-1], {"status", "events"})
            self.assertIn("version=1.3 tool=events status=success", " ".join(logs.output))

            self.policies["general"] = {"equipment": EQUIPMENT}
            client.portal.call(self.registry.listeners["general"])
            client.portal.call(wait_for_tools, client.app.state.catalog, "status", "alarms")
            self.assertIn("equipment/1.2/alarms 7", self.ask(client, "alarms"))
            self.assertNotIn(("plant", "equipment", "1.3"), self.registry.listeners)
            changed = self.registry.listeners[("plant", "equipment", "1.2")]
            self.endpoints["equipment/1.2"] = [endpoint("new-replica", "status")]
            self.listed["new-replica"] = {"status": SCHEMA}
            client.portal.call(changed)
            client.portal.call(wait_for_tools, client.app.state.catalog, "status")
            self.assertIn("new-replica/status 7", self.ask(client, "status"))
        self.assertEqual(self.registry.listeners, {})

    def test_add_remove_clear_delete_and_republish_on_the_same_client(self):
        async def publish(policy, *names):
            if policy is None:
                del self.policies["general"]
            else:
                self.policies["general"] = policy
            await self.registry.listeners["general"]()
            await wait_for_tools(client.app.state.catalog, *names)

        with self.agent("general") as client:
            for policy, names in [
                ({"equipment": EQUIPMENT, "orders": ORDERS}, {"status", "alarms", "order"}),
                ({"orders": ORDERS}, {"order"}),
                ({}, set()),
                ({"equipment": EQUIPMENT}, {"status", "alarms"}),
                (None, set()),
                ({"orders": ORDERS}, {"order"}),
            ]:
                with self.subTest(policy=policy):
                    client.portal.call(publish, policy, *names)
                    self.calls.clear()
                    self.ask(client, "status alarms order")
                    self.assertEqual(self.visible[-1], names)
                    self.assertCountEqual([name for _, name, _ in self.calls], names)

    def test_next_run_restores_only_registered_and_compatible_tools(self):
        self.endpoints["equipment/1.2"] = [endpoint("equipment/1.2", "status", "alarms", "events")]
        with self.agent("general") as client:
            self.ask(client, "status alarms")
            self.assertEqual(self.visible[-1], {"status", "alarms"})
            self.listed["equipment/1.2"].update(events=SCHEMA, extra=SCHEMA, alarms={"type": "object"})
            self.calls.clear()
            with self.assertLogs("app.tools.catalog", level="WARNING") as logs:
                answer = self.ask(client, "events status extra alarms")
            self.assertEqual(self.visible[-1], {"status", "events"})
            self.assertCountEqual([name for _, name, _ in self.calls], ["status", "events"])
            self.assertIn("equipment/1.2/events 7", answer)
            for name in ("extra", "alarms"):
                self.assertTrue(any("mismatch" in line and f"tool={name}" in line for line in logs.output))

    def test_model_subset_does_not_limit_business_calls(self):
        binding = replace(EQUIPMENT, tools=frozenset({"status", "alarms"}), model_tools=frozenset({"alarms"}))
        self.policies["workflow"] = {"equipment": binding}

        async def workflow(run_id):
            run = await client.app.state.catalog.for_run(run_id)
            result = await run.call("equipment", "status", {"id": 8})
            self.assertEqual(result.content[0].text, "equipment/1.2/status 8")
            for name, args in [("extra", {"id": 8}), ("status", {"id": "8"})]:
                with self.assertRaises(ToolCallError):
                    await run.call("equipment", name, args)

        with self.agent("workflow") as client, self.assertLogs("uvicorn.error.mcp_audit", level="INFO") as logs:
            self.requested_tools = ["status", "alarms"]
            response = client.post("/api/runs", json={"input": "设备巡检"})
            self.assertEqual(response.status_code, 202, response.text)
            run_id = response.json()["run_id"]
            run = wait_run(client, run_id)
            self.assertEqual(run["status"], "completed")
            self.assertEqual(len({t["invocation_id"] for t in run["tools"]}), 2)
            for tool in run["tools"]:
                self.assertEqual((tool["initiator"], tool["source"]), ("model", "mcp"))
                records = [line for line in logs.output if "invocation_id=" + tool["invocation_id"] in line]
                self.assertEqual(len(records), 2, records)
                self.assertIn("phase=started", records[0])
                self.assertIn("status=" + ("denied" if tool["name"] == "status" else "success"), records[1])
            client.portal.call(workflow, run_id)
            self.assertEqual(self.visible[-1], {"alarms"})
            self.assertCountEqual(self.calls, [("equipment/1.2", "status", {"id": 8}),
                                         ("equipment/1.2", "alarms", {"id": 7})])
            for source, tool, status in [("business", "status", "success"), ("model", "status", "denied"),
                                         ("model", "alarms", "success")]:
                audit = f"run={run_id} initiator={source} source=mcp service=equipment version=1.2 tool={tool} status={status}"
                self.assertTrue(any(audit in line for line in logs.output), logs.output)

    def test_selected_tool_obeys_model_then_business_revocation(self):
        async def revoke_after_selection(request):
            response = self.model_response(request)
            if json.loads(request.content)["messages"][-1]["role"] == "user":
                self.policies["general"] = {"equipment": replace(EQUIPMENT, model_tools=frozenset())}
                await self.registry.listeners["general"]()
                await wait_for_tools(client.app.state.catalog)
            return response

        with self.agent("general", respond=revoke_after_selection) as client:
            previous = client.portal.call(client.app.state.catalog.for_run, "existing-workflow")
            with self.assertLogs("uvicorn.error.mcp_audit", "INFO") as audit:
                self.ask(client, "status")
            self.assertIn("status", self.visible[-1])
            self.assertIn("initiator=model source=mcp service=equipment version=1.2 tool=status status=denied", " ".join(audit.output))
            self.assertEqual(self.calls, [])
            result = client.portal.call(previous.call, "equipment", "status", {"id": 8})
            self.assertEqual(result.content[0].text, "equipment/1.2/status 8")

            self.policies["general"] = {"equipment": replace(EQUIPMENT, tools=frozenset({"alarms"}))}
            client.portal.call(self.registry.listeners["general"])
            client.portal.call(wait_for_tools, client.app.state.catalog, "alarms")
            with self.assertRaises(ToolCallError):
                client.portal.call(previous.call, "equipment", "status", {"id": 9})
            self.assertEqual(self.calls, [("equipment/1.2", "status", {"id": 8})])

    def test_unavailable_equipment_preserves_orders_and_recovers_in_background(self):
        recovered = Event()
        self.policies["general"]["orders"] = ORDERS
        self.offline.add("equipment/1.2")
        connect = self.connect

        @asynccontextmanager
        async def observe_recovery(endpoint):
            async with connect(endpoint) as session:
                if endpoint.url.endswith("equipment/1.2"):
                    recovered.set()
                yield session

        def respond(request):
            messages = json.loads(request.content)["messages"]
            if self.offline and "设备与工单" in json.dumps(messages, ensure_ascii=False):
                self.assertIn("设备状态", json.dumps(messages[0]["content"], ensure_ascii=False))
                if messages[-1]["role"] == "tool":
                    self.assertIn("orders/2/order 7", str(messages[-1]["content"]))
                    return model_stream({"role": "assistant", "content": "工单 7 已查到，设备状态无法核实。"}, "stop")
            return self.model_response(request)

        with patch.object(self, "connect", observe_recovery), self.assertLogs("app.tools.catalog", "WARNING") as logs:
            with self.agent("general", respond=respond, recovery_interval=0.05) as client:
                self.assertEqual(self.ask(client, "设备与工单", requested_tools=["order"]), "工单 7 已查到，设备状态无法核实。")
                self.assertEqual(self.visible[-1], {"order"})
                self.assertIn("orders/2/order 7", self.ask(client, "order"))
                self.offline.clear()
                self.assertTrue(recovered.wait(2))
                self.assertIn("equipment/1.2/status 7", self.ask(client, "status"))
        self.assertTrue(any("service=equipment version=1.2 reason=ConnectionError" in line for line in logs.output))

    def test_same_version_discovery_skips_stalled_instance(self):
        self.endpoints["equipment/1.2"].insert(0, endpoint("stalled", "status"))
        connect = self.connect
        visited = []

        @asynccontextmanager
        async def replicas(candidate):
            self.assertEqual(candidate.headers, {"Authorization": "private-test-key"})
            visited.append(httpx.URL(candidate.url).path)
            if candidate.url.endswith("/stalled"):
                await asyncio.Event().wait()
            async with connect(candidate) as session:
                yield session

        with patch.object(self, "connect", replicas), self.agent("general", discovery_timeout=0.3) as client:
            self.assertIn("equipment/1.2/status 7", self.ask(client, "status"))
            self.assertIn("/stalled", visited)
            self.assertEqual(self.calls, [("equipment/1.2", "status", {"id": 7})])

    def test_missing_pinned_version_recovers_without_retrying_denied_service(self):
        self.policies["general"]["orders"] = ORDERS
        self.endpoints["orders/2"] = RegistryError("denied")
        equipment = self.endpoints.pop("equipment/1.2")
        with self.agent("general", recovery_interval=0.02) as client:
            self.assertGreaterEqual(self.registry.discovered.count("equipment/1.2"), 1)
            self.endpoints["equipment/1.2"] = equipment
            client.portal.call(wait_for_tools, client.app.state.catalog, "status", "alarms")
            self.assertIn("equipment/1.2/status 7", self.ask(client, "status"))
            self.assertEqual(self.registry.discovered.count("orders/2"), 1)
            self.assertEqual(self.calls, [("equipment/1.2", "status", {"id": 7})])

    def test_stalled_tool_relisting_or_execution_preserves_verified_order(self):
        self.policies["general"]["orders"] = ORDERS
        connect = self.connect

        for stream, stage in [(False, "list_tools"), (True, "call_tool")]:
            self.visible.clear()

            @asynccontextmanager
            async def stalls(endpoint):
                async with connect(endpoint) as session:
                    if self.visible and endpoint.url.endswith("/equipment/1.2"):
                        async def stalled(*args, **kwargs):
                            await asyncio.Event().wait()

                        setattr(session if stage == "list_tools" else session.session, stage, stalled)
                    yield session

            with self.subTest(stream=stream, stage=stage), patch.object(self, "connect", stalls):
                with self.agent("general", call_timeout=0.06) as client:
                    answer = self.ask(client, "order status", stream=stream)
                    self.assertIn("equipment/status 无法核实结果", answer)
                    self.assertIn("orders/2/order 7", answer)
                    self.ask(client, "order")
                    self.assertNotIn("status", self.visible[-1])

    def test_failed_business_call_is_not_replayed_on_recovery(self):
        connect = self.connect

        @asynccontextmanager
        async def disconnect_after_send(candidate):
            async with connect(candidate) as session:
                send = session.session.call_tool

                async def fail(name, arguments):
                    await send(name, arguments)
                    raise ConnectionError("private-test-key")

                if not self.calls:
                    session.session.call_tool = fail
                yield session

        async def workflow():
            run = await client.app.state.catalog.for_run("lost-response")
            with self.assertRaises(ToolCallError):
                await run.call("equipment", "status", {"id": 913579})
            await wait_for_tools(client.app.state.catalog, "status", "alarms")

        with patch.object(self, "connect", disconnect_after_send), self.agent("general", recovery_interval=0.02) as client:
            with self.assertLogs("uvicorn.error.mcp_audit", "INFO") as audit, self.assertLogs("app.tools.catalog") as logs:
                client.portal.call(workflow)
            self.assertEqual(self.calls, [("equipment/1.2", "status", {"id": 913579})])
            self.assertIn("equipment/1.2/status 7", self.ask(client, "status"))
            self.assertEqual(len(self.calls), 2)
        self.assertIn("run=lost-response initiator=business source=mcp service=equipment version=1.2 tool=status status=unknown",
                      " ".join(audit.output))
        records = " ".join(audit.output + logs.output)
        self.assertIn("ConnectionError", records)
        self.assertNotIn("private-test-key", records)
        self.assertNotIn("913579", records)

    def test_mcp_call_failure_preserves_verified_order_for_json_and_sse(self):
        self.policies["general"]["orders"] = ORDERS
        self.failed_calls.add("status")
        with self.agent("general") as client:
            for stream in (False, True):
                with self.subTest(stream=stream):
                    answer = self.ask(client, "status order", stream=stream)
                    self.assertIn("equipment/status 无法核实结果", answer)
                    self.assertIn("orders/2/order 7", answer)
                    self.assertNotIn("upstream detail", answer)
            self.assertIn("orders/2/order 7", self.ask(client, "order"))

    def test_config_reconnect_applies_missed_revocation(self):
        with self.agent("general") as client:
            changed = self.registry.listeners["general"]
            client.portal.call(changed, "disconnected")
            self.policies["general"] = RegistryError("disconnected", transient=True)
            self.assertIn("equipment/1.2/status 7", self.ask(client, "status"))
            self.policies["general"] = {"equipment": replace(EQUIPMENT, tools=frozenset({"alarms"}))}
            client.portal.call(changed, "reconnected")
            client.portal.call(wait_for_tools, client.app.state.catalog, "alarms")
            self.calls.clear()
            self.ask(client, "status alarms")
            self.assertEqual(self.visible[-1], {"alarms"})
            self.assertEqual(self.calls, [("equipment/1.2", "alarms", {"id": 7})])

    def test_unreadable_policy_never_dispatches(self):
        self.policies["general"] = RegistryError("denied")
        with self.agent("general") as client:
            self.ask(client, "status")
            self.assertEqual(self.visible[-1], set())
            self.assertEqual(self.calls, [])
