from contextlib import nullcontext
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock

from mcp.types import CallToolResult, Tool

from app.tools.catalog import open_catalog, ToolCallError


SCHEMA = {"type": "object", "properties": {"id": {"type": "integer"}}, "required": ["id"]}
RESULT = CallToolResult(content=[], structured_content={"status": "ok"})


class CatalogTests(IsolatedAsyncioTestCase):
    def setUp(self):
        self.binding = SimpleNamespace(name="equipment", version="1.2", tools=None,
                                       model_tools={"alarms"}, description="设备查询")
        self.endpoint = SimpleNamespace(schemas={"status": SCHEMA, "alarms": SCHEMA})
        self.registry = SimpleNamespace(configured=True,
            read_bindings=AsyncMock(return_value={"equipment": self.binding}),
            resolve=AsyncMock(return_value=[self.endpoint]))
        self.transport = SimpleNamespace(
            list_tools=AsyncMock(return_value=[Tool(name=n, input_schema=SCHEMA)
                                               for n in ["status", "alarms", "extra"]]),
            call=AsyncMock(return_value=RESULT))

    def catalog(self, **kwargs):
        return open_catalog(registry=nullcontext(self.registry), transport=self.transport, **kwargs)

    async def test_explicit_approval_reports_unregistered_endpoint_tools(self):
        self.binding.tools = {"status"}
        async with self.catalog() as catalog:
            with self.assertLogs("app.tools.catalog", "WARNING") as logs:
                run = await catalog.for_run("inspect")
            self.assertTrue(any("version=1.2 tool=extra" in line for line in logs.output))
            self.assertFalse(any("tool=alarms" in line for line in logs.output))
            self.assertEqual(await run.call("equipment", "status", {"id": 2}), RESULT)

    async def test_model_whitelist_and_business_dispatch(self):
        async with self.catalog() as catalog:
            self.registry.resolve.assert_awaited_once_with(self.binding)
            run = await catalog.for_run("r1")
            schemas = await run.toolkit.get_tool_schemas()
            self.assertEqual({s["function"]["name"] for s in schemas}, {"get_current_time", "alarms"})
            result = await run.call("equipment", "status", {"id": 2})
            self.assertEqual(result.structured_content, {"status": "ok"})
            for name, args in [("extra", {}), ("status", {"id": "2"})]:
                with self.assertRaises(ToolCallError):
                    await run.call("equipment", name, args)
            self.transport.call.assert_awaited_once_with(self.endpoint, "status", {"id": 2})

    async def test_only_matching_contracts_recover_and_old_requests_cannot_call_revoked_tools(self):
        schema = {"type": "object", "required": ["a", "b"],
                  "properties": {"a": {"enum": [1, 2]}, "b": {"const": [1, 2]}}}
        reordered = {"properties": {"b": {"const": [1, 2]}, "a": {"enum": [2, 1]}},
                     "type": "object", "required": ["b", "a"]}
        self.endpoint.schemas["alarms"] = schema
        self.transport.list_tools.return_value = [Tool(name="alarms", input_schema=reordered)]
        async with self.catalog() as catalog:
            first = await catalog.for_run("first")
            self.assertIn("alarms", first.remote_model_names)
            reordered["properties"]["b"]["const"] = [2, 1]
            self.transport.list_tools.return_value = [Tool(name="alarms", input_schema=reordered)]
            second = await catalog.for_run("second")
            self.assertNotIn("alarms", second.remote_model_names)
            with self.assertRaises(ToolCallError):
                await first.call("equipment", "alarms", {"a": 1, "b": [1, 2]})
            self.transport.list_tools.return_value = [Tool(name="alarms", input_schema=schema)]
            third = await catalog.for_run("third")
            self.assertIn("alarms", third.remote_model_names)


    async def test_background_recovery_uses_original_version_without_waiting_for_a_run(self):
        import asyncio
        recovered = asyncio.Event()
        async def available(endpoint):
            recovered.set()
            return [Tool(name="alarms", input_schema=SCHEMA)]
        self.transport.list_tools.side_effect = ConnectionError("private-url")
        async with self.catalog(recovery_interval=0.02) as catalog:
            broken = await catalog.for_run("broken")
            self.assertIn("设备查询", " ".join(broken.unavailable))
            self.assertEqual(self.registry.resolve.await_count, 1)
            self.transport.list_tools.side_effect = available
            await asyncio.wait_for(recovered.wait(), 2)
            restored = await catalog.for_run("restored")
            self.assertIn("alarms", restored.remote_model_names)
            self.assertEqual([args.args[0].version for args in self.registry.resolve.await_args_list], ["1.2", "1.2"])


    async def test_model_dispatch_checks_exact_input_and_logs_safe_results(self):
        from agentscope.message import ToolCallBlock
        from agentscope.state import AgentState
        async with self.catalog() as catalog:
            run = await catalog.for_run("run-99")
            with self.assertLogs("uvicorn.error.mcp_audit", level="INFO") as logs:
                for name, raw, state in [("status", '{"id":1}', "error"),
                                         ("alarms", '{"id":"123"}', "error"),
                                         ("alarms", '{"id":123}', "success")]:
                    call = ToolCallBlock(id="call", name=name, input=raw)
                    result = [item async for item in run.toolkit.call_tool(call, AgentState())][-1]
                    self.assertEqual(result.state, state)
            self.assertTrue(any("source=model service=equipment version=1.2 tool=status status=denied" in line
                                for line in logs.output))
            self.assertNotIn("123", "\n".join(logs.output))
            self.transport.call.assert_awaited_once_with(self.endpoint, "alarms", {"id":123})
            self.assertTrue(any("run-99" in line and "model" in line and "alarms" in line
                                and "success" in line for line in logs.output))


    async def test_concurrent_refresh_cannot_restore_service_invalidated_by_a_call(self):
        import asyncio
        started, release = asyncio.Event(), asyncio.Event()
        async def slow(endpoint):
            started.set()
            await release.wait()
            return [Tool(name="alarms", input_schema=SCHEMA)]
        async with self.catalog() as catalog:
            first = await catalog.for_run("first")
            self.transport.list_tools.side_effect = slow
            previous = self.transport.list_tools.await_count
            runs = [asyncio.create_task(catalog.for_run(str(n))) for n in range(3)]
            await asyncio.wait_for(started.wait(), 1)
            self.transport.call.side_effect = ConnectionError("sensitive detail")
            with self.assertLogs("app.tools.catalog") as logs, self.assertRaises(ToolCallError) as error:
                await first.call("equipment", "alarms", {"id": 2})
            self.assertNotIn("sensitive", str(error.exception) + str(logs.output))
            release.set()
            for run in await asyncio.gather(*runs):
                self.assertFalse(run.remote_model_names)
            self.assertEqual(self.transport.list_tools.await_count - previous, 1)

    async def test_model_collisions_keep_local_tool_and_service_qualified_business_calls(self):
        from copy import copy
        other = copy(self.binding)
        other.name = "orders"
        self.binding.model_tools = other.model_tools = None
        self.registry.read_bindings.return_value[other.name] = other
        self.endpoint.schemas["get_current_time"] = SCHEMA
        self.transport.list_tools.return_value.append(Tool(name="get_current_time", input_schema=SCHEMA))
        async with self.catalog() as catalog:
            run = await catalog.for_run("collision")
            self.assertFalse(run.remote_model_names)
            from agentscope.exception import ToolNotFoundError
            with self.assertLogs("uvicorn.error.mcp_audit", level="INFO") as logs, self.assertRaises(ToolNotFoundError):
                await run.toolkit.check_tool_available("status", [])
            self.assertCountEqual(
                [line.split("service=")[1] for line in logs.output],
                ["equipment version=1.2 tool=status status=denied", "orders version=1.2 tool=status status=denied"],
            )
            self.assertEqual([s["function"]["name"] for s in await run.toolkit.get_tool_schemas()], ["get_current_time"])
            for service in ["equipment", "orders"]:
                self.assertEqual(await run.call(service, "get_current_time", {"id": 2}), RESULT)

    async def test_business_tool_failure_keeps_other_tools_of_same_service_available(self):
        self.transport.call.side_effect = [CallToolResult(content=[], is_error=True), RESULT]
        async with self.catalog() as catalog:
            run = await catalog.for_run("report")
            with self.assertRaises(ToolCallError):
                await run.call("equipment", "status", {"id": 3})
            self.assertEqual(await run.call("equipment", "alarms", {"id": 3}), RESULT)
            self.assertEqual(self.transport.call.await_count, 2)


    async def test_unresolvable_external_schema_does_not_advertise_an_unverifiable_tool(self):
        schema = {"type": "object", "properties": {"q": {"$ref": "https://schema.invalid/args.json"}}}
        self.endpoint.schemas["alarms"] = schema
        self.transport.list_tools.return_value = [Tool(name="alarms", input_schema=schema)]
        async with self.catalog() as catalog:
            run = await catalog.for_run("refs")
            self.assertFalse(run.remote_model_names)
            with self.assertRaises(ToolCallError):
                await run.call("equipment", "alarms", {})


    async def test_first_policy_connection_failure_recovers_without_reloading_a_healthy_policy(self):
        import asyncio
        from app.tools.nacos import RegistryError
        policy = {"equipment": self.binding}
        self.registry.read_bindings.side_effect = [RegistryError("connection failed", retryable=True), policy]
        async with self.catalog(recovery_interval=0.01) as catalog:
            self.assertEqual((await catalog.for_run("initial")).unavailable, ["远程工具配置暂不可用"])
            async with asyncio.timeout(1):
                while True:
                    run = await catalog.for_run("restored")
                    if "alarms" in run.remote_model_names:
                        break
                    await asyncio.sleep(0.01)
            self.assertEqual(self.registry.read_bindings.await_count, 2)

    async def test_call_timeout_marks_service_offline_and_recovers_without_replay(self):
        import asyncio

        async def stall(endpoint, name, arguments):
            await asyncio.sleep(0.3)
            return RESULT

        self.transport.call.side_effect = stall
        async with self.catalog(discovery_timeout=0.03, recovery_interval=0.15) as catalog:
            run = await catalog.for_run("first")
            with self.assertRaisesRegex(ToolCallError, "无法核实"):
                await run.call("equipment", "status", {"id": 2})
            self.assertFalse((await catalog.for_run("offline")).remote_model_names)
            async with asyncio.timeout(2):
                while not (await catalog.for_run("recovery")).remote_model_names:
                    await asyncio.sleep(0.02)
            self.transport.call.assert_awaited_once()

    async def test_list_timeout_does_not_disable_local_tools_or_delay_the_next_run(self):
        import asyncio
        async def stalled(endpoint):
            await asyncio.Event().wait()
        self.transport.list_tools.side_effect = stalled
        async with self.catalog(discovery_timeout=0.02) as catalog:
            run = await catalog.for_run("offline")
            self.assertEqual([s["function"]["name"] for s in await run.toolkit.get_tool_schemas()],
                             ["get_current_time"])
            self.assertEqual(self.transport.list_tools.await_count, 1)
