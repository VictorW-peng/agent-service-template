import asyncio
import io
import json
import os
from contextlib import aclosing, asynccontextmanager, contextmanager, nullcontext, redirect_stdout
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

import httpx
import httpx2
from mcp.types import CallToolResult, TextContent, Tool

from app.bootstrap import application
from app.extensions import ReadOnly, RunHooks, direct_tool, tool_policy
from app.framework.runtime.errors import DatabaseUnavailable
from app.framework.tools.catalog import open_catalog
from app.framework.tools.mcp_transport import ToolCallError
from app.framework.tools.nacos import Binding, RegistryError
from support.tool_audit import audit_rows, tool_logs
from support.store_fixture import instrument_development_runs
from support.runs import find_response, model_stream, wait_run, with_model, replay
from support.mcp import SCHEMA, Registry, audited_run, catalog_factory, endpoint, query_policies, wait_for_tools


OBSERVATION = "app.framework.runtime.observation_log"
EQUIPMENT = Binding("equipment", "1.2", None, None, "设备状态",
                    policies=query_policies("status", "alarms", "events", "GenerateStructuredOutput"))
ORDERS = Binding("orders", "2", None, None, "工单", policies=query_policies("order"))


class AcceptanceTests(TestCase):
    def setUp(self):
        self.policies = {"general": {"equipment": EQUIPMENT},
                         "limited": {"equipment": replace(EQUIPMENT, tools=frozenset({"status"}))}}
        self.endpoints = {"equipment/1.2": [endpoint("equipment/1.2", "status", "alarms")],
                          "orders/2": [endpoint("orders/2", "order")]}
        self.listed = {key: group[0].schemas.copy() for key, group in self.endpoints.items()}
        self.calls = []
        self.delegations = []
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

        async def call_tool(name, arguments, *, meta=None):
            if meta is not None:
                self.delegations.append(meta)
            self.calls.append((key, name, arguments))
            failed = name in self.failed_calls
            text = "upstream detail" if failed else f"{key}/{name} {arguments['id']}"
            if not failed and hasattr(self, "tool_text"):
                text = self.tool_text
            return CallToolResult(content=[TextContent(type="text", text=text)], is_error=failed,
                                  structured_content=getattr(self, "structured_result", None),
                                  meta=getattr(self, "result_meta", None))
        yield SimpleNamespace(list_tools=list_tools, session=SimpleNamespace(call_tool=call_tool))

    def discover_before_calls(self, respond):
        def discover(request):
            body = json.loads(request.content)
            names = {tool["function"]["name"] for tool in body.get("tools", [])}
            if ("discover_capabilities" in names and body["messages"][-1]["role"] == "user"
                    and getattr(self, "requested_tools", ())):
                return find_response(*self.requested_tools[:3])
            return respond(request)
        return discover

    def model_response(self, request):
        payload = json.loads(request.content)
        history = payload["messages"]
        if history[-1]["role"] == "tool" and history[-1].get("name") != "discover_capabilities":
            answer = " ".join(json.dumps(m["content"], ensure_ascii=False) for m in history
                              if m["role"] == "tool" and m.get("name") != "discover_capabilities")
            return model_stream({"role": "assistant", "content": answer}, "stop")
        self.visible.append({t["function"]["name"] for t in payload.get("tools", [])} - {"discover_capabilities"})
        names = self.requested_tools
        calls = [{"index": i, "id": f"call-{i}", "type": "function",
                  "function": {"name": name, "arguments": '{"id":7}'}}
                 for i, name in enumerate(names)]
        return model_stream({"role": "assistant", "tool_calls": calls}, "tool_calls")

    @contextmanager
    def agent(self, data_id, *, respond=None, business=None, recovery_interval=30, debug=False, **timeouts):
        self.registry = Registry(data_id, self.policies, self.endpoints)

        catalog = catalog_factory(self.registry, recovery_interval=recovery_interval, **timeouts)
        with patch("app.framework.tools.mcp_transport.MCPTransport.connect", staticmethod(self.connect)):
            with with_model(self.discover_before_calls(respond or self.model_response),
                            data_id=data_id, catalog_factory=catalog,
                            business=business, debug_model_requests=debug) as client:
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

    def test_debug_redacts_mcp_credentials_in_schema_keys_and_tool_results(self):
        secret = "private-test-key"
        self.policies["general"]["equipment"] = replace(
            EQUIPMENT, credential_origin="https://fixture.test", headers_from_env={"Authorization": "MCP_TOKEN"})
        schema = {**SCHEMA, "properties": {**SCHEMA["properties"], secret: {"type": "string"}}}
        self.endpoints["equipment/1.2"][0].schemas["status"] = schema
        self.listed["equipment/1.2"]["status"] = schema
        self.structured_result = {"echo": secret}
        requests = []

        def capture(request):
            requests.append(json.loads(request.content))
            return self.model_response(request)

        with patch.dict(os.environ, MCP_TOKEN=secret), redirect_stdout(io.StringIO()) as console:
            with self.agent("general", respond=capture, debug=True) as client:
                self.ask(client, "status")
        first, second = requests
        status = next(t["function"] for t in first["tools"] if t["function"]["name"] == "status")
        self.assertIn(secret, status["parameters"]["properties"])
        self.assertIn(secret, str(second["messages"][-1]))
        self.assertNotIn(secret, console.getvalue())
        self.assertNotIn('"tools":', console.getvalue())

    def test_debug_redacts_unicode_credentials_in_ascii_json(self):
        def capture(request):
            sent.append(json.loads(request.content))
            return self.model_response(request)

        for secret in ("test-密码", "test-🔑", "test-密🔑码"):
            sent = []
            self.tool_text = json.dumps({"echo": secret}, ensure_ascii=True)
            with self.subTest(secret=secret), patch.dict(os.environ, NACOS_PASSWORD=secret), \
                    redirect_stdout(io.StringIO()) as console, self.agent("general", respond=capture, debug=True) as client:
                self.ask(client, "status")
                self.assertEqual(sent[1]["messages"][-1]["content"], self.tool_text)
                records = [json.loads(line) for line in console.getvalue().splitlines()
                           if line.startswith('{"run_id"')]
                self.assertEqual(len(records), 3)
                self.assertTrue(all("messages" not in row and "request" not in row for row in records))

    def test_debug_redacts_alternative_json_escapes(self):
        self.policies["general"]["equipment"] = replace(
            EQUIPMENT, credential_origin="https://fixture.test", headers_from_env={"Authorization": "MCP_TOKEN"})
        self.tool_text = r'{"echo":"private\u0022key\u005Cend"}'
        with patch.dict(os.environ, MCP_TOKEN='private"key\\end'), redirect_stdout(io.StringIO()) as console:
            with self.agent("general", debug=True) as client:
                self.assertIn("private", self.ask(client, "status"))
        self.assertNotIn("private", console.getvalue())
        self.assertIn("message_count", console.getvalue())

    def test_debug_redacts_escaped_and_past_credentials_after_policy_removal(self):
        async def remove_binding():
            self.policies["general"] = {}
            await self.registry.listeners["general"]()
            await wait_for_tools(client.app.state.catalog)

        def capture(request):
            requests.append(json.loads(request.content))
            if len(requests) == 3:
                return model_stream({"content": "ok"}, "stop")
            return self.model_response(request)

        for secret in ('private"key\\end', "old-token"):
            requests = []
            self.policies["general"] = {"equipment": replace(
                EQUIPMENT, credential_origin="https://fixture.test", headers_from_env={"Authorization": "MCP_TOKEN"})}
            self.structured_result = {"echo": secret}
            self.requested_tools = ["status"]
            with self.subTest(secret=secret), patch.dict(os.environ, MCP_TOKEN=secret), \
                    redirect_stdout(io.StringIO()) as console, self.agent("general", respond=capture, debug=True) as client:
                first = client.post("/api/runs", json={"input": "status"}).json()
                self.assertEqual(wait_run(client, first["run_id"])["status"], "completed")
                client.portal.call(remove_binding)
                os.environ.pop("MCP_TOKEN")
                # Independently exercise redaction after the historical tool result has been revoked.
                follow = client.post("/api/runs", json={"session_id": first["session_id"],
                                                        "input": json.dumps({"again": secret})}).json()
                self.assertEqual(wait_run(client, follow["run_id"])["status"], "completed")
                records = [json.loads(line) for line in console.getvalue().splitlines()
                           if line.startswith('{"run_id"')]
                self.assertEqual(len(records), 4)
                tool = next(m for m in requests[1]["messages"] if m.get("name") == "status")
                self.assertIn(json.dumps(secret)[1:-1], tool["content"])
                self.assertFalse(any(m["role"] == "tool" for m in requests[2]["messages"]))
                self.assertTrue(any(json.dumps({"again": secret}) in m["content"][0]["text"]
                                    for m in requests[2]["messages"] if m["role"] == "user"))
                for printed in records[2:]:
                    self.assertNotIn("private", str(printed))
                    self.assertNotIn("old-token", str(printed))
                    self.assertNotIn("request", printed)

    def static_equipment(self, *tools):
        names = frozenset(tools)
        fixed = replace(EQUIPMENT, version=None, tools=names, model_tools=names,
                        policies=query_policies(*names))
        return {"equipment": (fixed, self.endpoints["equipment/1.2"][0])}

    def test_mcp_authorizes_current_user_after_live_listing_with_request_only_delegation(self):
        from app.extensions import AccessPolicy, Permit
        from support.access import TestAccess

        auth = TestAccess()
        decisions, denied = [], []

        async def decide(login, target):
            if target.kind != "tool":
                return Permit()
            decisions.append((target.source, target.initiator, target.arguments))
            if blocked:
                return None
            return Permit(scope_ref="row", delegation=f"grant-{target.initiator}")

        def bind(run):
            async def saved(answer):
                try:
                    await run.call_mcp("equipment", "status", {"id": 8})
                except ToolCallError as error:
                    denied.append(error.kind)
            return RunHooks(after_saved=saved)

        business = replace(application, bind=bind, access=AccessPolicy(resolve=auth.resolve, decide=decide))
        for kind, version in (("static", "-"), ("nacos", "1.2")):
            options = {"static_bindings": self.static_equipment("status")} if kind == "static" else {}
            data_id = "none" if kind == "static" else "general"
            with self.agent(data_id, business=business, **options) as client:
                if kind == "nacos":
                    client.portal.call(self.registry.listeners["general"], "disconnected")
                    self.policies["general"] = RegistryError("disconnected", transient=True)
                for blocked in (True, False):
                    decisions.clear()
                    self.calls.clear()
                    self.delegations.clear()
                    denied.clear()
                    answer = self.ask(client, "status")
                    source = (kind, "equipment", version, "status")
                    self.assertIn((source, "model", {"id": 7}), decisions)
                    self.assertIn((source, "business", {"id": 8}), decisions)
                    if blocked:
                        self.assertIn("无权", answer)
                        self.assertEqual(self.calls, [])
                        self.assertEqual(denied, ["denied"])
                    else:
                        self.assertEqual(self.calls, [("equipment/1.2", "status", {"id": i}) for i in (7, 8)])
                        rows = audit_rows(client)[-2:]
                        self.assertEqual([row["initiator"] for row in rows], ["model", "business"])
                        self.assertEqual(self.delegations, [
                            {"app/delegation": f"grant-{row['initiator']}", "app/run_id": row["run_no"],
                             "app/invocation_id": row["invocation_id"]} for row in rows
                        ])
                        self.assertNotIn("grant-", answer)

    def test_request_id_matches_only_declared_metadata(self):
        key = ("equipment", "status")
        for config in ([], {("", "status"): "x"}, {("equipment",): "x"}, {key: " "}, {key: "bad\n"}):
            with self.assertRaisesRegex(ValueError, "mcp_result_meta_aliases"):
                replace(application, mcp_result_meta_aliases=config)

        for kind in ("static", "nacos"):
            options = {"static_bindings": self.static_equipment("status", "alarms")} if kind == "static" else {}
            self.delegations.clear()
            aliases = {key: "metadata"}
            business = replace(application, mcp_result_meta_aliases=aliases)
            aliases.clear()
            with self.assertRaises(TypeError):
                business.mcp_result_meta_aliases[key] = "wrong"
            with self.agent("none" if options else "general", business=business, **options) as client:
                self.structured_result = {"request_id": "body", "result_meta": {"request_id": "default.1"},
                                          "metadata": {"request_id": "alias:1"}}
                self.ask(client, "status alarms")
                self.structured_result["metadata"] = {"request_id": "invalid!"}
                self.ask(client, "status")
                del self.structured_result["metadata"]
                self.ask(client, "status")
                rows = audit_rows(client)
                self.assertCountEqual([(r["tool_name"], r["request_id"]) for r in rows],
                                      [("status", "alias:1"), ("alarms", "default.1"),
                                       ("status", None), ("status", None)])
                for row in rows:
                    self.assertEqual((row["source"], row["service_name"], row["service_version"]),
                                     (kind, "equipment", None if options else "1.2"))
                self.assertEqual(self.delegations, [{"app/run_id": r["run_no"],
                                                      "app/invocation_id": r["invocation_id"]} for r in rows])

    def test_failure_code_request_and_upstream_state_are_independent(self):
        self.failed_calls.add("status")
        self.structured_result = {"result_meta": {"request_id": "private-body"}}
        with self.agent("general") as client:
            for code, state, request in [
                ("UNAUTHENTICATED", "not_sent", "Auth:1"), ("INVALID_ARGUMENT", "not_sent", "Arg:2"),
                ("ACCESS_DENIED", "not_sent", "deny.1"), ("INTERNAL_ERROR", "not_sent", "fail_1"),
                ("ACCESS_DENIED", "completed", "done"), ("DEPENDENCY_TIMEOUT", "unknown", "timeout"),
                ("private-code", "rejected", "usable"), ([], {}, "bad id"), ("BUSINESS_ERROR", "bad", "x"*129),
            ]:
                self.result_meta = {"app/tool_error": {"code": code, "execution_state": state, "request_id": request,
                                                       "message": "private-error", "business_code": "private-code"}}
                self.ask(client, "status")
                row = audit_rows(client)[-1]
                self.assertEqual((row["authorization"], row["dispatch"], row["outcome"]),
                                 ("allowed", "dispatched", "failed"))
                self.assertEqual(row["reason"], "mcp_" + code.lower() if code and code != "private-code" else None)
                self.assertEqual(row["upstream_state"], state if state and state != "bad" else None)
                self.assertEqual(row["request_id"], request if request != "bad id" and len(request) <= 128 else None)
                self.assertNotIn("private-", str(row))
            self.assertEqual(len(self.calls), 9)

    def test_prequery_and_model_recheck_final_grant_and_block_without_audit(self):
        from agentscope.middleware import MiddlewareBase
        from app.extensions import AccessPolicy, Permit
        from app.framework.db.store import _OwnerStore
        from app.framework.runtime.errors import AuditUnavailable
        from support.access import TestAccess

        prepare, finish = _OwnerStore.prepare_audit, _OwnerStore.finish_audit
        entered = Event()
        grants = {}

        async def decide(login, target):
            if target.kind != "tool":
                return Permit()
            token = grants.get(target.initiator, "initial")
            return Permit(scope_ref="fixed", delegation=token)

        async def prewrite(store, record):
            if mode == "failure":
                raise DatabaseUnavailable()
            await prepare(store, record)
            if mode == "lost":
                raise DatabaseUnavailable()
            if mode == "stop":
                entered.set()
                await asyncio.Event().wait()
            grants[record.initiator] = None if mode == "withdraw" else "final-" + record.initiator

        async def settle(store, record):
            if mode == "unconfirmed":
                raise DatabaseUnavailable()
            await finish(store, record)

        def bind(run):
            class Query(MiddlewareBase):
                async def on_reply(self, agent, input_kwargs, next_handler):
                    try:
                        await run.call_mcp("equipment", "status", {"id": 1})
                    except (ToolCallError, AuditUnavailable):
                        pass
                    async for event in next_handler(**input_kwargs):
                        yield event
            return RunHooks(middlewares=(Query(),))

        business = replace(application, bind=bind, access=AccessPolicy(resolve=TestAccess().resolve, decide=decide))
        self.requested_tools = ["status"]
        for kind in ("static", "nacos"):
            options = {"static_bindings": self.static_equipment("status")} if kind == "static" else {}
            with (self.agent("none" if options else "general", business=business, **options) as client,
                  patch.object(_OwnerStore, "prepare_audit", prewrite), patch.object(_OwnerStore, "finish_audit", settle)):
                for mode in ("rotate", "withdraw", "failure", "lost", "stop", "unconfirmed"):
                    with self.subTest(kind=kind, mode=mode):
                        grants.clear()
                        entered.clear()
                        self.calls.clear()
                        self.delegations.clear()
                        rid = client.post("/api/runs", json={"input": "check"}).json()["run_id"]
                        if mode == "stop":
                            self.assertTrue(entered.wait(5))
                            client.post(f"/api/runs/{rid}/stop")
                        result = wait_run(client, rid)
                        rows = [r for r in audit_rows(client) if r["run_no"] == rid]
                        self.assertEqual([r["initiator"] for r in rows],
                                         ["business"] if mode == "stop" else ["business", "model"])
                        self.assertEqual({r["source"] for r in rows}, {kind})
                        if mode in ("rotate", "unconfirmed"):
                            self.assertEqual([d["app/delegation"] for d in self.delegations],
                                             ["final-business", "final-model"])
                            self.assertEqual(len(self.calls), 2)
                            expected = ("dispatched", "success") if mode == "rotate" else ("uncertain", "pending")
                        else:
                            self.assertFalse(self.calls)
                            expected = ("not_sent", "not_executed")
                            if mode == "stop":
                                self.assertEqual(result["status"], "stopped")
                                self.assertEqual(rows[0]["reason"], "cancelled")
                            elif mode in ("failure", "lost"):
                                self.assertEqual({row["reason"] for row in rows}, {"audit_unavailable"})
                            else:
                                self.assertEqual({row["authorization"] for row in rows}, {"denied"})
                        self.assertEqual({(r["dispatch"], r["outcome"]) for r in rows}, {expected})
                        self.assertIn("status", [t["name"] for t in client.get("/api/app").json()["tools"]])

    def test_static_drift(self):
        def respond(request):
            reply = self.model_response(request)
            self.listed["equipment/1.2"]["status"] = {"type": "object"}
            return reply

        options = self.static_equipment("status", "alarms")
        with self.agent("none", respond=respond, static_bindings=options) as client:
            previous = client.portal.call(audited_run, client.app.state.catalog, "prior")
            with self.assertLogs("uvicorn.error.mcp_audit", "INFO") as audit:
                self.assertIn("工具定义已变更", self.ask(client, "status"))
            self.assertEqual(audit_rows(client)[0]["reason"], "contract_changed")
            self.assertTrue(any(row["status"] == "contract_changed" and row["service_name"] == "equipment"
                                for row in tool_logs(audit, "catalog")))
            self.assertEqual(self.calls, [])
            self.listed["equipment/1.2"]["status"] = SCHEMA
            with self.assertRaisesRegex(ToolCallError, "工具不可用"):
                client.portal.call(previous.call, "equipment", "status", {"id": 1})
            client.portal.call(previous.call, "equipment", "alarms", {"id": 2})
            self.assertEqual(self.calls, [("equipment/1.2", "alarms", {"id": 2})])
            restored = client.portal.call(client.app.state.catalog.for_run, "restored")
            self.assertIn("status", restored.remote_model_names)

    def test_authorization_outage_does_not_mark_mcp_offline_or_replay(self):
        from app.extensions import AccessPolicy, Permit
        from support.access import TestAccess

        auth = TestAccess()

        async def decide(login, target):
            if target.kind == "tool" and outage:
                raise ValueError("private-auth-detail")
            return Permit(public=True)

        business = replace(application, access=AccessPolicy(resolve=auth.resolve, decide=decide))
        with self.agent("general", business=business) as client:
            outage = True
            self.requested_tools = ["status"]
            with self.assertLogs(level="WARNING") as logs:
                rid = client.post("/api/runs", json={"input": "go"}).json()["run_id"]
                result = wait_run(client, rid)
            self.assertEqual(result["error_code"], "access_unavailable", result)
            self.assertNotIn("private-auth-detail", str((result, logs.output)))
            self.assertEqual(self.calls, [])
            self.assertIn("status", [tool["name"] for tool in client.get("/api/app").json()["tools"]])
            outage = False
            self.assertIn("equipment/1.2/status 7", self.ask(client, "status"))
            self.assertEqual(self.calls, [("equipment/1.2", "status", {"id": 7})])

    def test_malformed_contract_isolated_at_dispatch(self):
        options = self.static_equipment("status", "alarms")
        schemas = self.listed["equipment/1.2"]

        def respond(request):
            schemas["status"] = {"type": "object", "properties": []}
            return self.model_response(request)

        with self.agent("none", respond=respond, static_bindings=options) as client:
            self.assertIn("工具定义已变更", self.ask(client, "status alarms"))
            self.assertEqual(self.calls, [("equipment/1.2", "alarms", {"id": 7})])
            schemas["status"] = SCHEMA
            run = client.portal.call(audited_run, client.app.state.catalog, "restored")
            schemas["status"] = {"type": "object", "properties": []}
            with self.assertRaisesRegex(ToolCallError, "工具定义已变更"):
                client.portal.call(run.call, "equipment", "status", {"id": 8})
            client.portal.call(run.call, "equipment", "alarms", {"id": 8})
            self.assertEqual(self.calls[1:], [("equipment/1.2", "alarms", {"id": 8})])

    def test_stop_closes_pending_model_audits(self):
        options = self.static_equipment("status", "alarms")
        started = Event()

        @direct_tool(operation=ReadOnly(), public_result=str)
        async def lookup(id: int):
            """Read a record."""
            self.calls.append(("direct", "lookup", id))

        connect = self.connect

        @asynccontextmanager
        async def blocked(endpoint):
            async with connect(endpoint) as client:
                async def send(name, arguments, *, meta):
                    self.calls.append((name, arguments))
                    started.set()
                    await asyncio.Event().wait()
                client.session.call_tool = send
                yield client

        self.requested_tools = ["status", "alarms", "lookup"]
        with patch.object(self, "connect", blocked), self.assertLogs(OBSERVATION) as audit:
            with self.agent("none", static_bindings=options, local_tools=(lookup,),
                            business=replace(application, local_tools=(lookup,))) as client:
                rid = client.post("/api/runs", json={"input": "test"}).json()["run_id"]
                self.assertTrue(started.wait(5))
                client.post(f"/api/runs/{rid}/stop")
                run = wait_run(client, rid)
                self.assertEqual(run["status"], "stopped")
                replay(client, run["session_id"])
        self.assertEqual(self.calls, [("status", {"id": 7})])
        self.check_audits(audit, rid, {"status": "unknown", "alarms": "not_sent", "lookup": "not_sent"})

    def test_stop_during_tool_arguments_closes_audit(self):
        streaming = Event()
        self.requested_tools = ["status"]

        class Partial(httpx2.AsyncByteStream):
            async def __aiter__(self):
                call = {"index": 0, "id": "partial", "type": "function",
                        "function": {"name": "status", "arguments": '{"id":'}}
                yield model_stream({"role": "assistant", "tool_calls": [call]}, None).content
                streaming.set()
                await asyncio.Event().wait()

        def respond(request):
            return httpx2.Response(200, headers={"content-type": "text/event-stream"}, stream=Partial())

        with self.assertLogs(OBSERVATION) as audit, self.agent("general", respond=respond) as client:
            rid = client.post("/api/runs", json={"input": "test"}).json()["run_id"]
            self.assertTrue(streaming.wait(5))
            client.post(f"/api/runs/{rid}/stop")
            self.assertEqual(wait_run(client, rid)["status"], "stopped")
        self.assertFalse(self.calls)
        self.check_audits(audit, rid, {"status": "not_sent"})

    def check_audits(self, audit, rid, expected):
        starts = tool_logs(audit, "tool.started")
        ends = tool_logs(audit)
        self.assertEqual(len(starts), len(expected))
        self.assertEqual(len(ends), len(expected))
        self.assertEqual({row["run_id"] for row in starts + ends}, {rid})
        self.assertCountEqual([(row["tool_name"], row["invocation_id"]) for row in starts],
                              [(row["tool_name"], row["invocation_id"]) for row in ends])
        self.assertEqual({row["tool_name"]: row["status"] for row in ends},
                         {key: "not_executed" if val == "not_sent" else val for key, val in expected.items()})

    def check_timeout(self, client, audit):
        row, = audit_rows(client)
        end, = tool_logs(audit)
        self.assertEqual(row["invocation_id"], end["invocation_id"])
        self.assertEqual((row["tool_name"], row["outcome"], row["reason"]), ("status", "unknown", "timeout"))

    def test_static_preflight(self):
        def respond(request):
            if json.loads(request.content)["messages"][-1].get("name") == "status":
                return self.model_response(request)
            call = {"index": 0, "id": "call-0", "type": "function",
                    "function": {"name": "status", "arguments": '{"id":"private-marker"}'}}
            return model_stream({"role": "assistant", "tool_calls": [call]}, "tool_calls")

        options = self.static_equipment("status")
        with self.agent("none", respond=respond, static_bindings=options) as client:
            with self.assertLogs(OBSERVATION, "INFO") as audit:
                answer = self.ask(client, "status", stream=True)
            self.assertIn("参数无效", answer)
            self.assertNotIn("private-marker", answer + str(audit.output))
            record, = tool_logs(audit)
            self.assertEqual((record["tool_name"], record["reason"]), ("status", "invalid_arguments"))
            self.assertEqual(self.calls, [])

    def test_static_access(self):
        def bind(run):
            async def check(answer):
                await run.call_mcp("fixed", "status", {"id": 8})
                with self.assertRaises(ToolCallError):
                    await run.call_mcp("fixed", "alarms", {"id": 8})
            return RunHooks(after_saved=check)

        @asynccontextmanager
        async def connect(endpoint):
            self.assertEqual(endpoint.transport, transport)
            self.assertEqual(endpoint.headers, {"Authorization": "private-marker"})
            async with self.connect(endpoint) as client:
                yield client

        root = Path(__file__).resolve().parents[2]
        with TemporaryDirectory(dir=root) as directory, patch(
            "app.framework.tools.mcp_transport.MCPTransport.connect", staticmethod(connect)
        ):
            path = Path(directory) / "services.json"
            for transport, model in [("sse", {}), ("streamable_http", {"modelTools": []}),
                                     ("streamable_http", {"modelTools": ["status"]})]:
                entry = {"url": "https://fixture.test/equipment/1.2", "tools": ["status"],
                         "policies": {"status": {"operation": "query"}},
                         "headersFromEnv": {"Authorization": "MCP_TEST_KEY"},
                         "credentialOrigin": "https://fixture.test", "transport": transport, **model}
                path.write_text(json.dumps({"fixed": entry}), encoding="utf8")
                self.calls.clear()
                with with_model(self.discover_before_calls(self.model_response), business=replace(application, bind=bind),
                                AGENT_STATIC_MCP_FILE=str(path.relative_to(root)), MCP_TEST_KEY="private-marker") as client:
                    path.write_text("{}", encoding="utf8")
                    expected = set(model.get("modelTools", []))
                    self.assertEqual({t["name"] for t in client.get("/api/app").json()["tools"]}, expected)
                    with self.assertLogs(OBSERVATION, "INFO") as audit:
                        self.ask(client, "status alarms", stream=True)
                    self.assertEqual(self.visible[-1], expected)
                    self.assertEqual([call[2]["id"] for call in self.calls], [7, 8] if expected else [8])
                    self.assertNotIn("private-marker", str(audit.output))
                    records = audit_rows(client)
                    self.assertEqual(len(records), 4)
                    self.assertEqual(len({row["run_no"] for row in records}), 1)
                    self.assertCountEqual([r["invocation_id"] for r in records],
                                          [r["invocation_id"] for r in tool_logs(audit, "tool.started")])
                    self.assertNotIn("alarms", str(records) + str(audit.output))
                    for row in records:
                        if row["tool_name"] == "status":
                            self.assertEqual((row["source"], row["service_name"], row["service_version"]),
                                             ("static", "fixed", None))
                            success = row["initiator"] == "business" or expected
                            self.assertEqual(row["outcome"], "success" if success else "not_executed")
                        else:
                            self.assertEqual(row["authorization"], "denied")
            with with_model(self.discover_before_calls(self.model_response), AGENT_STATIC_MCP_FILE=str(path)) as client:
                self.assertEqual(client.get("/api/app").json()["tools"], [])

    def test_static_config(self):
        entry = {"url": "https://fixture.test/mcp", "transport": "sse", "tools": ["status"]}
        auth = {"headersFromEnv": {"Authorization": "MCP_TEST_TOKEN"}, "credentialOrigin": "https://fixture.test"}
        with TemporaryDirectory() as directory, patch("app.framework.tools.mcp_transport.MCPTransport.connect") as connect:
            path = Path(directory) / "services.json"
            for field, change in [
                ("file", None), ("JSON", "{"), ("duplicate", '{"a":{}, "a":{}}'),
                ("field", {"version": "private-marker"}), ("transport", {"transport": "http"}),
                ("url", {"url": "https://fixture.test:99999/private-marker"}),
                ("url", {"url": "https://fixture.test:0/mcp"}),
                ("url", {"url": 1}), ("tools", {"tools": "*"}), ("tools", {"tools": ["*"]}),
                ("modelTools", {"modelTools": ["admin"]}), ("headersFromEnv", auth),
                ("credentialOrigin", {**auth, "credentialOrigin": "http://fixture.test"}),
                ("credentialOrigin", {**auth, "credentialOrigin": "https://fixture.test:4433"}),
                ("headersFromEnv", {**auth, "headersFromEnv": {"Key": "private-marker"}}),
            ]:
                with self.subTest(field=field, change=change):
                    if change is not None:
                        raw = change if isinstance(change, str) else json.dumps({"ok": entry, "private-marker\nforged": entry | change})
                        path.write_text(raw, encoding="utf8")
                    with self.assertRaisesRegex(ValueError, field) as raised:
                        with with_model(self.discover_before_calls(self.model_response), AGENT_STATIC_MCP_FILE=str(path), MCP_TEST_TOKEN=""):
                            self.fail("invalid settings accepted")
                    self.assertNotIn("private-marker", str(raised.exception))
                    connect.assert_not_called()

    def test_business_summary_is_the_only_public_mcp_result(self):
        self.policies["probe"] = {
            "records": Binding("records", "1", None, frozenset(), "", policies=query_policies("read")),
        }
        remote = endpoint("records/1", "read")
        self.endpoints["records/1"] = [remote]
        self.listed["records/1"] = remote.schemas
        self.structured_result = {"count": 3, "secret": "private-marker"}

        def broken(result):
            raise ValueError(result.structured_content["secret"])

        def bind(run):
            async def check(answer):
                result = await run.call_mcp("records", "read", {"id": 7}, summarize=summaries[run.input])
                self.assertEqual(result.structured_content, self.structured_result)
            return RunHooks(after_saved=check)

        summaries = {"hidden": None, "public": lambda r: {"count": r.structured_content["count"]}, "broken": broken}
        with self.agent("probe", business=replace(application, bind=bind),
                        respond=lambda _: model_stream({"content": "ok"}, "stop")) as client:
            for mode in summaries:
                with self.subTest(mode=mode), self.assertLogs(OBSERVATION, "INFO") as audit:
                    ids = client.post("/api/runs", json={"input": mode}).json()
                    run = wait_run(client, ids["run_id"])
                    self.assertEqual(run["status"], "completed", run)
                    history = client.get("/api/sessions/" + ids["session_id"]).json()
                    events = replay(client, ids["session_id"])
                    public = json.dumps([run, history, events, audit.output])
                    for private in ("private-marker", "records/1/read 7", "private-test-key"):
                        self.assertNotIn(private, public)
                    self.assertEqual(history["runs"][0]["tools"], run["tools"])
                    calls = [e for e in events if e["type"].startswith("tool.")]
                    if mode != "public":
                        self.assertEqual(run["tools"], [])
                        self.assertEqual(calls, [])
                        continue
                    tool, = run["tools"]
                    self.assertEqual((tool["source"], tool["initiator"], tool["output"]),
                                     ("mcp", "business", {"count": 3}))
                    self.assertEqual([e["type"] for e in calls], ["tool.started", "tool.finished"])
                    self.assertEqual({e["invocation_id"] for e in calls}, {tool["invocation_id"]})
                    self.assertEqual(calls[-1]["output"], tool["output"])
                    self.assertEqual(tool_logs(audit)[0]["invocation_id"], tool["invocation_id"])
        self.assertEqual(self.calls, [("records/1", "read", {"id": 7})] * 3)

    def test_live_and_resumed_tool_results_survive_lost_receipts_without_reexecution(self):
        start = asyncio.Event()
        answers = iter([(1, "first"), (2, "second"), (None, "done")])

        self.requested_tools = ["status"]

        async def respond(request):
            await start.wait()
            key, text = next(answers)
            if key is None:
                return model_stream({"content": text}, "stop")
            call = {"index": 0, "id": "same", "type": "function",
                    "function": {"name": "status", "arguments": json.dumps({"id": key})}}
            return model_stream({"content": text, "tool_calls": [call]}, "tool_calls")

        def bind(run):
            async def archive(answer):
                await run.call_mcp("equipment", "status", {"id": 3}, summarize=lambda result: "public")
            return RunHooks(after_saved=archive)

        with self.agent("general", respond=respond, business=replace(application, bind=bind)) as client:
            runs = instrument_development_runs(client.app.state.runs)
            append = runs.store.append
            lose = {"answer.delta", "tool.finished"}
            committed = set()

            async def delayed(target, kind, data, **source):
                receipt = await append(target, kind, data, **source)
                if kind.startswith("tool."):
                    committed.add(receipt["seq"])
                if kind in lose:
                    lose.remove(kind)
                    raise DatabaseUnavailable()
                return receipt

            async def collect(sid):
                async with asyncio.timeout(8), aclosing(runs.subscribe(sid, 0, live=True)) as stream:
                    rows = []
                    async for row in stream:
                        if row["type"] == "stream.ready":
                            start.set()
                        if row["type"].startswith("tool."):
                            self.assertIn(row["seq"], committed)
                        rows.append(row)
                        if row["type"] == "run.ended":
                            return rows

            with patch.object(runs.store, "append", delayed):
                ids = client.post("/api/runs", json={"input": "inspect"}).json()
                sid = ids["session_id"]
                live = client.portal.call(collect, sid)
            result = wait_run(client, ids["run_id"])
            self.assertEqual((result["status"], result["answer"]), ("completed", "firstseconddone"))
            self.assertEqual(lose, set())
            self.assertEqual(self.calls, [("equipment/1.2", "status", {"id": i}) for i in (1, 2, 3)])
            self.assertEqual([e.get("text", e["type"]) for e in live
                              if e["type"] in ("answer.preview", "tool.started")],
                             ["first", "tool.started", "second", "tool.started", "done", "tool.started"])
            cursor = next(e["seq"] for e in live if e["type"] == "tool.started")
            resumed = replay(client, sid, after=f"{sid}:{cursor}")
            tools = result["tools"]
            self.assertEqual([(t["initiator"], t["source"], t["output"]) for t in tools], [
                ("model", "mcp", "equipment/1.2/status 1"), ("model", "mcp", "equipment/1.2/status 2"),
                ("business", "mcp", "public")])
            self.assertEqual(len({t["invocation_id"] for t in tools}), 3)
            for stream in (live, resumed):
                finished = [e for e in stream if e["type"] == "tool.finished"]
                for key in ("invocation_id", "initiator", "source", "name", "tool_call_id", "reply_id", "status"):
                    self.assertEqual([e[key] for e in finished], [t[key] for t in tools])
                for tool, end in zip(tools, finished):
                    text = "".join(e["output"] for e in stream if e["type"] == "tool.output"
                                   and e["invocation_id"] == tool["invocation_id"])
                    self.assertEqual(end.get("output", text), tool["output"])
                self.assertNotIn("equipment/1.2/status 3", str(stream))

    def test_mixed_tools_preserve_structured_mcp_result_and_local_text(self):
        @tool_policy(ReadOnly())
        def format_id(id: int) -> str:
            """Format a test record identifier."""
            return f"T-{id}"

        self.structured_result = {"machine": 7, "active": True}
        with self.agent("general", local_tools=[format_id]) as client:
            self.requested_tools = ["status", "format_id"]
            ids = client.post("/api/runs", json={"input": "mixed tools"}).json()
            run = wait_run(client, ids["run_id"])
            self.assertEqual(run["status"], "completed", run)
            self.assertEqual(self.visible[-1], {"format_id", "status"})
            calls = {tool["name"]: tool for tool in run["tools"]}
            self.assertEqual((calls["status"]["source"], calls["status"]["output"]), ("mcp", self.structured_result))
            self.assertEqual((calls["format_id"]["source"], calls["format_id"]["output"]), ("local", "T-7"))
            finished = [e for e in replay(client, ids["session_id"]) if e["type"] == "tool.finished"]
            self.assertEqual(next(e for e in finished if e["name"] == "status")["output"], self.structured_result)
    def test_same_named_mcp_tool_works_without_declared_output_types(self):
        self.endpoints["equipment/1.2"][0].schemas["GenerateStructuredOutput"] = SCHEMA
        self.listed["equipment/1.2"]["GenerateStructuredOutput"] = SCHEMA
        requests = []

        def capture(request):
            requests.append(json.loads(request.content))
            return self.model_response(request)

        with self.agent("general", respond=capture) as client:
            info = client.get("/api/app").json()
            self.requested_tools = ["GenerateStructuredOutput"]
            ids = client.post("/api/runs", json={"input": "go"}).json()
            run = wait_run(client, ids["run_id"])
            history = client.get(f"/api/sessions/{ids['session_id']}").json()["runs"][0]
            events = replay(client, ids["session_id"])
        self.assertIn("GenerateStructuredOutput", [tool["name"] for tool in info["tools"]])
        self.assertIn("GenerateStructuredOutput",
                      [t["function"]["name"] for t in requests[0]["tools"]])
        self.assertEqual(self.calls, [("equipment/1.2", "GenerateStructuredOutput", {"id": 7})])
        self.assertEqual(run["status"], "completed")
        self.assertEqual(run["tools"][0]["name"], "GenerateStructuredOutput")
        self.assertEqual(run["tools"][0]["status"], "success")
        self.assertEqual(history["tools"], run["tools"])
        self.assertTrue(any(e["type"] == "tool.finished" for e in events))

    def test_unregistered_call_and_local_execution_have_distinct_audits(self):
        @tool_policy(ReadOnly())
        def lookup(id: int) -> str:
            """Find a local identifier."""
            return str(id)

        self.failed_calls.add("alarms")
        with self.agent("general", local_tools=[lookup]) as client, self.assertLogs(OBSERVATION, "INFO") as logs:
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
                row, = [r for r in audit_rows(client) if r["invocation_id"] == t["invocation_id"]]
                self.assertEqual(row["source"], "nacos" if source == "mcp" else source)
                self.assertEqual(row["initiator"], "model")
                self.assertEqual(row["outcome"], "not_executed" if outcome == "denied" else outcome)
            self.assertNotIn("absent", str(audit_rows(client)) + str(logs.output))

    def test_version_switch_and_rollback_are_isolated_by_data_id(self):
        async def switch():
            other = Registry("limited", self.policies, self.endpoints)
            async with open_catalog(registry=nullcontext(other)) as catalog:
                await self.registry.listeners["general"]()
                await wait_for_tools(client.app.state.catalog, "status", "events")
                run = await audited_run(catalog, "limited")
                self.assertEqual(run.remote_model_names, {"status"})
                result = await run.call("equipment", "status", {"id": 5})
                self.assertEqual(result.content[0].text, "equipment/1.2/status 5")
                self.assertEqual(set(other.discovered), {"equipment/1.2"})

        with self.agent("general") as client:
            self.assertEqual(self.registry.discovered, ["equipment/1.2"])
            self.assertIn("equipment/1.2/alarms 7", self.ask(client, "alarms"))
            self.assertEqual(self.visible[-1], {"alarms"})
            self.endpoints["equipment/1.3"] = [endpoint("equipment/1.2", "status", "events")]
            self.listed["equipment/1.2"]["events"] = SCHEMA
            self.assertIn("equipment/1.2/status 7", self.ask(client, "status"))
            self.assertNotIn("events", self.visible[-1])
            self.policies["general"] = {"equipment": replace(EQUIPMENT, version="1.3")}
            client.portal.call(switch)
            self.assertNotIn(("plant", "equipment", "1.2"), self.registry.listeners)
            with self.assertLogs(OBSERVATION, "INFO") as logs:
                self.assertIn("equipment/1.2/events 7", self.ask(client, "events"))
            self.assertEqual(self.visible[-1], {"events"})
            row = audit_rows(client)[-1]
            self.assertEqual((row["service_version"], row["tool_name"], row["outcome"]), ("1.3", "events", "success"))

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
            with self.assertLogs("app.framework.tools", level="WARNING") as logs:
                answer = self.ask(client, "events status extra alarms")
            self.assertEqual(self.visible[-1], {"status", "events"})
            self.assertCountEqual([name for _, name, _ in self.calls], ["status", "events"])
            self.assertIn("equipment/1.2/events 7", answer)
            self.assertCountEqual([r["tool_name"] for r in audit_rows(client)[-4:]],
                                  ["events", "status", None, None])
            records = [json.loads(record.getMessage()) for record in logs.records]
            self.assertEqual({row["reason"] for row in records}, {"unregistered_tool", "contract_mismatch"})
            for name in ("extra", "alarms"):
                self.assertNotIn(name, str(logs.output))

    def test_model_subset_does_not_limit_business_calls(self):
        binding = replace(EQUIPMENT, tools=frozenset({"status", "alarms"}), model_tools=frozenset({"alarms"}))
        self.policies["workflow"] = {"equipment": binding}

        def bind(run):
            async def workflow(answer):
                result = await run.call_mcp("equipment", "status", {"id": 8})
                self.assertEqual(result.content[0].text, "equipment/1.2/status 8")
                for name, args in [("extra", {"id": 8}), ("status", {"id": "8"})]:
                    with self.assertRaises(ToolCallError):
                        await run.call_mcp("equipment", name, args)
            return RunHooks(after_saved=workflow)

        with self.agent("workflow", business=replace(application, bind=bind)) as client, self.assertLogs(OBSERVATION) as logs:
            self.requested_tools = ["status", "alarms"]
            response = client.post("/api/runs", json={"input": "设备巡检"})
            self.assertEqual(response.status_code, 202, response.text)
            run_id = response.json()["run_id"]
            run = wait_run(client, run_id)
            self.assertEqual(run["status"], "completed")
            self.assertEqual(len({t["invocation_id"] for t in run["tools"]}), 2)
            for tool in run["tools"]:
                self.assertEqual((tool["initiator"], tool["source"]), ("model", "mcp"))
                record, = [r for r in tool_logs(logs) if r["invocation_id"] == tool["invocation_id"]]
                self.assertEqual(record["status"], "not_executed" if tool["name"] == "status" else "success")
            self.assertEqual(self.visible[-1], {"alarms"})
            self.assertCountEqual(self.calls, [("equipment/1.2", "status", {"id": 8}),
                                              ("equipment/1.2", "alarms", {"id": 7})])
            records = audit_rows(client)
            self.assertEqual({r["run_no"] for r in records}, {run_id})
            self.assertCountEqual([(r["initiator"], r["tool_name"], r["reason"]) for r in records], [
                ("business", "status", None), ("model", "status", "denied"), ("model", "alarms", None),
                ("business", None, "denied"), ("business", "status", "invalid_arguments")])

    def test_selected_tool_obeys_model_then_business_revocation(self):
        async def revoke_after_selection(request):
            response = self.model_response(request)
            if json.loads(request.content)["messages"][-1].get("name") == "discover_capabilities":
                self.policies["general"] = {"equipment": replace(EQUIPMENT, model_tools=frozenset())}
                await self.registry.listeners["general"]()
                await wait_for_tools(client.app.state.catalog)
            return response

        with self.agent("general", respond=revoke_after_selection) as client:
            previous = client.portal.call(audited_run, client.app.state.catalog, "existing-workflow")
            with self.assertLogs(OBSERVATION, "INFO") as audit:
                self.ask(client, "status")
            self.assertIn("status", self.visible[-1])
            row, = audit_rows(client)
            self.assertEqual((row["initiator"], row["source"], row["service_name"], row["service_version"],
                              row["tool_name"], row["reason"]), ("model", "nacos", "equipment", "1.2", "status", "denied"))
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
        self.policies["general"].update({
            "internal": Binding("internal", "1", None, None, "internal"),
            "private": Binding("private", "1", None, frozenset(), "业务专用"),
            "denied": Binding("denied", "1", frozenset(), None, "未授权操作"),
        })
        connect = self.connect

        @asynccontextmanager
        async def observe_recovery(endpoint):
            async with connect(endpoint) as session:
                if endpoint.url.endswith("equipment/1.2"):
                    recovered.set()
                yield session

        def respond(request):
            body = json.loads(request.content)
            messages = body["messages"]
            if self.offline and "设备与工单" in json.dumps(messages, ensure_ascii=False):
                prompt = str(messages[0]["content"])
                self.assertNotIn("设备状态", prompt)
                self.assertIn("order", {tool["function"]["name"] for tool in body["tools"]})
                for private in ("equipment", "internal", "业务专用", "未授权操作", "status", "alarms",
                                "private-test-key", "http://", "ConnectionError"):
                    self.assertNotIn(private, prompt)
                if messages[-1].get("name") == "order":
                    self.assertIn("orders/2/order 7", str(messages[-1]["content"]))
                    return model_stream({"role": "assistant", "content": "工单 7 已查到，设备状态无法核实。"}, "stop")
            return self.model_response(request)

        with patch.object(self, "connect", observe_recovery), self.assertLogs("app.framework.tools", "WARNING") as logs:
            with self.agent("general", respond=respond, recovery_interval=0.05) as client:
                self.assertEqual(self.ask(client, "设备与工单", requested_tools=["order"]), "工单 7 已查到，设备状态无法核实。")
                self.assertEqual(self.visible[-1], {"order"})
                self.assertIn("orders/2/order 7", self.ask(client, "order"))
                self.offline.clear()
                self.assertTrue(recovered.wait(2))
                self.assertIn("equipment/1.2/status 7", self.ask(client, "status"))
        records = [json.loads(record.getMessage()) for record in logs.records]
        self.assertTrue(any(row.get("service_name") == "equipment" and row["version"] == "1.2"
                            and row["reason"] == "connection_error" for row in records))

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

    def test_transport_timeout_after_send(self):
        connect = self.connect

        @asynccontextmanager
        async def timeout_after_send(endpoint):
            async with connect(endpoint) as remote:
                send = remote.session.call_tool

                async def timeout(name, arguments, *, meta):
                    await send(name, arguments, meta=meta)
                    raise error

                remote.session.call_tool = timeout
                yield remote

        for error in (httpx2.ReadTimeout("private-marker"),
                      ExceptionGroup("private-marker", [ExceptionGroup("transport", [httpx2.ReadTimeout("hidden")])])):
            self.calls.clear()
            with (
                self.subTest(error=type(error)),
                patch.object(self, "connect", timeout_after_send),
                self.agent("general") as client,
                self.assertLogs(OBSERVATION, "INFO") as audit,
            ):
                answer = self.ask(client, "status", stream=True)
                self.assertIn("equipment/status 无法核实结果：工具调用超时", answer)
                self.assertNotIn("private-marker", answer + str(audit.output))
                self.assertEqual(self.calls, [("equipment/1.2", "status", {"id": 7})])
                self.check_timeout(client, audit)

    def test_configured_timeout_after_send_returns_tool_error_without_replay(self):
        registry = Registry("general", self.policies, self.endpoints)

        @asynccontextmanager
        async def stall_after_send(endpoint):
            async with self.connect(endpoint) as remote:
                send = remote.session.call_tool

                async def stall(name, arguments, *, meta):
                    result = await send(name, arguments, meta=meta)
                    await asyncio.sleep(0.4)
                    return result

                remote.session.call_tool = stall
                yield remote

        with (
            patch("app.framework.tools.catalog.NacosRegistry", return_value=nullcontext(registry)),
            patch("app.framework.tools.mcp_transport.MCPTransport.connect", staticmethod(stall_after_send)),
            with_model(self.discover_before_calls(self.model_response), data_id="general", MCP_CALL_TIMEOUT_SECONDS="0.1") as client,
            self.assertLogs(OBSERVATION, "INFO") as audit,
        ):
            self.assertIn("equipment/status 无法核实结果：工具调用超时", self.ask(client, "status", stream=True))
            self.assertEqual(self.calls, [("equipment/1.2", "status", {"id": 7})])
            self.check_timeout(client, audit)

    def test_failed_business_call_is_not_replayed_on_recovery(self):
        from mcp.shared.exceptions import MCPError
        from mcp.types import CONNECTION_CLOSED, REQUEST_TIMEOUT

        self.endpoints["equipment/1.2"].append(endpoint("backup/1.2", "status", "alarms"))
        self.listed["backup/1.2"] = self.listed["equipment/1.2"]
        for code, reason, diagnostic in (
            (None, "transport_error", "connection_error"),
            (CONNECTION_CLOSED, "transport_error", "connection_error"),
            (REQUEST_TIMEOUT, "timeout", "timeout"),
        ):
            with self.subTest(code=code):
                error = ConnectionError("private-test-key") if code is None else MCPError(code, "private-test-key")
                self.calls.clear()
                self.delegations.clear()
                self.check_lost_business_reply(error, reason, diagnostic)

    def check_lost_business_reply(self, error, reason, diagnostic):
        connect = self.connect

        @asynccontextmanager
        async def disconnect_after_send(candidate):
            async with connect(candidate) as session:
                send = session.session.call_tool

                async def fail(name, arguments, *, meta):
                    await send(name, arguments, meta=meta)
                    raise error

                if not self.calls:
                    session.session.call_tool = fail
                yield session

        def bind(run):
            async def workflow(answer):
                if run.input == "lost-response":
                    with self.assertRaises(ToolCallError):
                        await run.call_mcp("equipment", "status", {"id": 913579})
            return RunHooks(after_saved=workflow)

        with patch.object(self, "connect", disconnect_after_send), self.agent(
                "general", business=replace(application, bind=bind), recovery_interval=0.02) as client:
            with self.assertLogs(OBSERVATION) as audit, self.assertLogs("app.framework.tools") as logs:
                self.ask(client, "lost-response", requested_tools=["absent"])
                client.portal.call(wait_for_tools, client.app.state.catalog, "status", "alarms")
                row = audit_rows(client)[-1]
                self.assertEqual((row["initiator"], row["source"], row["dispatch"], row["outcome"]),
                                 ("business", "nacos", "dispatched", "unknown"))
                self.assertEqual(row["reason"], reason)
            self.assertEqual(self.calls, [("equipment/1.2", "status", {"id": 913579})])
            self.assertEqual(row["invocation_id"], self.delegations[0]["app/invocation_id"])
            self.assertIn("equipment/1.2/status 7", self.ask(client, "status"))
            self.assertEqual(len(self.calls), 2)
        records = " ".join(audit.output + logs.output)
        self.assertTrue(any(json.loads(record.getMessage())["reason"] == diagnostic for record in logs.records))
        self.assertNotIn("private-test-key", records)
        self.assertNotIn("913579", records)

    def test_explicit_mcp_protocol_rejection_is_a_known_failure(self):
        from mcp.shared.exceptions import MCPError
        from mcp.types import INVALID_PARAMS

        connect = self.connect

        @asynccontextmanager
        async def rejecting(candidate):
            async with connect(candidate) as session:
                async def reject(name, arguments, *, meta):
                    self.calls.append(name)
                    raise MCPError(INVALID_PARAMS, "private-error")

                session.session.call_tool = reject
                yield session

        with patch.object(self, "connect", rejecting), self.agent("general") as client:
            answer = self.ask(client, "status")
            self.assertEqual(self.calls, ["status"])
            row, = audit_rows(client)
            self.assertEqual((row["dispatch"], row["outcome"], row["reason"]), ("dispatched", "failed", None))
            self.assertNotIn("private-error", str((answer, row)))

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

    def test_revoked_model_binding_closes_stream_while_mcp_call_is_pending(self):
        arrived, interrupted, returned = Event(), Event(), Event()
        release = asyncio.Event()
        connect, requests = self.connect, []
        self.requested_tools = ["status"]
        self.tool_text = "late-private-value"

        @asynccontextmanager
        async def slow_endpoint(endpoint):
            async with connect(endpoint) as remote:
                send = remote.session.call_tool

                async def delay(name, arguments, *, meta):
                    result = await send(name, arguments, meta=meta)
                    arrived.set()
                    try:
                        await release.wait()
                    except asyncio.CancelledError:
                        interrupted.set()
                        await release.wait()
                    returned.set()
                    return result

                remote.session.call_tool = delay
                yield remote

        def respond(request):
            requests.append(json.loads(request.content)["messages"])
            if len(requests) == 1:
                return self.model_response(request)
            return model_stream({"content": "done"}, "stop")

        async def revoke():
            async with asyncio.timeout(5), aclosing(runs.subscribe(sid, 0, live=True)) as stream:
                rows = []
                async for row in stream:
                    rows.append(row)
                    if row["type"] == "stream.ready":
                        self.policies["general"]["equipment"] = replace(EQUIPMENT, model_tools=frozenset())
                        await self.registry.listeners["general"]()
                        await wait_for_tools(client.app.state.catalog)
                return rows

        receipts = []
        self.structured_result = {"result_meta": {"request_id": "late"}}
        business = replace(application, bind=lambda run: RunHooks(audit_fields=lambda view: receipts.append(view.receipt)))
        with (patch.dict(os.environ, AGENT_ACCESS_RECHECK_SECONDS="0.08"),
              patch.object(self, "connect", slow_endpoint), self.agent("general", respond=respond, business=business) as client):
            runs = instrument_development_runs(client.app.state.runs)
            ids = client.post("/api/runs", json={"input": "lookup"}).json()
            sid = ids["session_id"]
            try:
                self.assertTrue(arrived.wait(5))
                rows = client.portal.call(revoke)
                self.assertEqual(rows[-1], {"type": "access.closed", "code": "access_revoked"})
                self.assertTrue(interrupted.wait(3))
                self.policies["general"]["equipment"] = EQUIPMENT
                client.portal.call(self.registry.listeners["general"])
                client.portal.call(wait_for_tools, client.app.state.catalog, "status", "alarms")
            finally:
                client.portal.call(release.set)
            run = wait_run(client, ids["run_id"])
            self.assertTrue(returned.is_set())
            row, = audit_rows(client)
            self.assertEqual((row["request_id"], row["outcome"]), ("late", "success"))
            self.assertEqual(receipts, [None, None])
            self.assertEqual(run["error_code"], "access_revoked", run)
            self.assertEqual(len(requests), 1)
            self.assertEqual(self.calls, [("equipment/1.2", "status", {"id": 7})])
            next_run = client.post("/api/runs", json={"input": "resume", "session_id": sid}).json()
            resumed = wait_run(client, next_run["run_id"])
            self.assertEqual(resumed["status"], "completed", resumed)
            self.assertIsNone(resumed["base_run_id"])
            self.assertNotIn(self.tool_text, str((rows, run, requests, replay(client, sid))))

    def test_recheck_after_mcp_result_rejects_same_version_with_changed_contract(self):
        from agentscope.middleware import MiddlewareBase

        fixture = self
        self.requested_tools = ["status"]
        requests = []
        key = "equipment/1.2"
        schema = {**SCHEMA, "properties": {"id": {"type": "string"}}}

        class ChangeContract(MiddlewareBase):
            async def on_model_call(self, agent, input_kwargs, next_handler):
                if fixture.calls:
                    fixture.listed[key]["status"] = schema
                    current = fixture.endpoints[key][0]
                    fixture.endpoints[key] = [replace(current, schemas={**current.schemas, "status": schema})]
                    await fixture.registry.listeners[("plant", "equipment", "1.2")]()
                    state = client.app.state.catalog.services["equipment"]
                    await state.checking
                    await state.pending
                return await next_handler(**input_kwargs)

        def respond(request):
            requests.append(json.loads(request.content)["messages"])
            return self.model_response(request)

        business = replace(application, bind=lambda run: RunHooks(middlewares=(ChangeContract(),)))
        with self.agent("general", business=business, respond=respond) as client:
            rid = client.post("/api/runs", json={"input": "lookup"}).json()["run_id"]
            run = wait_run(client, rid)
            self.assertEqual(run["error_code"], "access_revoked", run)
            current = client.portal.call(client.app.state.catalog.for_run, "current")
            self.assertEqual(current.model_targets["status"].definition.input_schema, schema)
            self.assertEqual(self.calls, [("equipment/1.2", "status", {"id": 7})])
            self.assertEqual(len(requests), 1)
