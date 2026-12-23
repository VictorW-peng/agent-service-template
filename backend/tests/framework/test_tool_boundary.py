import json
from contextlib import aclosing
from dataclasses import replace
from unittest import TestCase

from agentscope.agent import Agent
from agentscope.middleware import MiddlewareBase
from agentscope.tool import FunctionTool, ToolChoice

from app.bootstrap import application
from app.extensions import ReadOnly, RunHooks, tool_policy
from support.tool_audit import tool_logs
from support.runs import read_marker, model_stream, wait_run, with_model


class ToolBoundaryTests(TestCase):
    def test_tool_choice_and_middleware_limit_both_prompt_and_schemas(self):
        requests = []

        @tool_policy(ReadOnly())
        def other_tool() -> str:
            """Another operation."""
            return "ok"

        class Narrow(MiddlewareBase):
            async def on_model_call(self, agent, input_kwargs, next_handler):
                if hide:
                    input_kwargs["tools"] = [t for t in input_kwargs["tools"]
                                             if t["function"]["name"] != "other_tool"]
                input_kwargs["tool_choice"] = choice
                return await next_handler(**input_kwargs)

        def respond(request):
            requests.append(json.loads(request.content))
            return model_stream({"content": "done"}, "stop")

        app = replace(application, local_tools=(read_marker, other_tool),
                      bind=lambda run: RunHooks(middlewares=(Narrow(),)))
        with with_model(respond, business=app) as client:
            for hide, choice, expected in (
                (False, ToolChoice(mode="auto", tools=["read_marker"]), ["discover_capabilities"]),
                (True, ToolChoice(mode="required", tools=["read_marker", "other_tool"]), ["read_marker"]),
                (False, ToolChoice(mode="read_marker"), ["read_marker"]),
                (False, ToolChoice(mode="none"), []),
                (True, ToolChoice(mode="other_tool"), None),
            ):
                before = len(requests)
                rid = client.post("/api/runs", json={"input": "test"}).json()["run_id"]
                result = wait_run(client, rid)
                if expected is None:
                    self.assertEqual(result["status"], "failed")
                    self.assertEqual(len(requests), before)
                    continue
                self.assertEqual(result["status"], "completed", result)
                body = requests[-1]
                prompt = str(body["messages"][0])
                self.assertNotIn("other_tool", prompt)
                self.assertEqual([t["function"]["name"] for t in body.get("tools", [])], expected)
                if expected:
                    self.assertNotIn("read_marker", prompt)
                    self.assertNotIn("fixed marker", prompt)
                    if choice.mode != "auto":
                        self.assertIn("fixed marker", body["tools"][0]["function"]["description"])
                    if choice.mode == "read_marker":
                        self.assertEqual(body["tool_choice"]["function"]["name"], "read_marker")
                else:
                    self.assertIn("无可用工具", prompt)
                    self.assertNotIn("tools", body)
                    self.assertNotIn("tool_choice", body)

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

        with self.assertLogs("app.framework.runtime.observation_log", level="INFO") as logs:
            with with_model(respond, business=replace(application, agent_cls=Unsafe)) as client:
                rid = client.post("/api/runs", json={"input": "test"}).json()["run_id"]
                self.assertEqual(wait_run(client, rid)["status"], "completed")
        self.assertEqual(calls, [])
        self.assertEqual([r.get("tools", []) for r in requests], [[], [], []])
        self.assertEqual(sum("tool_name" not in r and r.get("reason") == "denied" for r in tool_logs(logs)), 2)
        self.assertNotIn("unregistered", str(logs.output))
        results = [msg for msg in requests[-1]["messages"] if msg["role"] == "tool"]
        self.assertEqual(len(results), 2)
        for result in results:
            self.assertIn("ToolNotFoundError", str(result))
