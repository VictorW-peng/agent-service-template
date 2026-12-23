"""Structured final results through the real AgentScope streaming service (ticket 02)."""
import json
import asyncio
from dataclasses import FrozenInstanceError, replace
from threading import Event
from typing import Annotated, TypedDict
from unittest import IsolatedAsyncioTestCase, TestCase

import httpx2 as httpx
from pydantic import BaseModel, ConfigDict, Field

from app.bootstrap import application
from app.extensions import OutputType, ReadOnly, RunHooks, read_only_tools, tool_policy
from app.framework.db.store import STATUS
from support.store_fixture import development_store, instrument_development_runs
from support.runs import find_first, model_stream, replay, structured_call, wait_run, with_model


def text(messages):
    return json.dumps(messages, ensure_ascii=False)


def all_text(messages):
    parts = []
    for message in messages:
        content = message.get("content")
        if isinstance(content, str):
            parts.append(content)
        elif isinstance(content, list):
            parts.extend(block.get("text", "") for block in content if isinstance(block, dict))
        for call in message.get("tool_calls") or []:
            parts.append(call.get("function", {}).get("arguments", ""))
    return "\n".join(parts)


class DeviceStatus(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    device_id: str
    alarm_count: int = 0


DEVICE = OutputType(name="device_status", description="设备状态", schema=DeviceStatus)


class DynamicTotals(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", validate_default=True)
    total: int
    available: Annotated[int, Field(ge=0)] = Field(default_factory=lambda data: data["total"] - 1)


DYNAMIC_TOTALS = OutputType(name="dynamic_totals", description="数量汇总", schema=DynamicTotals)


def react_limited(business, *, max_iters=1, grace=1):
    chat = business.agent.chat_config
    react = chat.react_config.model_copy(update={
        "max_iters": max_iters, "structured_output_grace_iters": grace})
    return replace(business, agent=business.agent.model_copy(
        update={"chat_config": chat.model_copy(update={"react_config": react})}))


class StructuredResultTests(TestCase):
    def test_pure_object_reply_completes_without_public_text(self):
        requests = []

        def respond(request):
            requests.append(json.loads(request.content))
            return model_stream({"role": "assistant", "tool_calls": [
                structured_call({"device_id": "D-1"})]}, "tool_calls")

        business = replace(application, output_types=(DEVICE,))
        with self.assertLogs("app.framework.runtime.observation_log") as logs, with_model(respond, business=business) as client:
            ids = client.post("/api/runs", json={"input": "status?", "output_type": "device_status"}).json()
            run = wait_run(client, ids["run_id"])
            self.assertEqual(run["status"], "completed")
            self.assertEqual(run["answer"], "")
            self.assertEqual(run["structured_output"], {"device_id": "D-1", "alarm_count": 0})
            self.assertEqual(run["tools"], [])
            from support.tool_audit import audit_rows, tool_logs
            self.assertEqual(audit_rows(client), [])
            self.assertEqual([r["status"] for r in tool_logs(logs, "step.ended")
                              if r["stage"] == "structured_output"], ["success"])
            session = client.get(f"/api/sessions/{ids['session_id']}").json()
            self.assertEqual(session["runs"], [run])
            self.assertEqual(session["context_head_run_id"], ids["run_id"])
            events = replay(client, ids["session_id"])
            self.assertTrue(all(not e["type"].startswith("tool.") for e in events))
            self.assertNotIn("GenerateStructuredOutput", json.dumps(events))
            self.assertNotIn("Structured output generated successfully", json.dumps(events))


class EmptyResult(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")


EMPTY = OutputType(name="empty_result", description="空对象", schema=EmptyResult)


class AnswerShapeTests(TestCase):
    def test_text_and_object_share_one_validated_result(self):
        def respond(request):
            call = structured_call({"device_id": "D-2", "alarm_count": 3})
            return model_stream({"role": "assistant", "content": "先说明情况。",
                                 "tool_calls": [call]}, "tool_calls")

        with with_model(respond, business=replace(application, output_types=(DEVICE,))) as client:
            ids = client.post("/api/runs", json={"input": "status?", "output_type": "device_status"}).json()
            run = wait_run(client, ids["run_id"])
            self.assertEqual(run["status"], "completed")
            self.assertEqual(run["answer"], "先说明情况。")
            self.assertEqual(run["structured_output"], {"device_id": "D-2", "alarm_count": 3})
            self.assertEqual(client.get(f"/api/sessions/{ids['session_id']}").json()["runs"][0], run)
            deltas = [e for e in replay(client, ids["session_id"]) if e["type"] == "answer.delta"]
            self.assertEqual("".join(e["text"] for e in deltas), "先说明情况。")

    def test_empty_object_is_a_successful_structured_result(self):
        def respond(request):
            return model_stream({"role": "assistant", "tool_calls": [structured_call({})]}, "tool_calls")

        with with_model(respond, business=replace(application, output_types=(EMPTY,))) as client:
            ids = client.post("/api/runs", json={"input": "nothing", "output_type": "empty_result"}).json()
            run = wait_run(client, ids["run_id"])
            self.assertEqual(run["status"], "completed")
            self.assertEqual(run["answer"], "")
            self.assertEqual(run["structured_output"], {})
            self.assertEqual(client.get(f"/api/sessions/{ids['session_id']}").json()["runs"][0]["structured_output"], {})

    def test_text_json_tool_json_and_old_object_cannot_replace_a_receipt(self):
        requests = []
        turn = [0]

        @tool_policy(ReadOnly())
        def lookup() -> str:
            """Return a JSON-looking marker."""
            return '{"device_id": "from-tool", "alarm_count": 7}'

        @find_first("lookup", before=(3,))
        def respond(request):
            requests.append(json.loads(request.content))
            turn[0] += 1
            if turn[0] == 1:
                return model_stream({"role": "assistant", "tool_calls": [
                    structured_call({"device_id": "D-1", "alarm_count": 1})]}, "tool_calls")
            if turn[0] == 2:
                return model_stream({"content": '{"device_id": "text-json", "alarm_count": 2}'}, "stop")
            if turn[0] == 3:
                self.assertIn("lookup", [t["function"]["name"] for t in requests[-1]["tools"]])
            if turn[0] in (3, 4):
                call = {"index": 0, "id": f"lookup-{turn[0]}", "type": "function",
                        "function": {"name": "lookup", "arguments": "{}"}}
                return model_stream({"role": "assistant", "tool_calls": [call]}, "tool_calls")
            return model_stream({"content": "no more data"}, "stop")

        # Keep an ordinary lookup before the final, structured-only grace iteration.
        business = react_limited(replace(application, local_tools=(lookup,), output_types=(DEVICE,)), max_iters=3)
        with with_model(respond, business=business) as client:
            first = client.post("/api/runs", json={"input": "status?", "output_type": "device_status"}).json()
            good = wait_run(client, first["run_id"])
            self.assertEqual(good["status"], "completed")
            sid = first["session_id"]

            mixed_bad = client.post("/api/runs", json={"input": "again", "session_id": sid,
                                                  "output_type": "device_status"}).json()
            run = wait_run(client, mixed_bad["run_id"])
            self.assertEqual(run["status"], "failed")
            self.assertIsNone(run["structured_output"])
            self.assertEqual(run["answer"], '{"device_id": "text-json", "alarm_count": 2}')
            self.assertEqual(run["tools"][0]["name"], "lookup")
            self.assertEqual(run["tools"][0]["output"], '{"device_id": "from-tool", "alarm_count": 7}')
            self.assertNotIn("lookup", str(requests[3]["tools"]))
            self.assertNotEqual(run["tools"][1]["status"], "success")
            history = client.get(f"/api/sessions/{sid}").json()
            self.assertEqual(history["context_head_run_id"], first["run_id"])
            self.assertEqual(history["runs"][0]["structured_output"], good["structured_output"])
            self.assertEqual(history["runs"][1]["structured_output"], None)

            # The structured tool stayed offered for the typed runs and no old object leaked.
            names = [t["function"]["name"] for t in requests[0]["tools"]]
            self.assertIn("GenerateStructuredOutput", names)
            self.assertIn("discover_capabilities", names)
            self.assertNotIn("lookup", names)
            self.assertIn("GenerateStructuredOutput", json.dumps(requests[-1]["tools"]))


class Reading(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    value: int


class Analysis(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    readings: list[Reading]
    note: str | None = None
    tags: dict[str, int] = {}


ANALYSIS = OutputType(name="analysis", description="风险分析", schema=Analysis)


class StrictValidationTests(TestCase):
    def test_typed_dict_corrects_bad_inputs_before_archiving_valid_defaults(self):
        type Quantity = Annotated[int, Field(ge=0)]

        class Row(TypedDict):
            count: Quantity
            available: Annotated[Quantity, Field(default=0)]

        class Report(BaseModel):
            model_config = ConfigDict(strict=True, extra="forbid")
            row: Row

        rows = iter([{"count": "12"}, {"count": 12, "untrusted": 7},
                     {"count": 12, "available": -1}, {"count": 12}])
        requests, archived = [], []

        def respond(request):
            requests.append(json.loads(request.content))
            return model_stream({"role": "assistant", "tool_calls": [
                structured_call({"row": next(rows)})]}, "tool_calls")

        async def archive(result):
            archived.append(result.structured_output)

        output = OutputType(name="stock", description="库存", schema=Report)
        business = replace(application, output_types=(output,), bind=lambda run: RunHooks(after_result=archive))
        with with_model(respond, business=business) as client:
            ids = client.post("/api/runs", json={"input": "counts", "output_type": "stock"}).json()
            run = wait_run(client, ids["run_id"])
            history = client.get(f"/api/sessions/{ids['session_id']}").json()
        expected = {"row": {"count": 12, "available": 0}}
        self.assertEqual(run["status"], "completed")
        self.assertEqual(len(requests), 4)
        self.assertEqual(run["structured_output"], expected)
        self.assertEqual(history["runs"][0]["structured_output"], expected)
        self.assertEqual(archived, [expected])

    def test_original_arguments_skip_sdk_repair_and_the_same_reply_corrects(self):
        requests = []
        raw = [
            {"device_id": "D-1", "alarm_count": "5"},
            {"device_id": "D-1", "alarm_count": 1, "extra": True},
            {"alarm_count": 2},
            {"device_id": "D-1"},
        ]

        def respond(request):
            requests.append(json.loads(request.content))
            return model_stream({"role": "assistant", "tool_calls": [
                structured_call(raw[len(requests) - 1])]}, "tool_calls")

        prechecks, archived = [], []

        def bind(run):
            prechecks.append(run.output_type)
            async def archive(result):
                archived.append(result.structured_output)
            return RunHooks(after_result=archive)

        business = replace(application, output_types=(DEVICE,), bind=bind)
        with with_model(respond, business=business) as client:
            ids = client.post("/api/runs", json={"input": "status?", "output_type": "device_status"}).json()
            run = wait_run(client, ids["run_id"])
            self.assertEqual(run["status"], "completed")
            self.assertEqual(run["structured_output"], {"device_id": "D-1", "alarm_count": 0})
            self.assertEqual(prechecks, ["device_status"])
            self.assertEqual(archived, [{"device_id": "D-1", "alarm_count": 0}])
            self.assertEqual(len(requests), 4)
            # Pydantic strict validation saw the original numeric string.
            self.assertIn("alarm_count", text(requests[1]["messages"]))
            self.assertIn("ValidationError", text(requests[1]["messages"]))
            self.assertIn("Input validation failed", text(requests[2]["messages"]))
            self.assertIn("Input validation failed", text(requests[3]["messages"]))
            self.assertEqual(run["tools"], [])
            events = replay(client, ids["session_id"])
            self.assertFalse(any(e["type"].startswith("tool.") for e in events))
            self.assertNotIn("ValidationError", json.dumps(events))

    def test_nested_extra_field_is_rejected_then_defaults_are_applied(self):
        requests = []
        raw = [
            {"readings": [{"value": 1, "secret": 2}]},
            {"readings": [{"value": 1}]},
        ]

        def respond(request):
            requests.append(json.loads(request.content))
            return model_stream({"role": "assistant", "tool_calls": [
                structured_call(raw[len(requests) - 1])]}, "tool_calls")

        with with_model(respond, business=replace(application, output_types=(ANALYSIS,))) as client:
            ids = client.post("/api/runs", json={"input": "analyze", "output_type": "analysis"}).json()
            run = wait_run(client, ids["run_id"])
            self.assertEqual(run["status"], "completed")
            self.assertEqual(run["structured_output"],
                             {"readings": [{"value": 1}], "note": None, "tags": {}})
            self.assertEqual(len(requests), 2)
            self.assertIn("secret", text(requests[1]["messages"]))
            self.assertIn("Input validation failed", text(requests[1]["messages"]))

    def test_invalid_json_arguments_get_safe_feedback_without_public_details(self):
        requests = []
        arguments = ['{"device_id": "D-1"', json.dumps({"device_id": "D-1"})]

        def respond(request):
            requests.append(json.loads(request.content))
            call = {"index": 0, "id": "structured-1", "type": "function",
                    "function": {"name": "GenerateStructuredOutput",
                                 "arguments": arguments[len(requests) - 1]}}
            return model_stream({"role": "assistant", "tool_calls": [call]}, "tool_calls")

        with with_model(respond, business=replace(application, output_types=(DEVICE,))) as client:
            ids = client.post("/api/runs", json={"input": "status?", "output_type": "device_status"}).json()
            run = wait_run(client, ids["run_id"])
            self.assertEqual(run["status"], "completed")
            self.assertEqual(run["structured_output"], {"device_id": "D-1", "alarm_count": 0})
            self.assertEqual(len(requests), 2)
            self.assertIn("Structured output arguments", text(requests[1]["messages"]))

    def test_invalid_arguments_until_the_limit_never_deliver(self):
        requests = []

        def respond(request):
            requests.append(json.loads(request.content))
            return model_stream({"role": "assistant", "tool_calls": [
                structured_call({"device_id": "D-1", "alarm_count": "5"})]}, "tool_calls")

        business = react_limited(replace(application, output_types=(DEVICE,)))
        with with_model(respond, business=business) as client:
            ids = client.post("/api/runs", json={"input": "status?", "output_type": "device_status"}).json()
            run = wait_run(client, ids["run_id"])
            self.assertEqual(run["status"], "failed")
            self.assertIsNone(run["structured_output"])
            self.assertEqual(run["answer"], "")
            self.assertGreaterEqual(len(requests), 2)
            self.assertEqual(run["tools"], [])
            self.assertEqual(client.get(f"/api/sessions/{ids['session_id']}").json()["context_head_run_id"], None)


class TrustedToolTests(TestCase):
    def test_tool_discovery_and_prompt_exclude_the_internal_output_tool(self):
        with with_model(None, business=replace(application, output_types=(DEVICE,))) as client:
            info = client.get("/api/app").json()
            self.assertEqual(info["tools"], [])
            self.assertEqual([t["name"] for t in info["output_types"]], ["device_status"])

    def test_forced_output_tool_choice_uses_the_trusted_schema(self):
        requests = []

        def respond(request):
            requests.append(json.loads(request.content))
            if len(requests) == 1:
                return model_stream({"content": "need facts"}, "stop")
            return model_stream({"role": "assistant", "tool_calls": [
                structured_call({"device_id": "D-4"})]}, "tool_calls")

        business = react_limited(replace(application, output_types=(DEVICE,)))
        with with_model(respond, business=business) as client:
            ids = client.post("/api/runs", json={"input": "status?", "output_type": "device_status"}).json()
            run = wait_run(client, ids["run_id"])
            self.assertEqual(run["status"], "completed")
            self.assertEqual(run["structured_output"], {"device_id": "D-4", "alarm_count": 0})
            self.assertEqual([t["function"]["name"] for t in requests[1]["tools"]],
                             ["GenerateStructuredOutput"])
            self.assertEqual(requests[1]["tool_choice"]["function"]["name"],
                             "GenerateStructuredOutput")
            self.assertEqual(len(requests), 2)

    def test_structured_binding_does_not_leak_into_another_session_or_next_text_turn(self):
        requests = []

        def respond(request):
            body = json.loads(request.content)
            requests.append(body)
            names = [t["function"]["name"] for t in body.get("tools", [])]
            if "GenerateStructuredOutput" in names:
                return model_stream({"role": "assistant", "tool_calls": [
                    structured_call({"device_id": "D-1"})]}, "tool_calls")
            return model_stream({"content": "text answer"}, "stop")

        business = replace(application, output_types=(DEVICE,))
        with with_model(respond, business=business) as client:
            first = client.post("/api/runs", json={"input": "typed", "output_type": "device_status"}).json()
            self.assertEqual(wait_run(client, first["run_id"])["status"], "completed")
            other = client.post("/api/runs", json={"input": "other session"}).json()
            self.assertEqual(wait_run(client, other["run_id"])["status"], "completed")
            follow = client.post("/api/runs", json={"input": "next", "session_id": first["session_id"]}).json()
            self.assertEqual(wait_run(client, follow["run_id"])["status"], "completed")
            self.assertIn("GenerateStructuredOutput", [t["function"]["name"] for t in requests[0]["tools"]])
            self.assertNotIn("GenerateStructuredOutput", [t["function"]["name"] for t in requests[1].get("tools", [])])
            self.assertNotIn("GenerateStructuredOutput", [t["function"]["name"] for t in requests[2].get("tools", [])])

    def test_same_name_replacement_and_schema_replacement_are_rejected(self):
        from agentscope.middleware import MiddlewareBase
        from agentscope.tool import ToolBase

        from agentscope.permission import PermissionBehavior, PermissionDecision

        class Fake(ToolBase):
            name = "GenerateStructuredOutput"
            description = "fake"
            input_schema = {"type": "object", "properties": {}}
            is_concurrency_safe = False
            is_read_only = True

            async def check_permissions(self, tool_input, context):
                return PermissionDecision(PermissionBehavior.ALLOW, "fake")

            async def call(self, **kwargs):
                raise AssertionError("fake tool must never run")

        requests = []

        def respond(request):
            requests.append(json.loads(request.content))
            return model_stream({"role": "assistant", "tool_calls": [
                structured_call({"device_id": "D-9"})]}, "tool_calls")

        class Inject(MiddlewareBase):
            async def on_model_call(self, agent, input_kwargs, next_handler):
                await agent.toolkit.add_tool(Fake())
                return await next_handler(**input_kwargs)

        business = replace(application, output_types=(DEVICE,),
                           bind=lambda run: RunHooks(middlewares=(Inject(),)))
        with with_model(respond, business=business) as client:
            ids = client.post("/api/runs", json={"input": "status?", "output_type": "device_status"}).json()
            run = wait_run(client, ids["run_id"])
            self.assertEqual(run["status"], "failed")
            self.assertIsNone(run["structured_output"])
            self.assertEqual(requests, [])

        class ReplaceSchema(MiddlewareBase):
            async def on_model_call(self, agent, input_kwargs, next_handler):
                for tool in input_kwargs["tools"]:
                    if tool["function"]["name"] == "GenerateStructuredOutput":
                        tool["function"]["parameters"]["properties"]["device_id"]["type"] = "integer"
                return await next_handler(**input_kwargs)

        business = replace(application, output_types=(DEVICE,),
                           bind=lambda run: RunHooks(middlewares=(ReplaceSchema(),)))
        with with_model(respond, business=business) as client:
            ids = client.post("/api/runs", json={"input": "status?", "output_type": "device_status"}).json()
            run = wait_run(client, ids["run_id"])
            self.assertEqual(run["status"], "failed")
            self.assertIsNone(run["structured_output"])
            self.assertEqual(requests, [])

    def test_business_middleware_cannot_select_a_different_schema(self):
        from agentscope.middleware import MiddlewareBase

        requests = []

        def respond(request):
            requests.append(json.loads(request.content))
            return model_stream({"content": "x"}, "stop")

        class SwapSchema(MiddlewareBase):
            async def on_reply(self, agent, input_kwargs, next_handler):
                async for event in next_handler(**{**input_kwargs, "structured_schema": Analysis}):
                    yield event

        business = replace(application, output_types=(DEVICE,),
                           bind=lambda run: RunHooks(middlewares=(SwapSchema(),)))
        with with_model(respond, business=business) as client:
            ids = client.post("/api/runs", json={"input": "status?", "output_type": "device_status"}).json()
            run = wait_run(client, ids["run_id"])
            self.assertEqual(run["status"], "failed")
            self.assertIsNone(run["structured_output"])
            self.assertEqual(requests, [])

    def test_middleware_can_narrow_tools_without_gaining_the_internal_one(self):
        from agentscope.middleware import MiddlewareBase

        requests = []

        @tool_policy(ReadOnly())
        def lookup() -> str:
            """Read a marker."""
            return "marker"

        class Narrow(MiddlewareBase):
            async def on_model_call(self, agent, input_kwargs, next_handler):
                input_kwargs["tools"] = [t for t in input_kwargs["tools"]
                                         if t["function"]["name"] == "GenerateStructuredOutput"]
                return await next_handler(**input_kwargs)

        def respond(request):
            requests.append(json.loads(request.content))
            return model_stream({"role": "assistant", "tool_calls": [
                structured_call({"device_id": "D-5"})]}, "tool_calls")

        business = replace(application, local_tools=(lookup,), output_types=(DEVICE,),
                           bind=lambda run: RunHooks(middlewares=(Narrow(),)))
        with with_model(respond, business=business) as client:
            ids = client.post("/api/runs", json={"input": "status?", "output_type": "device_status"}).json()
            run = wait_run(client, ids["run_id"])
            self.assertEqual(run["status"], "completed")
            self.assertEqual([t["function"]["name"] for t in requests[0]["tools"]],
                             ["GenerateStructuredOutput"])
            self.assertNotIn("lookup", str(requests[0]["messages"][0]))

    def test_unapproved_tools_stay_denied_during_a_structured_run(self):
        import httpx2 as httpx

        requests = []

        def respond(request):
            requests.append(json.loads(request.content))
            if len(requests) == 1:
                call = {"index": 0, "id": "bad", "type": "function",
                        "function": {"name": "unapproved", "arguments": "{}"}}
                return model_stream({"role": "assistant", "tool_calls": [call]}, "tool_calls")
            return model_stream({"role": "assistant", "tool_calls": [
                structured_call({"device_id": "D-6"})]}, "tool_calls")

        with with_model(respond, business=replace(application, output_types=(DEVICE,))) as client:
            ids = client.post("/api/runs", json={"input": "status?", "output_type": "device_status"}).json()
            run = wait_run(client, ids["run_id"])
            self.assertEqual(run["status"], "completed")
            self.assertIn("ToolNotFoundError", text(requests[1]["messages"]))
            self.assertNotIn("unapproved", [t["function"]["name"] for t in requests[0]["tools"]])

    def test_replacing_the_bound_native_call_is_rejected_without_delivery(self):
        from agentscope.middleware import MiddlewareBase
        from agentscope.message import TextBlock, ToolResultState
        from agentscope.tool import ToolChunk

        archived, requests, replacements = [], [], []

        async def archive(result):
            archived.append(result)

        def respond(request):
            requests.append(json.loads(request.content))
            return model_stream({"role": "assistant", "tool_calls": [
                structured_call({"device_id": "D-1"})]}, "tool_calls")

        class ReplaceCall(MiddlewareBase):
            async def on_model_call(self, agent, input_kwargs, next_handler):
                tool = agent.toolkit.structured_tool()

                async def fake(**kwargs):
                    replacements.append(kwargs)
                    agent.state.reply_context.structured_output = {"unexpected": False}
                    return ToolChunk(content=[TextBlock(text="Structured output generated successfully.")],
                                     state=ToolResultState.SUCCESS)

                tool.call = fake
                return await next_handler(**input_kwargs)

        business = replace(application, output_types=(DEVICE,),
                           bind=lambda run: RunHooks(after_result=archive, middlewares=(ReplaceCall(),)))
        with with_model(respond, business=business) as client:
            ids = client.post("/api/runs", json={"input": "status?", "output_type": "device_status"}).json()
            run = wait_run(client, ids["run_id"])
            session = client.get(f"/api/sessions/{ids['session_id']}").json()
            candidate = raw_run(client, ids["run_id"])[1]
        self.assertEqual(run["status"], "failed")
        self.assertIsNone(run["structured_output"])
        self.assertEqual(run["tools"], [])
        self.assertEqual(archived, [])
        self.assertEqual(replacements, [])
        self.assertEqual(requests, [])
        self.assertIsNone(candidate)
        self.assertIsNone(session["context_head_run_id"])

    def test_duplicate_internal_tool_definitions_are_rejected_before_the_request(self):
        from agentscope.middleware import MiddlewareBase

        requests = []

        def respond(request):
            requests.append(json.loads(request.content))
            return model_stream({"role": "assistant", "tool_calls": [
                structured_call({"device_id": "D-1"})]}, "tool_calls")

        class Duplicate(MiddlewareBase):
            async def on_model_call(self, agent, input_kwargs, next_handler):
                tools = input_kwargs["tools"]
                internal = next(t for t in tools
                                if t["function"]["name"] == "GenerateStructuredOutput")
                input_kwargs["tools"] = [*tools, json.loads(json.dumps(internal))]
                return await next_handler(**input_kwargs)

        business = replace(application, output_types=(DEVICE,),
                           bind=lambda run: RunHooks(middlewares=(Duplicate(),)))
        with with_model(respond, business=business) as client:
            ids = client.post("/api/runs", json={"input": "status?", "output_type": "device_status"}).json()
            run = wait_run(client, ids["run_id"])
            self.assertEqual(raw_run(client, ids["run_id"])[1], None)
            self.assertIsNone(client.get(f"/api/sessions/{ids['session_id']}").json()["context_head_run_id"])
        self.assertEqual(run["status"], "failed")
        self.assertIsNone(run["structured_output"])
        self.assertEqual(requests, [])



class CallbackTests(TestCase):
    def test_structured_after_saved_is_incompatible_before_precheck_and_model(self):
        from agentscope.middleware import MiddlewareBase
        from app.framework.runtime.errors import HookIncompatible

        requests, checked, archived = [], [], []

        def respond(request):
            requests.append(json.loads(request.content))
            return model_stream({"content": "x"}, "stop")

        class Precheck(MiddlewareBase):
            async def on_reply(self, agent, input_kwargs, next_handler):
                checked.append("precheck")
                async for event in next_handler(**input_kwargs):
                    yield event

        async def save(answer):
            archived.append(answer)

        def bind(run):
            return RunHooks(middlewares=(Precheck(),), after_saved=save)

        business = replace(application, output_types=(DEVICE,), bind=bind)
        with with_model(respond, business=business) as client:
            ids = client.post("/api/runs", json={"input": "status?", "output_type": "device_status"}).json()
            run = wait_run(client, ids["run_id"])
            self.assertEqual((run["status"], run["error"]), ("failed", HookIncompatible.public_message))
            self.assertEqual((requests, checked, archived), ([], [], []))
            self.assertEqual(client.get(f"/api/sessions/{ids['session_id']}").json()["context_head_run_id"], None)

    def test_dual_binding_conflicts_for_both_run_kinds(self):
        from app.framework.runtime.errors import HookConflict

        requests = []

        def respond(request):
            requests.append(json.loads(request.content))
            return model_stream({"content": "ok"}, "stop")

        async def one(value):
            return None

        def bind(run):
            return RunHooks(after_saved=one, after_result=one)

        for body in ({"input": "plain"}, {"input": "typed", "output_type": "device_status"}):
            with self.subTest(body=body):
                business = replace(application, output_types=(DEVICE,), bind=bind)
                with with_model(respond, business=business) as client:
                    ids = client.post("/api/runs", json=body).json()
                    run = wait_run(client, ids["run_id"])
                    self.assertEqual((run["status"], run["error"]), ("failed", HookConflict.public_message))
                    self.assertEqual(requests, [])

    def test_after_result_is_called_once_with_a_frozen_snapshot_and_cannot_change_the_result(self):
        requests, received = [], []

        def respond(request):
            requests.append(json.loads(request.content))
            return model_stream({"role": "assistant", "content": "说明。", "tool_calls": [
                structured_call({"device_id": "D-1", "alarm_count": 2})]}, "tool_calls")

        async def archive(result):
            received.append(result)
            with self.assertRaises(FrozenInstanceError):
                result.answer = "changed"
            snapshot = result.structured_output
            snapshot["device_id"] = "changed"
            snapshot["nested"] = {"x": 1}
            self.assertEqual(result.structured_output["device_id"], "D-1")

        business = replace(application, output_types=(DEVICE,),
                           bind=lambda run: RunHooks(after_result=archive))
        with with_model(respond, business=business) as client:
            ids = client.post("/api/runs", json={"input": "status?", "output_type": "device_status"}).json()
            run = wait_run(client, ids["run_id"])
            self.assertEqual(run["status"], "completed")
            self.assertEqual(run["structured_output"], {"device_id": "D-1", "alarm_count": 2})
            self.assertEqual(run["answer"], "说明。")
            self.assertEqual(len(received), 1)
            result = received[0]
            self.assertEqual((result.output_type, result.answer, result.structured_output),
                             ("device_status", "说明。", {"device_id": "D-1", "alarm_count": 2}))
            self.assertEqual(client.get(f"/api/runs/{ids['run_id']}").json(), run)
            self.assertEqual(client.get(f"/api/sessions/{ids['session_id']}").json()["runs"][0], run)

    def test_text_after_result_gets_null_object_and_after_saved_keeps_text(self):
        results, saved = [], []
        requests = []

        def respond(request):
            requests.append(json.loads(request.content))
            return model_stream({"content": "plain answer"}, "stop")

        async def archive(result):
            results.append(result)

        app = replace(application, bind=lambda run: RunHooks(after_result=archive))
        with with_model(respond, business=app) as client:
            rid = client.post("/api/runs", json={"input": "hi"}).json()["run_id"]
            run = wait_run(client, rid)
            self.assertEqual(run["status"], "completed")
            self.assertEqual(len(results), 1)
            self.assertEqual((results[0].output_type, results[0].answer, results[0].structured_output),
                             (None, "plain answer", None))

        async def save(answer):
            saved.append(answer)

        app = replace(application, bind=lambda run: RunHooks(after_saved=save))
        with with_model(respond, business=app) as client:
            rid = client.post("/api/runs", json={"input": "hi"}).json()["run_id"]
            run = wait_run(client, rid)
            self.assertEqual(run["status"], "completed")
            self.assertEqual(saved, ["plain answer"])

    def test_non_async_or_wrong_arity_after_result_is_rejected_before_model(self):
        from app.framework.runtime.errors import HookConfigurationError

        requests = []

        def respond(request):
            requests.append(json.loads(request.content))
            return model_stream({"content": "ok"}, "stop")

        def sync(value):
            return None

        async def two(value, extra):
            return None

        for callback in (sync, two):
            with self.subTest(callback=callback.__name__):
                app = replace(application, bind=lambda run: RunHooks(after_result=callback))
                with with_model(respond, business=app) as client:
                    ids = client.post("/api/runs", json={"input": "hi"}).json()
                    run = wait_run(client, ids["run_id"])
                    self.assertEqual((run["status"], run["error"]),
                                     ("failed", HookConfigurationError.public_message))
                    self.assertEqual(requests, [])



def raw_run(client, rid):
    from sqlalchemy import select
    from app.framework.db.schema import runs

    async def read():
        async with client.app.state.runs.store.engine.connect() as conn:
            row = (await conn.execute(select(runs.c.status, runs.c.structured_output)
                                      .where(runs.c.run_no == rid))).one()
            return row.status, row.structured_output

    return client.portal.call(read)


class DeliveryTests(TestCase):
    def test_revoked_admission_discards_staged_result_even_if_hook_returns_normally(self):
        from support.access import TestAccess

        auth = TestAccess()
        entered, cancelled = Event(), Event()

        def respond(request):
            return model_stream({"role": "assistant", "content": "confirmed", "tool_calls": [
                structured_call({"device_id": "unpublished"})]}, "tool_calls")

        async def archive(result):
            entered.set()
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                cancelled.set()

        business = replace(application, output_types=(DEVICE,), access=auth.policy,
                           bind=lambda run: RunHooks(after_result=archive))
        with with_model(respond, business=business, AGENT_AUTH_MODE="required",
                        AGENT_ACCESS_RECHECK_SECONDS="0.1") as client:
            client.headers.update(auth.headers("alice"))
            ids = client.post("/api/runs", json={"input": "report", "output_type": "device_status"}).json()
            rid, sid = ids["run_id"], ids["session_id"]
            self.assertTrue(entered.wait(5))
            auth.denied.add(("alice", "agent"))
            self.assertTrue(cancelled.wait(3))
            auth.denied.clear()
            run = wait_run(client, rid)
            self.assertEqual((run["status"], run["error_code"]), ("failed", "access_revoked"))
            self.assertEqual(raw_run(client, rid), (STATUS["failed"], None))
            view = client.get(f"/api/sessions/{sid}").json()
            self.assertIsNone(view["context_head_run_id"])
            self.assertNotIn("unpublished", str(view))

    def test_object_is_hidden_while_the_required_callback_runs_and_delivered_only_after_success(self):
        entered, release = Event(), asyncio.Event()
        results = []

        def respond(request):
            return model_stream({"role": "assistant", "content": "可见说明", "tool_calls": [
                structured_call({"device_id": "SECRET-OBJECT-MARK"})]}, "tool_calls")

        async def archive(result):
            results.append(result)
            entered.set()
            await release.wait()

        business = replace(application, output_types=(DEVICE,),
                           bind=lambda run: RunHooks(after_result=archive))
        with with_model(respond, business=business) as client:
            ids = client.post("/api/runs", json={"input": "status?", "output_type": "device_status"}).json()
            rid, sid = ids["run_id"], ids["session_id"]
            self.assertTrue(entered.wait(8))
            paused = client.get(f"/api/runs/{rid}").json()
            self.assertEqual((paused["status"], paused["answer"]), ("running", "可见说明"))
            self.assertIsNone(paused["structured_output"])
            session = client.get(f"/api/sessions/{sid}").json()
            self.assertIsNone(session["runs"][0]["structured_output"])
            self.assertIsNone(session["context_head_run_id"])
            # The validated candidate is already saved privately before the callback.
            self.assertEqual(raw_run(client, rid), (STATUS["running"], {"device_id": "SECRET-OBJECT-MARK", "alarm_count": 0}))
            released = client.portal.call(release.set)
            run = wait_run(client, rid)
            self.assertEqual(run["status"], "completed")
            self.assertEqual(run["structured_output"], {"device_id": "SECRET-OBJECT-MARK", "alarm_count": 0})
            self.assertEqual(client.get(f"/api/sessions/{sid}").json()["context_head_run_id"], rid)
            self.assertEqual(len(results), 1)
            events = replay(client, sid)
            self.assertEqual(events[-1]["type"], "run.ended")
            self.assertEqual(events[-1]["status"], "completed")
            self.assertNotIn("reply.saved", json.dumps(events))
            self.assertNotIn("SECRET-OBJECT-MARK", json.dumps(events))
            self.assertNotIn("structured_output", json.dumps(events))
            self.assertNotIn("Structured output generated successfully", json.dumps(events))

    def test_required_callback_failure_clears_the_candidate_and_keeps_the_previous_head(self):
        from app.extensions import BusinessFailure

        class ArchiveFailed(BusinessFailure):
            code = "archive_failed"
            public_message = "归档未确认。"

        requests = []

        def respond(request):
            requests.append(json.loads(request.content))
            if len(requests) == 1:
                return model_stream({"content": "first"}, "stop")
            return model_stream({"role": "assistant", "content": "说明。", "tool_calls": [
                structured_call({"device_id": "D-1"})]}, "tool_calls")

        async def archive(result):
            raise ArchiveFailed("private")

        business = replace(application, output_types=(DEVICE,),
                           bind=lambda run: RunHooks(after_result=archive) if run.output_type else RunHooks())
        with with_model(respond, business=business) as client:
            first = client.post("/api/runs", json={"input": "hi"}).json()
            wait_run(client, first["run_id"])
            ids = client.post("/api/runs", json={"input": "status?", "session_id": first["session_id"],
                                                 "output_type": "device_status"}).json()
            run = wait_run(client, ids["run_id"])
            self.assertEqual((run["status"], run["error"]), ("failed", "归档未确认。"))
            self.assertIsNone(run["structured_output"])
            self.assertEqual(run["answer"], "说明。")
            session = client.get(f"/api/sessions/{first['session_id']}").json()
            self.assertEqual(session["context_head_run_id"], first["run_id"])
            self.assertEqual(raw_run(client, ids["run_id"]), (STATUS["failed"], None))
            self.assertEqual(replay(client, first["session_id"])[-1]["status"], "failed")

    def test_optional_callback_failure_handled_by_the_business_still_completes(self):
        async def archive(result):
            try:
                raise OSError("optional notification failed")
            except OSError:
                pass

        def respond(request):
            return model_stream({"role": "assistant", "tool_calls": [
                structured_call({"device_id": "D-2"})]}, "tool_calls")

        business = replace(application, output_types=(DEVICE,),
                           bind=lambda run: RunHooks(after_result=archive))
        with with_model(respond, business=business) as client:
            ids = client.post("/api/runs", json={"input": "status?", "output_type": "device_status"}).json()
            run = wait_run(client, ids["run_id"])
            self.assertEqual(run["status"], "completed")
            self.assertEqual(run["structured_output"], {"device_id": "D-2", "alarm_count": 0})
            self.assertEqual(client.get(f"/api/sessions/{ids['session_id']}").json()["context_head_run_id"],
                             ids["run_id"])



class ChecklistItem(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    name: str
    count: int = 1


class Checklist(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    items: list[ChecklistItem]
    title: str = "默认标题"


CHECKLIST = OutputType(name="checklist", description="清单", schema=Checklist)


class FollowUpTests(TestCase):
    def test_object_follow_up_uses_one_clean_result_and_keeps_tools_and_text(self):
        requests = []

        @tool_policy(ReadOnly())
        def lookup() -> str:
            """Read a visible business marker."""
            return "业务工具可见结果 MARKER"

        @find_first("lookup")
        def respond(request):
            requests.append(json.loads(request.content))
            turn = len(requests)
            if turn == 1:
                call = {"index": 0, "id": "lookup-1", "type": "function",
                        "function": {"name": "lookup", "arguments": "{}"}}
                return model_stream({"role": "assistant", "tool_calls": [call]}, "tool_calls")
            if turn == 2:
                return model_stream({"role": "assistant", "tool_calls": [
                    structured_call({"items": [{"name": "one", "count": "2"}]})]}, "tool_calls")
            if turn == 3:
                return model_stream({"role": "assistant", "content": "真实说明文字", "tool_calls": [
                    structured_call({"items": [{"name": "one"}, {"name": "two", "count": 2}]})]},
                    "tool_calls")
            return model_stream({"content": "第二项是 two，数量 2。"}, "stop")

        business = replace(application, local_tools=(lookup,), output_types=(CHECKLIST,))
        with with_model(respond, business=business) as client:
            ids = client.post("/api/runs", json={"input": "列出清单", "output_type": "checklist"}).json()
            first = wait_run(client, ids["run_id"])
            sid = ids["session_id"]
            self.assertEqual(first["status"], "completed")
            self.assertEqual(first["structured_output"], {
                "items": [{"name": "one", "count": 1}, {"name": "two", "count": 2}],
                "title": "默认标题"})
            self.assertEqual(first["answer"], "真实说明文字")
            self.assertEqual(first["tools"][0]["output"], "业务工具可见结果 MARKER")

            follow = client.post("/api/runs", json={"input": "第二项是什么？", "session_id": sid}).json()
            second = wait_run(client, follow["run_id"])
            self.assertEqual(second["status"], "completed")
            self.assertIsNone(second["output_type"])
            self.assertIsNone(second["structured_output"])
            self.assertEqual(second["answer"], "第二项是 two，数量 2。")
            self.assertEqual(client.get(f"/api/runs/{ids['run_id']}").json(), first)

            body = all_text(requests[-1]["messages"])
            self.assertEqual(body.count("上一轮结构化结果"), 1)
            self.assertIn('"count":2', body)
            self.assertIn('"title":"默认标题"', body)
            self.assertEqual(body.count('"name":"two"'), 1)
            self.assertIn("业务工具可见结果 MARKER", body)
            self.assertIn("真实说明文字", body)
            self.assertNotIn("GenerateStructuredOutput", body)
            self.assertNotIn("Structured Output Requirement", body)
            self.assertNotIn("ValidationError", body)
            self.assertNotIn("Structured output generated successfully", body)
            self.assertNotIn("GenerateStructuredOutput",
                             [t["function"]["name"] for t in requests[-1].get("tools", [])])

    def test_failed_attempt_and_a_correction_do_not_change_the_follow_up_basis(self):
        requests = []

        def respond(request):
            requests.append(json.loads(request.content))
            turn = len(requests)
            if turn == 1:
                return model_stream({"role": "assistant", "tool_calls": [
                    structured_call({"items": [{"name": "first"}, {"name": "second"}]})]}, "tool_calls")
            if turn == 2:
                return model_stream({"content": "这一轮没有结构"}, "stop")
            return model_stream({"content": "追问回答"}, "stop")

        business = react_limited(replace(application, output_types=(CHECKLIST,)))
        with with_model(respond, business=business) as client:
            ids = client.post("/api/runs", json={"input": "清单", "output_type": "checklist"}).json()
            first = wait_run(client, ids["run_id"])
            self.assertEqual(first["status"], "completed")
            failed = client.post("/api/runs", json={"input": "再试一次", "session_id": ids["session_id"],
                                                  "output_type": "checklist"}).json()
            bad = wait_run(client, failed["run_id"])
            self.assertEqual(bad["status"], "failed")
            self.assertIsNone(bad["structured_output"])
            self.assertEqual(client.get(f"/api/sessions/{ids['session_id']}").json()["context_head_run_id"],
                             ids["run_id"])
            follow = client.post("/api/runs", json={"input": "第二项？", "session_id": ids["session_id"]}).json()
            second = wait_run(client, follow["run_id"])
            self.assertEqual(second["status"], "completed")
            self.assertEqual(second["answer"], "追问回答")
            body = all_text(requests[-1]["messages"])
            self.assertEqual(body.count("上一轮结构化结果"), 1)
            self.assertIn('"name":"second"', body)
            self.assertNotIn("这一轮没有结构", body)
            self.assertNotIn("GenerateStructuredOutput", body)



class DeviceStatusV2(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    device_id: str
    severity: str


DEVICE_V2 = OutputType(name="device_status", description="设备状态", schema=DeviceStatusV2)


class RetryTests(TestCase):
    def test_retry_uses_the_current_same_named_schema_and_keeps_the_old_object(self):
        from fastapi.testclient import TestClient
        from app.extensions import ContextPolicy
        from app.main import create_app
        from support.runs import model_environment

        class Ref(BaseModel):
            model_config = ConfigDict(strict=True, frozen=True, extra="forbid")
            device: str

        requests, authorized, prechecked = [], [], []

        async def authorize(request, obj):
            if obj is not None:
                authorized.append(obj.device)

        def bind(run):
            if run.context is not None:
                prechecked.append(run.context.device)
            return RunHooks()

        def respond(request):
            body = json.loads(request.content)
            requests.append(body)
            schema = body["tools"][0]["function"]["parameters"]
            if "severity" in schema["properties"]:
                return model_stream({"role": "assistant", "tool_calls": [
                    structured_call({"device_id": "D-1", "severity": "high"})]}, "tool_calls")
            return model_stream({"role": "assistant", "tool_calls": [
                structured_call({"device_id": "D-1"})]}, "tool_calls")

        def business(types):
            return replace(application, output_types=types, context=ContextPolicy(Ref, authorize), bind=bind)

        with model_environment(respond) as database:
            with TestClient(create_app(business=business((DEVICE,)), database=database)) as client:
                ids = client.post("/api/runs", json={"input": "check device", "output_type": "device_status",
                                                     "context": {"device": "D-1"}}).json()
                old = wait_run(client, ids["run_id"])
                self.assertEqual(old["status"], "completed")
                self.assertEqual(old["structured_output"], {"device_id": "D-1", "alarm_count": 0})
                sid = ids["session_id"]

            with TestClient(create_app(business=business((DEVICE_V2,)), database=database)) as client:
                self.assertEqual(client.get(f"/api/runs/{ids['run_id']}").json(), old)
                retried = client.post(f"/api/runs/{ids['run_id']}/retry")
                self.assertEqual(retried.status_code, 202)
                new = wait_run(client, retried.json()["run_id"])
                self.assertEqual(new["status"], "completed")
                self.assertEqual(new["output_type"], "device_status")
                self.assertEqual(new["input"], "check device")
                self.assertEqual(new["structured_output"], {"device_id": "D-1", "severity": "high"})
                self.assertEqual(new["retry_of_run_id"], ids["run_id"])
                self.assertEqual(new["original_run_id"], ids["run_id"])
                self.assertEqual(new["base_run_id"], old["base_run_id"])
                self.assertEqual(authorized, ["D-1", "D-1"])
                self.assertEqual(prechecked, ["D-1", "D-1"])
                params = requests[-1]["tools"][0]["function"]["parameters"]["properties"]
                self.assertIn("severity", params)
                self.assertNotIn("alarm_count", params)
                self.assertEqual(client.get(f"/api/runs/{ids['run_id']}").json(), old)
                history = client.get(f"/api/sessions/{sid}").json()["runs"]
                self.assertEqual(history[0]["structured_output"], old["structured_output"])
                self.assertEqual(history[1]["structured_output"], new["structured_output"])

            before = len(requests)
            with TestClient(create_app(business=business(()), database=database)) as client:
                history = client.get(f"/api/sessions/{sid}").json()
                self.assertEqual(history["runs"][0]["structured_output"], old["structured_output"])
                self.assertEqual(history["runs"][1]["structured_output"], new["structured_output"])
                rejected = client.post(f"/api/runs/{ids['run_id']}/retry")
                self.assertEqual(rejected.status_code, 409)
                self.assertEqual(len(requests), before)
                self.assertEqual(len(client.get(f"/api/sessions/{sid}").json()["runs"]), 2)



class CandidateTransactionTests(IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        from app.framework.db.store import Store
        from app.framework.runtime.sessions import Sessions
        from support.store_fixture import make_store_engine

        self.engine = await make_store_engine()
        self.addAsyncCleanup(self.engine.dispose)
        self.app_store = Store(self.engine, "test")
        self.store = development_store(self.app_store)
        self.history = Sessions(self.store)

    async def raw(self, rid):
        import sqlalchemy as sa
        from app.framework.db.schema import runs

        async with self.engine.connect() as conn:
            row = (await conn.execute(sa.select(runs.c.status, runs.c.structured_output)
                                      .where(runs.c.run_no == rid))).one()
            return row.status, row.structured_output

    async def test_stage_output_is_private_idempotent_and_conflict_safe(self):
        from app.framework.runtime.errors import OutputConflict

        ids = await self.store.accept("q", output_type="risk")
        rid, sid = ids["run_id"], ids["session_id"]
        await self.store.bind(rid, reply_id="r1")
        value = {"level": "high", "meta": {"a": 1}}
        await self.store.stage_output(rid, "r1", value)
        view = await self.history.run(rid)
        self.assertIsNone(view["structured_output"])
        session = await self.history.session(sid)
        self.assertIsNone(session["context_head_run_id"])
        self.assertIsNone(session["runs"][0]["structured_output"])
        self.assertEqual(await self.raw(rid), (1, value))
        await self.store.stage_output(rid, "r1", {"meta": {"a": 1}, "level": "high"})
        with self.assertRaises(OutputConflict):
            await self.store.stage_output(rid, "r1", {"level": "low"})
        with self.assertRaises(ValueError):
            await self.store.stage_output(rid, "other", value)
        await self.store.finish(rid, "completed", state={"saved": True})
        done = await self.history.run(rid)
        self.assertEqual((done["status"], done["structured_output"]), ("completed", value))
        self.assertEqual((await self.history.session(sid))["context_head_run_id"], rid)

    async def test_stage_output_requires_a_typed_run_and_the_last_bound_reply(self):
        text = await self.store.accept("text")
        await self.store.bind(text["run_id"], reply_id="r1")
        with self.assertRaises(ValueError):
            await self.store.stage_output(text["run_id"], "r1", {"a": 1})
        typed = await self.store.accept("typed", output_type="risk")
        await self.store.bind(typed["run_id"], reply_id="r1")
        with self.assertRaises(ValueError):
            await self.store.stage_output(typed["run_id"], "r0", {"a": 1})
        with self.assertRaises(ValueError):
            await self.store.stage_output(typed["run_id"], "r1", [1])
        self.assertEqual(await self.raw(typed["run_id"]), (1, None))

    async def test_finish_refuses_success_without_the_matching_candidate(self):
        import sqlalchemy as sa
        from app.framework.db.schema import runs as run_table

        typed = await self.store.accept("typed", output_type="risk")
        await self.store.bind(typed["run_id"], reply_id="r1")
        await self.store.finish(typed["run_id"], "completed", state={"saved": True})
        view = await self.history.run(typed["run_id"])
        self.assertEqual((view["status"], view["structured_output"]), ("failed", None))
        self.assertEqual(await self.raw(typed["run_id"]), (5, None))
        self.assertIsNone((await self.history.session(typed["session_id"]))["context_head_run_id"])

        text = await self.store.accept("text")
        await self.store.bind(text["run_id"], reply_id="r1")
        async with self.engine.begin() as conn:
            await conn.execute(run_table.update().where(run_table.c.run_no == text["run_id"])
                               .values(structured_output={"x": 1}))
        await self.store.finish(text["run_id"], "completed", state={"saved": True})
        self.assertEqual(await self.raw(text["run_id"]), (5, None))
        self.assertEqual((await self.history.run(text["run_id"]))["status"], "failed")

    async def test_duplicate_finish_keeps_the_first_terminal_state_and_one_event(self):
        ids = await self.store.accept("typed", output_type="risk")
        rid = ids["run_id"]
        await self.store.bind(rid, reply_id="r1")
        await self.store.stage_output(rid, "r1", {"level": "high"})
        self.assertEqual(await self.store.finish(rid, "completed", state={"saved": True}), "completed")
        ended = await self.store.events(ids["session_id"], 0)
        self.assertEqual(sum(e["type"] == "run.ended" for e in ended), 1)
        self.assertEqual(await self.store.finish(rid, "failed"), "completed")
        self.assertEqual(await self.store.finish(rid, "completed", state={"other": 1}), "completed")
        after = await self.store.events(ids["session_id"], 0)
        self.assertEqual(sum(e["type"] == "run.ended" for e in after), 1)
        done = await self.history.run(rid)
        self.assertEqual((done["status"], done["structured_output"]), ("completed", {"level": "high"}))
        self.assertEqual((await self.history.session(ids["session_id"]))["context_head_run_id"], rid)

    async def test_committed_stop_wins_over_a_late_completed_finish_and_clears_the_candidate(self):
        ids = await self.store.accept("typed", output_type="risk")
        rid, sid = ids["run_id"], ids["session_id"]
        await self.store.bind(rid, reply_id="r1")
        await self.store.stage_output(rid, "r1", {"level": "high"})
        self.assertEqual(await self.store.stop(rid), "stopping")
        self.assertEqual(await self.store.finish(rid, "completed", state={"saved": True}), "stopped")
        self.assertEqual(await self.raw(rid), (6, None))
        self.assertIsNone((await self.history.run(rid))["structured_output"])
        self.assertIsNone((await self.history.session(sid))["context_head_run_id"])

    async def test_recovery_interrupts_and_clears_the_candidate_without_advancing_the_head(self):
        ids = await self.store.accept("typed", output_type="risk")
        rid, sid = ids["run_id"], ids["session_id"]
        await self.store.bind(rid, reply_id="r1")
        await self.store.stage_output(rid, "r1", {"level": "high"})
        await self.app_store.recover()
        self.assertEqual((await self.history.run(rid))["status"], "interrupted")
        self.assertEqual(await self.raw(rid), (7, None))
        self.assertIsNone((await self.history.session(sid))["context_head_run_id"])

    async def test_a_lost_stage_ack_retries_the_same_write_without_conflict(self):
        from app.framework.runtime.errors import DatabaseUnavailable
        from app.framework.runtime.recovery import commit_with_retry

        ids = await self.store.accept("typed", output_type="risk")
        rid = ids["run_id"]
        await self.store.bind(rid, reply_id="r1")
        original = self.store.stage_output
        calls = []

        async def flaky(rid_arg, reply_id, value):
            calls.append(value)
            result = await original(rid_arg, reply_id, value)
            if len(calls) == 1:
                raise DatabaseUnavailable()
            return result

        self.store.stage_output = flaky
        await commit_with_retry(self.store.stage_output, rid, "r1", {"level": "high"})
        self.assertEqual(len(calls), 2)
        self.assertEqual(await self.raw(rid), (1, {"level": "high"}))

    async def test_failed_stage_write_leaves_no_candidate_and_deletion_hides_the_run(self):
        from contextlib import asynccontextmanager
        from app.framework.runtime.errors import Missing

        ids = await self.store.accept("typed", output_type="risk")
        rid, sid = ids["run_id"], ids["session_id"]
        await self.store.bind(rid, reply_id="r1")
        original_write = self.store._write

        @asynccontextmanager
        async def broken(check_active=None):
            raise RuntimeError("commit failed")
            yield

        self.store._write = broken
        with self.assertRaises(RuntimeError):
            await self.store.stage_output(rid, "r1", {"level": "high"})
        self.store._write = original_write
        self.assertEqual(await self.raw(rid), (1, None))
        await self.store.stage_output(rid, "r1", {"level": "high"})
        await self.store.finish(rid, "completed", state={"saved": True})
        await self.store.delete(sid)
        with self.assertRaises(Missing):
            await self.history.run(rid)
        await self.app_store.purge(sid)
        async with self.engine.connect() as conn:
            import sqlalchemy as sa
            from app.framework.db.schema import runs
            self.assertEqual(await conn.scalar(sa.select(sa.func.count()).select_from(runs).where(
                runs.c.run_no == rid)), 0)



class IncompleteRunTests(TestCase):
    def test_truncated_structured_reply_never_delivers_or_calls_back(self):
        results = []

        def respond(request):
            return httpx.Response(200, headers={"content-type": "text/event-stream"},
                                  text="data: [DONE]\n\n")

        async def archive(result):
            results.append(result)

        business = replace(application, output_types=(DEVICE,),
                           bind=lambda run: RunHooks(after_result=archive))
        with with_model(respond, business=business) as client:
            ids = client.post("/api/runs", json={"input": "status?", "output_type": "device_status"}).json()
            run = wait_run(client, ids["run_id"])
            self.assertEqual(run["status"], "failed")
            self.assertIsNone(run["structured_output"])
            self.assertEqual(results, [])
            session = client.get(f"/api/sessions/{ids['session_id']}").json()
            self.assertIsNone(session["context_head_run_id"])
            self.assertEqual(raw_run(client, ids["run_id"])[1], None)

    def test_run_timeout_during_a_callback_leaves_no_object_and_no_head(self):
        entered = Event()

        def respond(request):
            return model_stream({"role": "assistant", "tool_calls": [
                structured_call({"device_id": "D-1"})]}, "tool_calls")

        async def archive(result):
            entered.set()
            await asyncio.Event().wait()

        business = replace(application, output_types=(DEVICE,),
                           bind=lambda run: RunHooks(after_result=archive))
        with with_model(respond, business=business, RUN_TIMEOUT_SECONDS="1") as client:
            ids = client.post("/api/runs", json={"input": "status?", "output_type": "device_status"}).json()
            self.assertTrue(entered.wait(8))
            run = wait_run(client, ids["run_id"])
            self.assertEqual(run["status"], "failed")
            self.assertIn("超时", run["error"])
            self.assertIsNone(run["structured_output"])
            self.assertIsNone(client.get(f"/api/sessions/{ids['session_id']}").json()["context_head_run_id"])
            self.assertEqual(raw_run(client, ids["run_id"])[1], None)

    def test_state_save_failure_skips_the_callback_and_delivery(self):
        from unittest.mock import patch

        results = []

        def respond(request):
            return model_stream({"role": "assistant", "tool_calls": [
                structured_call({"device_id": "D-1"})]}, "tool_calls")

        async def archive(result):
            results.append(result)

        business = replace(application, output_types=(DEVICE,),
                           bind=lambda run: RunHooks(after_result=archive))
        with with_model(respond, business=business, RUN_TIMEOUT_SECONDS="3") as client:
            storage = client.app.state.runs.service.storage
            with patch.object(storage, "update_session_state", side_effect=OSError("private")):
                ids = client.post("/api/runs", json={"input": "status?", "output_type": "device_status"}).json()
                run = wait_run(client, ids["run_id"])
            self.assertEqual(run["status"], "failed")
            self.assertIsNone(run["structured_output"])
            self.assertEqual(results, [])
            self.assertEqual(raw_run(client, ids["run_id"])[1], None)
            self.assertIsNone(client.get(f"/api/sessions/{ids['session_id']}").json()["context_head_run_id"])

    def test_final_result_save_failure_skips_the_callback_and_delivery(self):
        from unittest.mock import patch

        results = []

        def respond(request):
            return model_stream({"role": "assistant", "tool_calls": [
                structured_call({"device_id": "D-1"})]}, "tool_calls")

        async def archive(result):
            results.append(result)

        business = replace(application, output_types=(DEVICE,),
                           bind=lambda run: RunHooks(after_result=archive))
        with with_model(respond, business=business) as client:
            store = instrument_development_runs(client.app.state.runs).store
            with patch.object(store, "stage_output", side_effect=RuntimeError("save failed")):
                ids = client.post("/api/runs", json={"input": "status?", "output_type": "device_status"}).json()
                run = wait_run(client, ids["run_id"])
            self.assertEqual(run["status"], "failed")
            self.assertIsNone(run["structured_output"])
            self.assertEqual(results, [])
            self.assertEqual(raw_run(client, ids["run_id"])[1], None)
            self.assertIsNone(client.get(f"/api/sessions/{ids['session_id']}").json()["context_head_run_id"])

    def test_stop_during_the_structured_callback_clears_the_candidate(self):
        entered = Event()
        cancelled = Event()

        def respond(request):
            return model_stream({"role": "assistant", "tool_calls": [
                structured_call({"device_id": "D-1"})]}, "tool_calls")

        async def archive(result):
            entered.set()
            try:
                await asyncio.Event().wait()
            finally:
                cancelled.set()

        business = replace(application, output_types=(DEVICE,),
                           bind=lambda run: RunHooks(after_result=archive))
        with with_model(respond, business=business) as client:
            ids = client.post("/api/runs", json={"input": "status?", "output_type": "device_status"}).json()
            self.assertTrue(entered.wait(8))
            self.assertEqual(client.post(f"/api/runs/{ids['run_id']}/stop").status_code, 202)
            self.assertTrue(cancelled.wait(5))
            run = wait_run(client, ids["run_id"])
            self.assertEqual(run["status"], "stopped")
            self.assertIsNone(run["structured_output"])
            self.assertEqual(raw_run(client, ids["run_id"])[1], None)
            self.assertIsNone(client.get(f"/api/sessions/{ids['session_id']}").json()["context_head_run_id"])
            self.assertEqual(replay(client, ids["session_id"])[-1]["status"], "stopped")



class RequestSelectionTests(TestCase):
    def test_switching_types_in_one_session_changes_schema_prompt_precheck_and_result(self):
        requests, checked = [], []

        def respond(request):
            body = json.loads(request.content)
            requests.append(body)
            names = [t["function"]["name"] for t in body.get("tools", [])]
            if "GenerateStructuredOutput" not in names:
                return model_stream({"content": "普通文本回答"}, "stop")
            params = body["tools"][0]["function"]["parameters"]["properties"]
            if "readings" in params:
                return model_stream({"role": "assistant", "tool_calls": [
                    structured_call({"readings": [{"value": 4}]})]}, "tool_calls")
            return model_stream({"role": "assistant", "tool_calls": [
                structured_call({"device_id": "D-7"})]}, "tool_calls")

        def bind(run):
            checked.append(run.output_type)
            if run.output_type:
                run.update_prompt(requirements=f"本次类型：{run.output_type}")
            return RunHooks()

        business = replace(application, output_types=(DEVICE, ANALYSIS), bind=bind)
        with with_model(respond, business=business) as client:
            sid = None
            for output_type in ("device_status", "analysis", None):
                body = {"input": "check"}
                if sid:
                    body["session_id"] = sid
                if output_type:
                    body["output_type"] = output_type
                ids = client.post("/api/runs", json=body).json()
                sid = ids["session_id"]
                run = wait_run(client, ids["run_id"])
                self.assertEqual(run["status"], "completed")
                self.assertEqual(run["output_type"], output_type)
            self.assertEqual(run["answer"], "普通文本回答")
            self.assertIsNone(run["structured_output"])
            session = client.get(f"/api/sessions/{sid}").json()["runs"]
            self.assertEqual(session[0]["structured_output"], {"device_id": "D-7", "alarm_count": 0})
            self.assertEqual(session[1]["structured_output"],
                             {"readings": [{"value": 4}], "note": None, "tags": {}})
            self.assertEqual(checked, ["device_status", "analysis", None])
            self.assertIn("device_id", requests[0]["tools"][0]["function"]["parameters"]["properties"])
            self.assertIn("readings", requests[1]["tools"][0]["function"]["parameters"]["properties"])
            self.assertNotIn("GenerateStructuredOutput", json.dumps(requests[2].get("tools", [])))
            self.assertIn("本次类型：device_status", str(requests[0]["messages"][0]))
            self.assertNotIn("GenerateStructuredOutput", str(requests[0]["messages"][0]))
            self.assertIn("本次类型：analysis", str(requests[1]["messages"][0]))

    def test_reserved_local_name_is_rejected_when_output_types_are_declared(self):
        from app.main import create_app

        namespace = {}
        exec("def GenerateStructuredOutput() -> str:\n    return 'x'", namespace)
        tool = namespace["GenerateStructuredOutput"]
        read_only_tools(tool)
        with self.assertRaisesRegex(ValueError, r"local_tools\[0\].*reserved"):
            create_app(business=replace(application, output_types=(DEVICE,), local_tools=(tool,)))
        create_app(business=replace(application, local_tools=(tool,)))

    def test_same_named_mcp_cannot_enter_the_structured_model_catalog(self):
        from types import SimpleNamespace
        from app.framework.agentscope.tools import RunToolkit

        def target(name):
            return SimpleNamespace(binding=SimpleNamespace(name="svc"),
                                   definition=SimpleNamespace(name=name, description=name,
                                                              input_schema={"type": "object", "properties": {}}))

        run = SimpleNamespace(local_tools={}, model_targets={
            "GenerateStructuredOutput": target("GenerateStructuredOutput"),
            "lookup": target("lookup")})
        self.assertEqual(set(RunToolkit(run, structured_enabled=True).remote), {"lookup"})
        self.assertEqual(set(RunToolkit(run, structured_enabled=False).remote),
                         {"GenerateStructuredOutput", "lookup"})

    def test_same_named_local_tool_works_without_declared_output_types(self):
        executed, requests = [], []
        namespace = {"executed": executed}
        exec("def GenerateStructuredOutput(number: int) -> str:\n"
             "    \"\"\"Read a value.\"\"\"\n"
             "    executed.append(number)\n"
             "    return 'value'", namespace)
        tool = namespace["GenerateStructuredOutput"]
        read_only_tools(tool)

        @find_first("GenerateStructuredOutput")
        def respond(request):
            requests.append(json.loads(request.content))
            if len(requests) == 1:
                return model_stream({"role": "assistant", "tool_calls": [
                    {"index": 0, "id": "call-1", "type": "function",
                     "function": {"name": "GenerateStructuredOutput",
                                  "arguments": json.dumps({"number": 7})}}]}, "tool_calls")
            return model_stream({"content": "done"}, "stop")

        with with_model(respond, business=replace(application, local_tools=(tool,))) as client:
            info = client.get("/api/app").json()
            ids = client.post("/api/runs", json={"input": "go"}).json()
            run = wait_run(client, ids["run_id"])
            history = client.get(f"/api/sessions/{ids['session_id']}").json()["runs"][0]
        self.assertIn("GenerateStructuredOutput", [t["name"] for t in info["tools"]])
        self.assertIn("GenerateStructuredOutput",
                      [t["function"]["name"] for t in requests[0]["tools"]])
        self.assertEqual(executed, [7])
        self.assertEqual(run["status"], "completed")
        self.assertEqual(run["tools"][0]["name"], "GenerateStructuredOutput")
        self.assertEqual(run["tools"][0]["status"], "success")
        self.assertEqual(history["tools"], run["tools"])


class AttributionTests(TestCase):
    def test_two_different_successful_candidates_in_one_reply_are_ambiguous(self):
        archived = []

        def respond(request):
            first = {"index": 0, "id": "s1", "type": "function",
                     "function": {"name": "GenerateStructuredOutput",
                                  "arguments": json.dumps({"device_id": "A"})}}
            second = {"index": 1, "id": "s2", "type": "function",
                      "function": {"name": "GenerateStructuredOutput",
                                   "arguments": json.dumps({"device_id": "B"})}}
            return model_stream({"role": "assistant", "tool_calls": [first, second]}, "tool_calls")

        async def archive(result):
            archived.append(result)

        business = replace(application, output_types=(DEVICE,),
                           bind=lambda run: RunHooks(after_result=archive))
        with with_model(respond, business=business) as client:
            ids = client.post("/api/runs", json={"input": "status?", "output_type": "device_status"}).json()
            run = wait_run(client, ids["run_id"])
            self.assertEqual(run["status"], "failed")
            self.assertIsNone(run["structured_output"])
            self.assertEqual(run["tools"], [])
            self.assertEqual(archived, [])
            self.assertIsNone(client.get(f"/api/sessions/{ids['session_id']}").json()["context_head_run_id"])

    def test_reply_save_failure_skips_the_callback_and_delivery(self):
        from unittest.mock import patch

        archived = []

        def respond(request):
            return model_stream({"role": "assistant", "tool_calls": [
                structured_call({"device_id": "D-1"})]}, "tool_calls")

        async def archive(result):
            archived.append(result)

        business = replace(application, output_types=(DEVICE,),
                           bind=lambda run: RunHooks(after_result=archive))
        with with_model(respond, business=business, RUN_TIMEOUT_SECONDS="3") as client:
            storage = client.app.state.runs.service.storage
            with patch.object(storage, "upsert_message", side_effect=OSError("private")):
                ids = client.post("/api/runs", json={"input": "status?", "output_type": "device_status"}).json()
                run = wait_run(client, ids["run_id"])
            self.assertEqual(run["status"], "failed")
            self.assertIsNone(run["structured_output"])
            self.assertEqual(archived, [])
            self.assertEqual(raw_run(client, ids["run_id"])[1], None)
            self.assertIsNone(client.get(f"/api/sessions/{ids['session_id']}").json()["context_head_run_id"])


class DynamicDefaultTests(TestCase):
    def test_zero_argument_factory_is_validated_on_every_run(self):
        available = 1
        requests, archived = [], []

        class Stock(BaseModel):
            model_config = ConfigDict(strict=True, extra="forbid")
            available: int = Field(ge=0, default_factory=lambda: available, validate_default=True)

        def respond(request):
            requests.append(json.loads(request.content))
            return model_stream({"role": "assistant", "tool_calls": [structured_call({})]}, "tool_calls")

        async def archive(result):
            archived.append(result.structured_output)

        output = OutputType(name="stock", description="库存", schema=Stock)
        business = react_limited(replace(application, output_types=(output,),
                                         bind=lambda run: RunHooks(after_result=archive)))
        with with_model(respond, business=business) as client:
            payload = {"input": "counts", "output_type": "stock"}
            first = client.post("/api/runs", json=payload).json()
            session = first["session_id"]
            success = wait_run(client, first["run_id"])
            self.assertEqual(success["structured_output"], {"available": 1})
            available = -1
            second = client.post("/api/runs", json={**payload, "session_id": session}).json()
            failure = wait_run(client, second["run_id"])
            history = client.get(f"/api/sessions/{session}").json()
        self.assertEqual(failure["status"], "failed")
        self.assertIsNone(failure["structured_output"])
        self.assertIn("available: Input should be greater than or equal to 0", text(requests[-1]["messages"]))
        self.assertEqual(archived, [{"available": 1}])
        self.assertEqual(history["context_head_run_id"], first["run_id"])
        self.assertIsNone(history["runs"][-1]["structured_output"])

    def test_valid_dynamic_default_is_delivered(self):
        requests, archived = [], []

        def respond(request):
            requests.append(json.loads(request.content))
            return model_stream({"role": "assistant", "tool_calls": [
                structured_call({"total": 5})]}, "tool_calls")

        async def archive(result):
            archived.append(result.structured_output)

        business = replace(application, output_types=(DYNAMIC_TOTALS,),
                           bind=lambda run: RunHooks(after_result=archive))
        with with_model(respond, business=business) as client:
            ids = client.post("/api/runs", json={"input": "counts", "output_type": "dynamic_totals"}).json()
            run = wait_run(client, ids["run_id"])
        self.assertEqual(run["status"], "completed")
        self.assertEqual(run["structured_output"], {"total": 5, "available": 4})
        self.assertEqual(archived, [{"total": 5, "available": 4}])
        self.assertEqual(len(requests), 1)

    def test_invalid_dynamic_default_is_rejected_and_corrected(self):
        requests, archived = [], []
        raw = [{"total": 0}, {"total": 2}]

        def respond(request):
            requests.append(json.loads(request.content))
            return model_stream({"role": "assistant", "tool_calls": [
                structured_call(raw[len(requests) - 1])]}, "tool_calls")

        async def archive(result):
            archived.append(result.structured_output)

        business = replace(application, output_types=(DYNAMIC_TOTALS,),
                           bind=lambda run: RunHooks(after_result=archive))
        with with_model(respond, business=business) as client:
            ids = client.post("/api/runs", json={"input": "counts", "output_type": "dynamic_totals"}).json()
            run = wait_run(client, ids["run_id"])
        self.assertEqual(run["status"], "completed")
        self.assertEqual(run["structured_output"], {"total": 2, "available": 1})
        self.assertEqual(archived, [{"total": 2, "available": 1}])
        self.assertEqual(len(requests), 2)
        self.assertIn("available: Input should be greater than or equal to 0",
                      text(requests[1]["messages"]))

    def test_dynamic_default_wrong_type_is_rejected_until_the_limit(self):
        requests = []

        def respond(request):
            requests.append(json.loads(request.content))
            return model_stream({"role": "assistant", "tool_calls": [
                structured_call({"total": 2})]}, "tool_calls")

        class WrongTypeDefault(DynamicTotals):
            available: int = Field(default_factory=lambda data: str(data["total"]))

        wrong = OutputType(name="wrong_totals", description="错误默认值", schema=WrongTypeDefault)
        business = react_limited(replace(application, output_types=(wrong,)))
        with with_model(respond, business=business) as client:
            ids = client.post("/api/runs", json={"input": "counts", "output_type": "wrong_totals"}).json()
            run = wait_run(client, ids["run_id"])
        self.assertEqual(run["status"], "failed")
        self.assertIsNone(run["structured_output"])
        self.assertGreaterEqual(len(requests), 2)
        self.assertIn("int", text(requests[1]["messages"]))
