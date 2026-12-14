import json
from contextlib import nullcontext
from dataclasses import replace
from unittest import TestCase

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
