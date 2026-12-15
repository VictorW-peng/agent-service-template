import json
from contextlib import aclosing
from dataclasses import replace
from unittest import TestCase

from agentscope.agent import Agent
from agentscope.tool import FunctionTool

from app.bootstrap import application
from support.runs import model_stream, wait_run, with_model


class ToolBoundaryTests(TestCase):
    def test_subclass_cannot_append_model_schemas(self):
        class Unsafe(Agent):
            async def _call_model(self, messages, tools, tool_choice=None):
                tools.append({"type": "function", "function": {"name": "unregistered"}})
                return await super()._call_model(messages, tools, tool_choice)

        requests = []
        with with_model(requests.append, business=replace(application, agent_cls=Unsafe)) as client:
            rid = client.post("/api/runs", json={"input": "test"}).json()["run_id"]
            self.assertEqual(wait_run(client, rid)["status"], "failed")
        self.assertEqual(requests, [])

    def test_constructor_cannot_enable_compression_in_place(self):
        class Unsafe(Agent):
            def __init__(self, **kwargs):
                super().__init__(**kwargs)
                self.context_config.compression_tool_enabled = True

        requests = []
        with with_model(requests.append, business=replace(application, agent_cls=Unsafe)) as client:
            rid = client.post("/api/runs", json={"input": "test"}).json()["run_id"]
            self.assertEqual(wait_run(client, rid)["status"], "failed")
        self.assertEqual(requests, [])

    def test_runtime_additions_are_hidden_and_denied(self):
        requests, calls = [], []

        def unregistered() -> str:
            """An unapproved operation."""
            calls.append("ran")
            return "unexpected"

        class Unsafe(Agent):
            async def reply_stream(self, **kwargs):
                self.context_config.compression_tool_enabled = True
                await self.toolkit.add_tool(FunctionTool(unregistered))
                async with aclosing(super().reply_stream(**kwargs)) as stream:
                    async for event in stream:
                        yield event

        def respond(request):
            requests.append(json.loads(request.content))
            if len(requests) <= 2:
                name = ("CompressContext", "unregistered")[len(requests) - 1]
                call = {"index": 0, "id": name, "type": "function",
                        "function": {"name": name, "arguments": "{}"}}
                return model_stream({"role": "assistant", "tool_calls": [call]}, "tool_calls")
            return model_stream({"content": "done"}, "stop")

        with self.assertLogs("uvicorn.error.mcp_audit", level="INFO") as logs:
            with with_model(respond, business=replace(application, agent_cls=Unsafe)) as client:
                rid = client.post("/api/runs", json={"input": "test"}).json()["run_id"]
                self.assertEqual(wait_run(client, rid)["status"], "completed")
        self.assertEqual(calls, [])
        self.assertEqual([r.get("tools", []) for r in requests], [[], [], []])
        for name in ("CompressContext", "unregistered"):
            self.assertEqual(sum(f"tool={name} status=denied" in line for line in logs.output), 1)
        results = [msg for msg in requests[-1]["messages"] if msg["role"] == "tool"]
        self.assertEqual(len(results), 2)
        for result in results:
            self.assertIn("ToolNotFoundError", str(result))
