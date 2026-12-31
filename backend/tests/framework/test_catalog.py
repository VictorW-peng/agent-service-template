import asyncio
import io
import json
import logging
from contextlib import nullcontext, redirect_stderr
from dataclasses import replace
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase
from unittest.mock import ANY, AsyncMock, patch

from mcp.types import CallToolResult, Tool
from support.mcp import audited_run, query_policies

from app.extensions import ReadOnly, tool_policy
from app.framework.agentscope.tools import RunToolkit, public_tools
from app.framework.runtime.observation_log import console_logging
from app.framework.tools.catalog import open_catalog
from app.framework.tools.mcp_transport import DiscoveryTiming, ToolCallError
from app.framework.tools.nacos import Binding, Endpoint, RegistryError
from app.serve import AgentServer


SCHEMA = {"type": "object", "properties": {"id": {"type": "integer"}}, "required": ["id"]}
RESULT = CallToolResult(content=[], structured_content={"status": "ok"})


@tool_policy(ReadOnly())
def local_lookup() -> str:
    """Look up the local test value."""
    return "value"


class CatalogTests(IsolatedAsyncioTestCase):
    def setUp(self):
        self.binding = Binding("equipment", "1.2", None, frozenset({"alarms"}), "设备查询",
                               policies=query_policies("alarms", "status", "local_lookup", "extra"))
        self.endpoint = Endpoint("https://example.test/mcp", "streamable_http", {},
                                 {"status": SCHEMA, "alarms": SCHEMA})
        self.registry = SimpleNamespace(configured=True, namespace="test",
            watch_bindings=AsyncMock(return_value=SimpleNamespace(aclose=AsyncMock())),
            watch_service=AsyncMock(side_effect=lambda key, callback: SimpleNamespace(aclose=AsyncMock())),
            read_bindings=AsyncMock(return_value={"equipment": self.binding}),
            resolve=AsyncMock(return_value=[self.endpoint]))

        async def dispatch(endpoint, name, arguments, *, before_send, received):
            await before_send()
            received(RESULT)
            return RESULT

        self.transport = SimpleNamespace(
            list_tools=AsyncMock(return_value=[Tool(name=n, input_schema=SCHEMA)
                                               for n in ["status", "alarms", "extra"]]),
            call=AsyncMock(side_effect=dispatch))

    def catalog(self, **kwargs):
        return open_catalog(local_tools=[local_lookup], registry=nullcontext(self.registry), transport=self.transport, **kwargs)

    async def publish(self, bindings, event="changed"):
        self.registry.read_bindings.return_value = bindings
        await self.registry.watch_bindings.await_args.args[0](event)

    async def wait_for(self, condition):
        async with asyncio.timeout(1):
            while not condition():
                await asyncio.sleep(0)

    def fixed(self, name="fixed"):
        names = frozenset({"status", "alarms", "local_lookup", "invalid"})
        binding = Binding(name, None, names, names, name, policies=query_policies(*names))
        return {name: (binding, replace(self.endpoint, schemas={}))}

    async def test_app_info_uses_discovered_tools_without_refreshing_run_policy(self):
        async with self.catalog() as catalog:
            self.registry.read_bindings.reset_mock()
            self.transport.list_tools.reset_mock()
            tools = await public_tools(catalog)
            self.assertEqual({tool["name"] for tool in tools}, {"alarms", "local_lookup"})
            self.registry.read_bindings.assert_not_awaited()
            self.transport.list_tools.assert_not_awaited()
            self.registry.read_bindings.return_value = {}
            run = await catalog.for_run("after-change")
            self.registry.read_bindings.assert_awaited()
            self.assertFalse(run.remote_model_names)

    async def test_static_listing_omits_untrusted_and_unavailable_names(self):
        self.registry.configured = False
        names = frozenset({"status", "private-invalid\nforged", "private-missing", "private-broken"})
        binding = Binding("fixed", None, names, names, "fixed", policies=query_policies("status"))
        fixed = {"fixed": (binding, self.endpoint)}
        self.transport.list_tools.return_value.extend([
            Tool(name="private-unknown\nforged", input_schema=SCHEMA),
            Tool(name="private-invalid\nforged", input_schema=SCHEMA),
            Tool(name="private-broken", input_schema={"type": "broken"}),
        ])
        with self.assertLogs("app.framework.tools", "WARNING") as logs:
            async with self.catalog(static_bindings=fixed) as catalog:
                run = await audited_run(catalog, "inspect")
                self.assertEqual(run.remote_model_names, {"status"})
                self.assertEqual(await run.call("fixed", "status", {"id": 2}), RESULT)
        self.assertNotIn("private-", str(logs.output))
        records = [json.loads(record.getMessage()) for record in logs.records]
        self.assertEqual({row["reason"] for row in records if row["source"] == "static"},
                         {"unregistered_tool", "contract_mismatch", "missing_tool", "model_name_unavailable"})

    async def test_registered_unicode_names_are_preserved_only_in_restricted_audits(self):
        service, tool = "设备服务", "读数" * 70
        binding = replace(self.binding, name=service, version="正式版.1")
        self.registry.read_bindings.return_value = {service: binding}
        self.transport.list_tools.return_value.append(Tool(name=tool, input_schema=SCHEMA))
        fixed = self.fixed("报警系统")
        static, endpoint = fixed["报警系统"]
        fixed["报警系统"] = (replace(static, tools=frozenset({tool}), policies=query_policies(tool)), endpoint)
        records = []
        with self.assertLogs("app.framework.runtime.observation_log") as logs:
            async with self.catalog(static_bindings=fixed) as catalog:
                run = await audited_run(catalog, "inspect", records)
                await run.call(service, "status", {"id": 1})
                await run.call("报警系统", tool, {"id": 2})
                with self.assertRaises(ToolCallError):
                    await run.call(service, "private-未注册", {})
        self.assertEqual([(r.source, r.service_name, r.service_version, r.tool_name) for r in records],
                         [("nacos", service, "正式版.1", "status"), ("static", "报警系统", None, tool),
                          ("unknown", None, None, None)])
        messages = [json.loads(record.getMessage()) for record in logs.records]
        self.assertFalse(any("service_name" in row for row in messages))
        self.assertEqual({row.get("tool_name") for row in messages}, {"status", None})
        self.assertNotIn("private-", str((records, messages)))

    async def test_unsafe_binding_identifiers_are_omitted_without_truncation(self):
        names = ["private-\nforged", "private-\x00", "x" * 256]
        safe = "y" * 255
        self.registry.read_bindings.return_value = {safe: replace(self.binding, name=safe, version="z" * 256)}
        fixed = {name: self.fixed(name)[name] for name in names}
        records = []
        async with self.catalog(static_bindings=fixed) as catalog:
            run = await audited_run(catalog, "inspect", records)
            for service in [*names, safe]:
                await run.call(service, "status", {"id": 1})
        self.assertEqual([(r.service_name, r.service_version) for r in records],
                         [(None, None)] * 3 + [(safe, None)])

    async def test_healthy_static_service_skips_listing_until_contract_change(self):
        self.registry.configured = False
        names = frozenset({"status"})
        binding = Binding("fixed", None, names, names, "fixed", policies=query_policies(*names))
        async with self.catalog(static_bindings={"fixed": (binding, self.endpoint)}) as catalog:
            self.transport.list_tools.reset_mock()
            run = await catalog.for_run("healthy")
            self.transport.list_tools.assert_not_awaited()
            catalog.contract_changed(run.targets["fixed", "status"])
            self.assertFalse(run.model_available("status"))
            self.assertTrue((await catalog.for_run("restored")).model_available("status"))
            self.transport.list_tools.assert_awaited_once()

    async def test_static_contract(self):
        self.registry.configured = False
        listed = self.transport.list_tools.return_value
        listed.append(Tool(name="local_lookup", input_schema=SCHEMA))
        listed.append(Tool(name="invalid", input_schema={"type": "broken"}))
        self.transport.list_tools.side_effect = ConnectionError()
        fixed = self.fixed()
        async with self.catalog(static_bindings=fixed) as catalog:
            self.transport.list_tools.side_effect = None
            catalog.recover_services()
            await catalog.services["fixed"].pending
            original = await audited_run(catalog, "verified")
            self.assertEqual(original.remote_model_names, {"status", "alarms"})
            with self.assertRaises(ToolCallError):
                await original.call("fixed", "invalid", {})
            self.transport.list_tools.side_effect = ConnectionError()
            await catalog.for_run("brief-outage")
            catalog.recover_services()
            await asyncio.sleep(0)
            self.registry.resolve.assert_not_awaited()
            self.transport.list_tools.side_effect = None
            catalog.recover_services()
            await catalog.services["fixed"].pending
            listed[0] = Tool(name="status", input_schema={"type": "object"})
            changed = await catalog.for_run("changed")
            self.assertEqual(changed.remote_model_names, {"alarms"})
            with self.assertRaises(ToolCallError):
                await original.call("fixed", "status", {"id": 1})
            listed.append(listed[1])
            self.assertFalse((await catalog.for_run("duplicate")).remote_model_names)
            listed.pop()
            listed[0] = Tool(name="status", input_schema=SCHEMA)
            self.assertIn("status", (await catalog.for_run("restored")).remote_model_names)
            self.registry.read_bindings.assert_not_awaited()
        listed[0] = Tool(name="status", input_schema={"type": "object"})
        async with self.catalog(static_bindings=fixed) as catalog:
            self.assertIn("status", (await catalog.for_run("new-process")).remote_model_names)

    async def test_static_conflict(self):
        self.registry.read_bindings.side_effect = RegistryError("offline", transient=True)
        async with self.catalog(static_bindings=self.fixed()) as catalog:
            original = await audited_run(catalog, "offline")
            await original.call("fixed", "status", {"id": 1})
            self.registry.read_bindings.side_effect = None
            await self.publish({"equipment": self.binding}, "reconnected")
            await catalog.policy_task
            await catalog.services["equipment"].pending
            both = await audited_run(catalog, "online")
            self.assertEqual(both.remote_model_names, {"status"})
            for service in ["equipment", "fixed"]:
                await both.call(service, "alarms", {"id": 2})

            delayed = asyncio.Event()
            async def listing(endpoint):
                await delayed.wait()
                return [Tool(name="status", input_schema=SCHEMA)]

            self.transport.list_tools.side_effect = listing
            pending = catalog.refresh(catalog.services["fixed"])
            await self.publish({"fixed": replace(self.binding, name="fixed")})
            await catalog.policy_task
            delayed.set()
            await pending
            await self.publish({}, "disconnected")
            await self.publish({})
            await catalog.policy_task
            with self.assertRaises(ToolCallError):
                await original.call("fixed", "status", {"id": 3})
            self.assertNotIn("fixed", catalog.services)
            self.assertEqual(self.transport.call.await_count, 3)
        self.assertTrue(all(task.done() for task in catalog.tasks | catalog.retiring))

    async def test_same_address_rollback_retires_old_watch_and_snapshot(self):
        watches = [SimpleNamespace(aclose=AsyncMock()) for _ in range(3)]
        self.registry.watch_service.side_effect = watches
        async with self.catalog() as catalog:
            run = await audited_run(catalog, "old")
            old_notify = self.registry.watch_service.await_args.args[1]
            for index, version in enumerate(["1.3", "1.2"]):
                await self.publish({"equipment": replace(self.binding, version=version)})
                await self.wait_for(lambda: self.registry.resolve.await_count == index + 2)
                await self.wait_for(lambda: watches[index].aclose.await_count == 1)
                with self.assertRaises(ToolCallError):
                    await run.call("equipment", "alarms", {"id": 1})
            await old_notify()
            await asyncio.sleep(0)
            self.assertEqual(self.registry.resolve.await_count, 3)
            await self.publish({})
            await self.wait_for(lambda: watches[2].aclose.await_count == 1)
            self.assertFalse((await catalog.for_run("empty")).remote_model_names)
            self.transport.call.assert_not_awaited()

    async def test_missing_adapters_never_dispatch(self):
        sent = []

        async def dispatch(endpoint, name, arguments, *, before_send, received):
            await before_send()
            sent.append(name)

        self.transport.call.side_effect = dispatch
        async with self.catalog() as catalog:
            run = await catalog.for_run("unbound")
            with self.assertRaises(ToolCallError):
                await run.call("equipment", "status", {"id": 1})
            self.assertFalse(sent)

    async def test_model_revocation_during_session_setup_preserves_business_access(self):
        from agentscope.message import ToolCallBlock
        from agentscope.state import AgentState

        ready, release = asyncio.Event(), asyncio.Event()
        sent = []

        async def dispatch(endpoint, name, arguments, *, before_send, received):
            ready.set()
            await release.wait()
            await before_send()
            sent.append(arguments)
            received(RESULT)
            return RESULT

        self.transport.call.side_effect = dispatch
        async with self.catalog() as catalog:
            run = await audited_run(catalog, "old")

            async def model_call():
                block = ToolCallBlock(id="call", name="alarms", input='{"id":1}')
                return [item async for item in RunToolkit(run).call_tool(block, AgentState())][-1]

            pending = asyncio.create_task(model_call())
            await asyncio.wait_for(ready.wait(), 1)
            reads = self.registry.read_bindings.await_count
            await self.publish({"equipment": replace(self.binding, model_tools=frozenset())})
            await self.wait_for(lambda: self.registry.read_bindings.await_count > reads)
            release.set()
            self.assertEqual((await pending).state, "denied")
            self.assertEqual(await run.call("equipment", "alarms", {"id": 2}), RESULT)
            reads = self.registry.read_bindings.await_count
            await self.publish({"equipment": replace(self.binding, tools=frozenset(), model_tools=None)})
            await self.wait_for(lambda: self.registry.read_bindings.await_count > reads)
            with self.assertRaises(ToolCallError):
                await run.call("equipment", "alarms", {"id": 3})
            self.assertEqual(sent, [{"id": 2}])
            self.registry.watch_service.assert_awaited_once()

    async def test_next_run_respects_rollback_to_listener_baseline_without_a_second_event(self):
        narrow = {"equipment": replace(self.binding, model_tools=frozenset())}
        self.registry.read_bindings.return_value = narrow
        async with self.catalog() as catalog:
            self.assertFalse((await catalog.for_run("baseline")).remote_model_names)
            await self.publish({"equipment": self.binding})
            await self.wait_for(lambda: self.registry.resolve.await_count == 2)
            self.assertIn("alarms", (await catalog.for_run("wider")).remote_model_names)
            # The SDK still compares against the narrow policy and sees no change.
            self.registry.read_bindings.return_value = narrow
            self.assertFalse((await catalog.for_run("rollback")).remote_model_names)

    async def test_dispatch_shares_policy_read_and_blocks_denial_without_a_notification(self):
        async with self.catalog() as catalog:
            run = await audited_run(catalog, "selected")
            self.registry.read_bindings.reset_mock()
            self.registry.read_bindings.side_effect = RegistryError("Nacos access denied")
            results = await asyncio.gather(*(run.call("equipment", "alarms", {"id": n})
                                             for n in range(2)), return_exceptions=True)
            self.assertTrue(all(isinstance(result, ToolCallError) for result in results))
            self.registry.read_bindings.assert_awaited_once()
            self.registry.resolve.assert_awaited_once()
            self.transport.call.assert_not_awaited()
            self.assertFalse((await catalog.for_run("blocked")).remote_model_names)

    async def test_dispatch_rechecks_registration_once_and_fails_closed_without_a_notification(self):
        ready, release = asyncio.Event(), asyncio.Event()

        async def denied(binding):
            ready.set()
            await release.wait()
            raise RegistryError("permission denied")

        async with self.catalog() as catalog:
            run = await audited_run(catalog, "recheck")
            self.registry.resolve.side_effect = denied
            calls = [asyncio.create_task(run.call("equipment", "alarms", {"id": n})) for n in range(2)]
            await asyncio.wait_for(ready.wait(), 1)
            release.set()
            results = await asyncio.gather(*calls, return_exceptions=True)
            self.assertTrue(all(isinstance(result, ToolCallError) for result in results))
            self.assertEqual(self.registry.resolve.await_count, 2)
            self.transport.call.assert_not_awaited()
            self.assertFalse((await catalog.for_run("isolated")).remote_model_names)

    async def test_same_version_events_supersede_failed_check_and_coalesce(self):
        started, release = asyncio.Event(), asyncio.Event()
        changed = replace(self.endpoint, url="https://example.test/v2")

        async def resolve(binding):
            if not started.is_set():
                started.set()
                await release.wait()
                raise RegistryError("old error")
            return [changed]

        async with self.catalog() as catalog:
            old = await audited_run(catalog, "old")
            self.registry.resolve.side_effect = resolve
            notify = self.registry.watch_service.await_args.args[1]
            await notify()
            await asyncio.wait_for(started.wait(), 1)
            await notify()
            await notify()
            release.set()
            await self.wait_for(lambda: self.transport.list_tools.await_args.args[0] == changed)
            self.assertEqual(self.registry.resolve.await_count, 3)
            with self.assertRaises(ToolCallError):
                await old.call("equipment", "alarms", {"id": 4})
            new = await audited_run(catalog, "new")
            self.assertEqual(await new.call("equipment", "alarms", {"id": 4}), RESULT)
            self.assertEqual(self.transport.call.await_args.args[0], changed)

    async def test_disconnection_preserves_verified_calls_until_reconnect_or_explicit_denial(self):
        async with self.catalog() as catalog:
            run = await audited_run(catalog, "trusted")
            notify = self.registry.watch_service.await_args.args[1]
            await self.publish({}, "disconnected")
            await notify("disconnected")
            self.registry.read_bindings.side_effect = RegistryError("disconnected", transient=True)
            self.registry.resolve.side_effect = TimeoutError()
            self.assertEqual(await run.call("equipment", "alarms", {"id": 1}), RESULT)
            self.registry.read_bindings.side_effect = None
            self.registry.resolve.side_effect = None
            await self.publish({"equipment": self.binding}, "reconnected")
            await self.wait_for(lambda: self.registry.resolve.await_count >= 3)
            self.registry.read_bindings.side_effect = RegistryError("access denied")
            reads = self.registry.read_bindings.await_count
            await self.publish({})
            await self.wait_for(lambda: self.registry.read_bindings.await_count > reads)
            with self.assertRaises(ToolCallError):
                await run.call("equipment", "alarms", {"id": 2})
            self.transport.call.assert_awaited_once()
            self.assertFalse((await catalog.for_run("offline")).remote_model_names)

    async def test_config_outage_allows_only_surviving_verified_tools_until_resync(self):
        self.registry.read_bindings.return_value = {"equipment": replace(self.binding, model_tools=None)}
        async with self.catalog() as catalog:
            original = await catalog.for_run("trusted")
            self.assertEqual(original.remote_model_names, {"status", "alarms"})
            self.registry.read_bindings.side_effect = RegistryError("disconnected", transient=True)
            await catalog.policy_changed("disconnected")
            updated = replace(self.endpoint, schemas={"status": SCHEMA, "extra": SCHEMA})
            self.registry.resolve.return_value = [updated]
            await self.registry.watch_service.await_args.args[1]()
            await self.wait_for(lambda: catalog.services["equipment"].endpoint == updated)
            offline = await audited_run(catalog, "fallback")
            self.assertEqual(offline.remote_model_names, {"status"})
            for run, name in [(original, "alarms"), (offline, "extra")]:
                with self.assertRaises(ToolCallError):
                    await run.call("equipment", name, {"id": 1})
            self.assertEqual(await offline.call("equipment", "status", {"id": 1}), RESULT)
            self.transport.call.assert_awaited_once()
            self.registry.read_bindings.side_effect = None
            await catalog.policy_changed("reconnected")
            await self.wait_for(lambda: "extra" in catalog.services["equipment"].targets)
            self.assertEqual((await catalog.for_run("online")).remote_model_names, {"status", "extra"})

    async def test_policy_timeout_does_not_add_previously_missing_endpoint_tool(self):
        self.transport.list_tools.return_value = [Tool(name="status", input_schema=SCHEMA)]
        async with self.catalog() as catalog:
            self.registry.read_bindings.side_effect = TimeoutError()
            self.transport.list_tools.return_value.append(Tool(name="alarms", input_schema=SCHEMA))
            run = await audited_run(catalog, "timeout")
            self.assertFalse(run.remote_model_names)
            with self.assertRaises(ToolCallError):
                await run.call("equipment", "alarms", {"id": 1})

    async def test_widening_approval_requires_a_fresh_registration_and_live_contract(self):
        self.registry.read_bindings.return_value = {
            "equipment": replace(self.binding, tools=frozenset({"status"}), model_tools=frozenset())
        }
        async with self.catalog() as catalog:
            self.registry.resolve.return_value = [replace(self.endpoint, schemas={"status": SCHEMA})]
            await self.publish({"equipment": self.binding})
            await self.wait_for(lambda: self.registry.read_bindings.await_count == 2)
            run = await audited_run(catalog, "expanded")
            self.assertNotIn("alarms", run.remote_model_names)
            with self.assertRaises(ToolCallError):
                await run.call("equipment", "alarms", {"id": 1})
            self.registry.watch_service.assert_awaited_once()

    async def test_changed_credential_reference_invalidates_old_snapshot_even_with_equal_headers(self):
        async with self.catalog() as catalog:
            old = await audited_run(catalog, "old")
            changed = replace(self.binding, credential_origin="https://example.test",
                              headers_from_env={"Authorization": "MCP_NEW"})
            await self.publish({"equipment": changed})
            await self.wait_for(lambda: self.transport.list_tools.await_count >= 3)
            with self.assertRaises(ToolCallError):
                await old.call("equipment", "alarms", {"id": 1})
            self.transport.call.assert_not_awaited()

    async def test_failed_subscription_callback_cannot_drive_recovered_watch(self):
        async def subscribe(key, notify):
            if self.registry.watch_service.await_count == 1:
                raise TimeoutError()
            return SimpleNamespace(aclose=AsyncMock())

        self.registry.watch_service.side_effect = subscribe
        async with self.catalog(recovery_interval=0.02) as catalog:
            await self.wait_for(lambda: self.registry.resolve.await_count == 1)
            self.assertIn("alarms", (await catalog.for_run("restored")).remote_model_names)
            stale = self.registry.watch_service.await_args_list[0].args[1]
            await stale()
            await asyncio.sleep(0)
            self.assertEqual(self.registry.resolve.await_count, 1)

    async def test_catalog_changes_are_json_lines_under_server_logging(self):
        self.registry.configured = False
        tools = frozenset({"status"})
        binding = Binding("equipment", None, tools, tools, "private-description",
                          policies=query_policies("status"))
        endpoint = replace(self.endpoint, headers={"Authorization": "private-secret"})
        self.transport.list_tools.return_value = [Tool(name="status", input_schema=SCHEMA)]
        stream = io.StringIO()
        # Uvicorn installs handlers that retain the current stderr on construction.
        with redirect_stderr(stream), patch.object(logging.getLogger("uvicorn"), "handlers", []):
            AgentServer(object())
            async with console_logging(), self.catalog(static_bindings={"equipment": (binding, endpoint)}) as catalog:
                state = catalog.services["equipment"]
                stream.seek(0)
                stream.truncate()
                async with console_logging():
                    catalog.contract_changed(state.targets["status"])
                    await catalog.refresh(state)
                    catalog.offline(state, ConnectionError("private-source"), DiscoveryTiming("tool_call"))
                await catalog.refresh(state)
        self.assertNotIn("private-", stream.getvalue())
        events = [json.loads(line) for line in stream.getvalue().splitlines()]
        self.assertEqual([event["status"] for event in events],
                         ["contract_changed", "ready", "offline", "failed", "ready"])
        self.assertTrue(all(event["event"] == "catalog" and event["service_name"] == "equipment"
                            for event in events))

    async def test_binding_and_tool_changes_are_audited_without_credentials(self):
        self.registry.settings = SimpleNamespace(config_group="private-group", data_id="private-agent")
        self.registry.resolve.return_value = [replace(self.endpoint, headers={"Authorization": "secret"})]
        with self.assertLogs("uvicorn.error.mcp_audit", "INFO") as logs:
            async with self.catalog():
                await self.publish({})
                await self.wait_for(lambda: self.registry.read_bindings.await_count == 2)
        for marker in ("secret", "private-", "alarms", "extra"):
            self.assertNotIn(marker, str(logs.output))
        records = [json.loads(record.getMessage()) for record in logs.records]
        self.assertTrue({"startup", "ready", "removed"} <= {row["status"] for row in records})
        ready = next(row for row in records if row["status"] == "ready")
        self.assertEqual((ready["source"], ready["service_name"], ready["version"]), ("nacos", "equipment", "1.2"))

    async def test_already_sent_call_finishes_under_original_version_after_upgrade(self):
        sent, release = asyncio.Event(), asyncio.Event()

        async def dispatch(endpoint, name, arguments, *, before_send, received):
            await before_send()
            sent.set()
            await release.wait()
            received(RESULT)
            return RESULT

        self.transport.call.side_effect = dispatch
        async with self.catalog() as catalog:
            records = []
            old = await audited_run(catalog, "outgoing", records)
            call = asyncio.create_task(old.call("equipment", "status", {"id": 5}))
            await asyncio.wait_for(sent.wait(), 1)
            await self.publish({"equipment": replace(self.binding, version="1.3")})
            await self.wait_for(lambda: self.registry.watch_service.await_count == 2)
            release.set()
            from app.framework.runtime.errors import AccessDenied
            with self.assertRaises(AccessDenied):
                await call
            row, = records
            self.assertEqual((row.service_version, row.tool_name, row.outcome), ("1.2", "status", "success"))
            self.transport.call.assert_awaited_once()

    async def test_startup_does_not_block_local_tools_on_slow_subscription_cleanup(self):
        cleanup, release = asyncio.Event(), asyncio.Event()

        async def slow_watch(key, notify):
            try:
                await asyncio.Event().wait()
            finally:
                cleanup.set()
                await release.wait()

        self.registry.watch_service.side_effect = slow_watch
        async with asyncio.timeout(0.5):
            async with self.catalog(registry_timeout=0.03) as catalog:
                release.set()
                await cleanup.wait()
                run = await audited_run(catalog, "local")
                self.assertFalse(run.remote_model_names)
                self.assertEqual([s["function"]["name"] for s in await RunToolkit(run).get_tool_schemas()],
                                 ["local_lookup"])

    async def test_stalled_config_check_preserves_verified_call_but_cannot_mask_ai_denial(self):
        async def stalled():
            await asyncio.Event().wait()

        async with self.catalog(registry_timeout=0.05) as catalog:
            run = await audited_run(catalog, "trusted")
            self.registry.read_bindings.side_effect = stalled
            async with asyncio.timeout(1):
                self.assertEqual(await run.call("equipment", "status", {"id": 1}), RESULT)
                self.registry.resolve.side_effect = RegistryError("permission denied")
                with self.assertRaises(ToolCallError):
                    await run.call("equipment", "status", {"id": 2})
            self.transport.call.assert_awaited_once()

    async def test_stalled_registration_uses_only_previously_verified_tools(self):
        async def stalled(binding):
            await asyncio.Event().wait()

        async with self.catalog(registry_timeout=0.05) as catalog:
            run = await audited_run(catalog, "fallback")
            self.registry.resolve.side_effect = stalled
            with self.assertLogs("app.framework.tools", "WARNING") as logs:
                self.assertEqual(await run.call("equipment", "status", {"id": 1}), RESULT)
            records = [json.loads(record.getMessage()) for record in logs.records]
            self.assertTrue(any(row["reason"] in {"registration_timeout", "timeout"} for row in records))
            self.transport.call.assert_awaited_once()

    async def test_startup_discards_superseded_read_and_closes_both_watches(self):
        watch = SimpleNamespace(aclose=AsyncMock())

        async def read():
            if self.registry.read_bindings.await_count == 1:
                notify = self.registry.watch_bindings.await_args.args[0]
                await notify()
                await notify()
                return {"equipment": replace(self.binding, version="old")}
            return {"equipment": self.binding}

        async def subscribe(key, notify):
            await notify()
            return watch

        self.registry.read_bindings.side_effect = read
        self.registry.watch_service.side_effect = subscribe
        async with self.catalog() as catalog:
            self.assertEqual(self.registry.read_bindings.await_count, 2)
            self.assertIn("alarms", (await catalog.for_run("initial")).remote_model_names)
            self.registry.watch_service.assert_awaited_once_with(("test", "equipment", "1.2"), ANY)
            self.registry.resolve.assert_awaited_once_with(self.binding)
        self.registry.watch_bindings.return_value.aclose.assert_awaited_once()
        watch.aclose.assert_awaited_once()

    async def test_explicit_approval_reports_unregistered_endpoint_tools(self):
        self.registry.read_bindings.return_value["equipment"] = replace(self.binding, tools=frozenset({"status"}))
        self.transport.list_tools.return_value.append(Tool(name="private-tool\nforged", input_schema=SCHEMA))
        async with self.catalog() as catalog:
            with self.assertLogs("app.framework.tools", "WARNING") as logs:
                run = await audited_run(catalog, "inspect")
            for marker in ("extra", "private-tool", "forged", "alarms"):
                self.assertNotIn(marker, str(logs.output))
            records = [json.loads(record.getMessage()) for record in logs.records]
            self.assertTrue(any(row["source"] == "nacos" and row["reason"] == "unregistered_tool"
                                for row in records))
            self.assertEqual(await run.call("equipment", "status", {"id": 2}), RESULT)

    async def test_broken_catalog_log_sink_cannot_disable_an_approved_tool(self):
        class BrokenConsole(logging.Handler):
            def emit(self, record):
                failures.append(record.getMessage())
                raise OSError("console unavailable")

        failures = []
        logger = logging.getLogger("app.framework.tools")
        console = BrokenConsole()
        logger.addHandler(console)
        self.addCleanup(logger.removeHandler, console)
        async with self.catalog() as catalog:
            run = await audited_run(catalog, "inspect")
            self.assertEqual(await run.call("equipment", "status", {"id": 2}), RESULT)
        self.assertTrue(failures)

    async def test_model_whitelist_and_business_dispatch(self):
        async with self.catalog() as catalog:
            self.registry.resolve.assert_awaited_once_with(self.binding)
            run = await audited_run(catalog, "r1")
            schemas = await RunToolkit(run).get_tool_schemas()
            self.assertEqual({s["function"]["name"] for s in schemas}, {"local_lookup", "alarms"})
            result = await run.call("equipment", "status", {"id": 2})
            self.assertEqual(result.structured_content, {"status": "ok"})
            for name, args in [("extra", {}), ("status", {"id": "2"})]:
                with self.assertRaises(ToolCallError):
                    await run.call("equipment", name, args)
            self.transport.call.assert_awaited_once_with(self.endpoint, "status", {"id": 2}, before_send=ANY, received=ANY)

    async def test_only_matching_contracts_recover_and_old_requests_cannot_call_revoked_tools(self):
        schema = {"type": "object", "required": ["a", "b"],
                  "properties": {"a": {"enum": [1, 2]}, "b": {"const": [1, 2]}}}
        reordered = {"properties": {"b": {"const": [1, 2]}, "a": {"enum": [2, 1]}},
                     "type": "object", "required": ["b", "a"]}
        self.endpoint.schemas["alarms"] = schema
        self.transport.list_tools.return_value = [Tool(name="alarms", input_schema=reordered)]
        async with self.catalog() as catalog:
            first = await audited_run(catalog, "first")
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
            records = []
            run = await audited_run(catalog, "run-99", records)
            for name, raw, state in [("status", '{"id":1}', "error"),
                                     ("alarms", '{"id":"123"}', "error"),
                                     ("alarms", '{"id":123}', "success")]:
                call = ToolCallBlock(id="call", name=name, input=raw)
                result = [item async for item in RunToolkit(run).call_tool(call, AgentState())][-1]
                self.assertEqual(result.state, state)
            self.assertEqual([(row.tool_name, row.reason, row.outcome) for row in records], [
                ("status", "denied", "not_executed"), ("alarms", "invalid_arguments", "not_executed"),
                ("alarms", None, "success")])
            self.transport.call.assert_awaited_once_with(self.endpoint, "alarms", {"id": 123},
                                                        before_send=ANY, received=ANY)

    async def test_concurrent_refresh_cannot_restore_service_invalidated_by_a_call(self):
        started, release = asyncio.Event(), asyncio.Event()
        async def slow(endpoint):
            started.set()
            await release.wait()
            return [Tool(name="alarms", input_schema=SCHEMA)]
        async with self.catalog() as catalog:
            first = await audited_run(catalog, "first")
            self.transport.list_tools.side_effect = slow
            previous = self.transport.list_tools.await_count
            runs = [asyncio.create_task(catalog.for_run(str(n))) for n in range(3)]
            await asyncio.wait_for(started.wait(), 1)
            self.transport.call.side_effect = ConnectionError("sensitive detail")
            with self.assertLogs("app.framework.tools") as logs, self.assertRaises(ToolCallError) as error:
                await first.call("equipment", "alarms", {"id": 2})
            self.assertNotIn("sensitive", str(error.exception) + str(logs.output))
            release.set()
            for run in await asyncio.gather(*runs):
                self.assertFalse(run.remote_model_names)
            self.assertEqual(self.transport.list_tools.await_count - previous, 1)

    async def test_model_collisions_keep_local_tool_and_service_qualified_business_calls(self):
        self.binding = replace(self.binding, model_tools=None)
        self.registry.read_bindings.return_value["equipment"] = self.binding
        other = replace(self.binding, name="orders")
        self.registry.read_bindings.return_value[other.name] = other
        self.endpoint.schemas["local_lookup"] = SCHEMA
        self.transport.list_tools.return_value.append(Tool(name="local_lookup", input_schema=SCHEMA))
        async with self.catalog() as catalog:
            records = []
            run = await audited_run(catalog, "collision", records)
            self.assertFalse(run.remote_model_names)
            from agentscope.exception import ToolNotFoundError
            with self.assertRaises(ToolNotFoundError):
                await RunToolkit(run).check_tool_available("status", [])
            row, = records
            self.assertEqual((row.service_name, row.reason, row.source), (None, "denied", "unknown"))
            self.assertEqual([s["function"]["name"] for s in await RunToolkit(run).get_tool_schemas()], ["local_lookup"])
            for service in ["equipment", "orders"]:
                self.assertEqual(await run.call(service, "local_lookup", {"id": 2}), RESULT)

    async def test_business_tool_failure_keeps_other_tools_of_same_service_available(self):
        replies = iter([CallToolResult(content=[], is_error=True), RESULT])

        async def dispatch(endpoint, name, arguments, *, before_send, received):
            await before_send()
            result = next(replies)
            received(result)
            return result

        self.transport.call.side_effect = dispatch
        async with self.catalog() as catalog:
            run = await audited_run(catalog, "report")
            with self.assertRaises(ToolCallError):
                await run.call("equipment", "status", {"id": 3})
            self.assertEqual(await run.call("equipment", "alarms", {"id": 3}), RESULT)
            self.assertEqual(self.transport.call.await_count, 2)


    async def test_unresolvable_external_schema_does_not_advertise_an_unverifiable_tool(self):
        schema = {"type": "object", "properties": {"q": {"$ref": "https://schema.invalid/args.json"}}}
        self.endpoint.schemas["alarms"] = schema
        self.transport.list_tools.return_value = [Tool(name="alarms", input_schema=schema)]
        async with self.catalog() as catalog:
            run = await audited_run(catalog, "refs")
            self.assertFalse(run.remote_model_names)
            with self.assertRaises(ToolCallError):
                await run.call("equipment", "alarms", {})


    async def test_first_policy_connection_failure_recovers_without_reloading_a_healthy_policy(self):

        policy = {"equipment": self.binding}
        self.registry.read_bindings.side_effect = RegistryError("connection failed", retryable=True)
        async with self.catalog(recovery_interval=0.01) as catalog:
            self.assertEqual((await catalog.for_run("initial")).unavailable, ["远程工具配置暂不可用"])
            self.registry.read_bindings.assert_awaited_once()
            self.registry.read_bindings.side_effect = None
            self.registry.read_bindings.return_value = policy
            async with asyncio.timeout(1):
                while True:
                    run = await catalog.for_run("restored")
                    if "alarms" in run.remote_model_names:
                        break
                    await asyncio.sleep(0.01)
            reads = self.registry.read_bindings.await_count
            await asyncio.sleep(0.04)
            self.assertEqual(self.registry.read_bindings.await_count, reads)

    async def test_call_timeout_marks_service_offline_and_recovers_without_replay(self):

        async def stall(endpoint, name, arguments, *, before_send, received):
            await before_send()
            await asyncio.sleep(0.3)
            return RESULT

        self.transport.call.side_effect = stall
        async with self.catalog(call_timeout=0.03, recovery_interval=0.15) as catalog:
            run = await audited_run(catalog, "first")
            with self.assertRaisesRegex(ToolCallError, "无法核实"):
                await run.call("equipment", "status", {"id": 2})
            self.assertFalse((await catalog.for_run("offline")).remote_model_names)
            async with asyncio.timeout(2):
                while not (await catalog.for_run("recovery")).remote_model_names:
                    await asyncio.sleep(0.02)
            self.transport.call.assert_awaited_once()

    async def test_list_timeout_does_not_disable_local_tools_or_delay_the_next_run(self):
        async def stalled(endpoint):
            await asyncio.Event().wait()
        self.transport.list_tools.side_effect = stalled
        async with self.catalog(discovery_timeout=0.02) as catalog:
            run = await audited_run(catalog, "offline")
            self.assertEqual([s["function"]["name"] for s in await RunToolkit(run).get_tool_schemas()],
                             ["local_lookup"])
            self.assertEqual(self.transport.list_tools.await_count, 1)

    async def test_endpoint_has_its_own_budget_after_registration(self):
        async def slow_list(endpoint):
            await asyncio.sleep(0.07)
            return self.transport.list_tools.return_value

        self.transport.list_tools.side_effect = slow_list
        with patch.dict("os.environ", NACOS_QUERY_TIMEOUT_SECONDS="0.04", MCP_DISCOVERY_TIMEOUT_SECONDS="0.4"):
            async with self.catalog() as catalog:
                self.assertEqual(catalog.registry_timeout, 0.04)
                self.assertEqual(catalog.discovery_timeout, 0.4)
                await self.wait_for(lambda: catalog.services["equipment"].endpoint is not None)
                self.assertEqual((await catalog.for_run("slow")).remote_model_names, {"alarms"})

    async def test_invalid_timeout_is_rejected_without_logging_input(self):
        for invalid in ["0", "-1", "NaN", "inf", "private-value"]:
            with patch.dict("os.environ", MCP_DISCOVERY_TIMEOUT_SECONDS=invalid):
                with self.assertRaisesRegex(ValueError, "^MCP_DISCOVERY_TIMEOUT_SECONDS "):
                    async with self.catalog():
                        self.fail("invalid timeout accepted")

    async def test_catalog_failures_omit_invalid_service_and_exception_details(self):
        self.registry.read_bindings.side_effect = RegistryError("private-config\nforged")
        self.transport.list_tools.side_effect = type("private-error", (ConnectionError,), {})("private-url")
        with self.assertLogs("app.framework.tools", "DEBUG") as logs, self.assertLogs(
                "uvicorn.error.mcp_audit", "INFO") as changes:
            async with self.catalog(static_bindings=self.fixed("private-service\nforged")) as catalog:
                self.assertFalse(catalog.snapshot("inspect").remote_model_names)
        for marker in ("private-", "forged"):
            self.assertNotIn(marker, str(logs.output + changes.output))
        records = [json.loads(record.getMessage()) for record in logs.records]
        self.assertEqual({(row["source"], row["reason"]) for row in records},
                         {("nacos", "registry_error"), ("static", "connection_error")})
        failure, = [row for row in records if row["source"] == "static"]
        self.assertEqual(failure["stage"], "tools/list")
        for key in ("static_ms", "tools/list_ms"):
            self.assertGreaterEqual(failure[key], 0)
            self.assertLessEqual(failure[key], failure["elapsed_ms"])

    async def test_distinct_transport_failures_keep_independent_recovery_delays(self):
        self.transport.list_tools.side_effect = [
            ConnectionError("private-url"), ConnectionResetError("private-reset"),
            self.transport.list_tools.return_value,
        ]
        async with self.catalog() as catalog:
            for _ in range(2):
                catalog.recover_services()
                await catalog.services["equipment"].pending
            self.assertEqual(catalog.snapshot("restored").remote_model_names, {"alarms"})

    async def test_one_transient_refresh_failure_retains_only_verified_tools(self):
        async with self.catalog() as catalog:
            self.transport.list_tools.side_effect = TimeoutError("private-url")
            with self.assertLogs("app.framework.tools", "WARNING") as logs:
                self.assertEqual((await catalog.for_run("once")).remote_model_names, {"alarms"})
                self.assertFalse((await catalog.for_run("twice")).remote_model_names)
                state = catalog.services["equipment"]
                await catalog.refresh(state)
            warnings = "\n".join(logs.output)
            self.assertNotIn("private-url", warnings)
            records = [json.loads(record.getMessage()) for record in logs.records]
            failures = [row for row in records if row["status"] == "failed"]
            self.assertEqual(len(failures), 1)
            failure, = failures
            self.assertEqual((failure["stage"], failure["reason"]), ("tools/list", "timeout"))
            self.assertGreaterEqual(failure["elapsed_ms"], 0)
            self.transport.list_tools.side_effect = None
            await catalog.refresh(state)
            self.assertEqual((await catalog.for_run("recovered")).remote_model_names, {"alarms"})
            self.transport.call.assert_not_awaited()

    async def test_failed_refresh_retries_listing_and_honors_revocation(self):
        async with self.catalog(recovery_interval=0.03) as catalog:
            self.transport.list_tools.side_effect = ExceptionGroup("transport", [ConnectionResetError()])
            run = await audited_run(catalog, "retained")
            self.assertEqual(run.remote_model_names, {"alarms"})
            self.transport.list_tools.side_effect = None
            self.transport.list_tools.return_value = []
            await self.wait_for(lambda: not catalog.services["equipment"].targets)
            with self.assertRaises(ToolCallError):
                await run.call("equipment", "alarms", {"id": 1})
            self.transport.call.assert_not_awaited()

    async def test_offline_retries_back_off_but_notifications_can_recover_immediately(self):
        self.transport.list_tools.side_effect = TimeoutError()
        async with self.catalog() as catalog:
            state = catalog.services["equipment"]
            for expected in (2, 2, 3, 3, 3, 3, 4):
                catalog.recover_services()
                await state.pending
                self.assertEqual(self.transport.list_tools.await_count, expected)
            self.transport.list_tools.side_effect = None
            await self.registry.watch_service.await_args.args[1]()
            await state.checking
            await state.pending
            self.assertIn("alarms", state.targets)
            self.assertEqual(state.skip_retries, 0)
            self.assertFalse(state.retry)
            self.transport.call.assert_not_awaited()

    async def test_temporary_timeout_cannot_restore_model_access_after_revocation(self):
        async with self.catalog() as catalog:
            self.transport.list_tools.side_effect = TimeoutError()
            state = catalog.services["equipment"]
            await self.publish({"equipment": replace(self.binding, model_tools=frozenset())})
            await catalog.policy_task
            await state.checking
            await state.pending
            self.assertIn("alarms", state.targets)
            self.assertFalse(state.targets["alarms"].model_allowed)

    async def test_explicit_denial_and_mixed_failures_clear_verified_endpoint_immediately(self):
        for failure in [PermissionError(), ExceptionGroup("mixed", [TimeoutError(), ValueError()])]:
            self.transport.list_tools.side_effect = None
            async with self.catalog() as catalog:
                self.transport.list_tools.side_effect = failure
                self.assertFalse((await catalog.for_run("denied")).remote_model_names)
