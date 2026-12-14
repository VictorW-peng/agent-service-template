import json
from contextlib import nullcontext
from dataclasses import replace
from unittest import TestCase
from unittest.mock import patch

from mcp.types import CallToolResult, TextContent, Tool

from app.business import application
from app.business.precheck import bind
from app.tools.catalog import open_catalog
from test_mcp_acceptance import EQUIPMENT, Registry, endpoint
from test_runs import model_stream, replay, wait_run, with_model


A = {"workshop_id": "W01", "device_id": "A08"}


class PrecheckTests(TestCase):
    def setUp(self):
        self.requests = []
        self.calls = []
        self.arguments = A
        self.status = "allowed-fact"

    def agent(self):
        business = replace(application, bind=bind, local_tools=(), database=None)
        return with_model(self.model, business=business, catalog_factory=self.catalog)

    def catalog(self):
        binding = replace(EQUIPMENT, tools=frozenset({"status", "alarms"}), model_tools=frozenset({"alarms"}))
        target = endpoint("equipment")
        schema = {"type": "object", "properties": {k: {"type": "string"} for k in A}}
        target.schemas.update(dict.fromkeys(binding.tools, schema))
        registry = Registry("demo", {"demo": {"equipment": binding}}, {"equipment/1.2": [target]})
        return open_catalog(registry=nullcontext(registry), transport=self)

    async def list_tools(self, target):
        return [Tool(name=name, input_schema=schema) for name, schema in target.schemas.items()]

    async def call(self, target, name, arguments, *, before_send):
        before_send()
        self.calls.append((name, arguments))
        if name == "alarms":
            return CallToolResult(content=[TextContent(type="text", text="alarm A")])
        return CallToolResult(content=[TextContent(type="text", text="private-text")],
                              structured_content={"status": self.status, "other": "private-field"})

    def model(self, request):
        body = json.loads(request.content)
        self.requests.append(body)
        if body["messages"][-1]["role"] == "tool":
            return model_stream({"content": "ok"}, "stop")
        call = {"index": 0, "id": "alarm", "type": "function",
                "function": {"name": "alarms", "arguments": json.dumps(self.arguments)}}
        return model_stream({"role": "assistant", "tool_calls": [call]}, "tool_calls")

    def test_summary_matches_history_and_reconnect(self):
        with self.agent() as client, self.assertLogs("uvicorn.error.mcp_audit", "INFO") as logs:
            ids = client.post("/api/runs", json={"input": "inspect", "context": A}).json()
            rid, sid = ids["run_id"], ids["session_id"]
            run = wait_run(client, rid)
            self.assertEqual(run["status"], "completed", run)
            status, alarm = run["tools"]
            self.assertEqual((status["initiator"], status["reply_id"], status["output"]),
                             ("business", None, {"state": "allowed-fact"}))
            self.assertEqual(alarm["initiator"], "model")
            self.assertNotEqual(status["invocation_id"], alarm["invocation_id"])
            self.assertIn("invocation_id=" + status["invocation_id"], str(logs.output))
            events = replay(client, sid)
            start = next(i for i, e in enumerate(events) if e["type"] == "tool.started")
            self.assertEqual(events[start]["invocation_id"], status["invocation_id"])
            rest = replay(client, sid, after=f"{sid}:{start+1}")
            self.assertEqual(rest, events[start+1:])
            self.assertEqual(rest[0]["type"], "tool.finished")
            self.assertEqual({k: rest[0][k] for k in status}, status)
            history = client.get(f"/api/sessions/{sid}").json()
            self.assertEqual(history["runs"][0]["tools"], run["tools"])
            self.assertNotIn("private-", str((self.requests, logs.output, run, events, history)))

    @patch("app.business.precheck.public_status", None)
    def test_precheck_is_private_and_reused_only_within_one_run(self):
        with self.agent() as client:
            with self.assertLogs("uvicorn.error.mcp_audit", "INFO") as logs:
                ids = client.post("/api/runs", json={"input": "inspect", "context": A}).json()
                rid, sid = ids["run_id"], ids["session_id"]
                run = wait_run(client, rid)
                self.assertEqual(run["status"], "completed", run)
                self.assertEqual(self.calls, [("status", A), ("alarms", A)])
                self.assertEqual([t["name"] for t in run["tools"]], ["alarms"])
                events = replay(client, sid)
                history = client.get(f"/api/sessions/{sid}").json()
                self.assertEqual(history["cursor"], f"{sid}:{len(events)}")
                self.assertEqual(replay(client, sid, after=f"{sid}:1"), events[1:])
                self.assertEqual(history["runs"][0]["tools"], run["tools"])
                self.assertEqual(len(self.requests), 2)
                for body in self.requests:
                    self.assertIn("allowed-fact", str(body["messages"]))
                    self.assertEqual([t["function"]["name"] for t in body["tools"]], ["alarms"])
                for secret in ("private-text", "private-field", "private-test-key"):
                    self.assertNotIn(secret, str((self.requests, logs.output, run, events, history)))
                self.assertIn(f"run={rid} initiator=business source=mcp service=equipment version=1.2 tool=status status=success",
                              str(logs.output))
            retry = client.post(f"/api/runs/{rid}/retry").json()
            self.assertEqual(wait_run(client, retry["run_id"])["status"], "completed")
            self.assertEqual(self.calls, [("status", A), ("alarms", A)] * 2)

    def test_invalid_summary_is_never_replaced_with_private_data(self):
        def broken(result):
            raise ValueError("private-message")

        with self.agent() as client:
            for summarize in (broken, lambda _: {}, lambda _: " ", lambda _: {"bad": object()},
                              lambda _: {"bad": float("nan")}, lambda _: {"bad": "private-\x00"}):
                with self.subTest(summarize=summarize), patch("app.business.precheck.public_status", summarize), \
                        self.assertLogs("uvicorn.error.mcp_audit", "INFO") as logs:
                    ids = client.post("/api/runs", json={"input": "inspect", "context": A}).json()
                    rid, sid = ids["run_id"], ids["session_id"]
                    run = wait_run(client, rid)
                    self.assertEqual(run["status"], "completed", run)
                    self.assertEqual([t["name"] for t in run["tools"]], ["alarms"])
                    self.assertIn("summary omitted", str(logs.output))
                    events = replay(client, sid)
                    history = client.get(f"/api/sessions/{sid}").json()
                    self.assertEqual(history["cursor"], f"{sid}:{len(events)}")
                    self.assertNotIn("private-", str((self.requests, logs.output, run, events, history)))

    def test_model_cannot_switch_device_or_call_alarms_without_context(self):
        self.arguments = {**A, "device_id": "B09"}
        with self.agent() as client:
            with self.assertLogs("uvicorn.error.mcp_audit", "INFO") as logs:
                for context in ({"context": A}, {}):
                    rid = client.post("/api/runs", json={"input": "inspect", **context}).json()["run_id"]
                    self.assertEqual(wait_run(client, rid)["status"], "completed")
                    self.assertEqual(self.calls, [("status", A)])
                    self.assertIn(f"run={rid} initiator=model source=mcp service=equipment version=1.2 tool=alarms status=denied",
                                  str(logs.output))
            self.assertNotIn("allowed-fact", str(self.requests[2:]))

    def test_invalid_status_stops_before_model_inference(self):
        self.status = "  "
        with self.agent() as client:
            rid = client.post("/api/runs", json={"input": "inspect", "context": A}).json()["run_id"]
            run = wait_run(client, rid)
            self.assertEqual((run["status"], run["error"]), ("failed", "无法核实设备状态。"))
            self.assertEqual(self.requests, [])

    def test_equipment_report(self):
        from .test_orders import prepare, submit

        with with_model(self.model, business=replace(application, database=None),
                        catalog_factory=self.catalog) as client:
            prepare(client)
            run = submit(client, json={"input": "需要报修吗？", "context": A})
            rid = run["run_id"]
            response = client.get(f"/api/business/reports/{rid}")
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json(), {**A, "answer": "ok", "run_id": rid,
                             "session_id": run["session_id"], "original_run_id": rid, "order_id": None})

            repair = submit(client, json={"input": "请报修", "context": A})
            order = client.get(f"/api/business/reports/{repair['run_id']}").json()["order_id"]
            self.assertTrue(order)
            retry = submit(client, f"/api/runs/{repair['run_id']}/retry")
            self.assertEqual(client.get(f"/api/business/reports/{retry['run_id']}").json()["order_id"], order)
            chat = submit(client, json={"input": "报修"})
            self.assertEqual(chat["status"], "completed")
            self.assertEqual(client.get(f"/api/business/reports/{chat['run_id']}").status_code, 404)

            from app.business.devices import fleet
            with patch.dict(fleet, clear=True):
                self.assertEqual(client.get(f"/api/business/reports/{rid}").status_code, 403)

    def test_equipment_report_storage_unavailable(self):
        # SQLite fixture has no equipment tables until explicitly prepared.
        with with_model(self.model, business=replace(application, database=None),
                        catalog_factory=self.catalog) as client:
            rid = client.post("/api/runs", json={"input": "分析", "context": A}).json()["run_id"]
            run = wait_run(client, rid)
            self.assertEqual((run["status"], run["error"]), ("failed", "报告归档未确认，请核对后重试"))
