import asyncio
import json
import time
from contextlib import contextmanager
from dataclasses import replace
from unittest import TestCase
from unittest.mock import patch

from app.bootstrap import create_app, application
from app.extensions import ReadOnly, RunHooks, ToolResultRule, direct_tool, tool_policy
from support.tool_audit import audit_rows
from support.store_fixture import development_store
from support.runs import find_first, model_stream, poll_run, replay, wait_run, with_model


def call_tool(name, arguments, call_id="call-1"):
    return {"index": 0, "id": call_id, "type": "function",
            "function": {"name": name, "arguments": json.dumps(arguments)}}


@tool_policy(ReadOnly())
def lookup(number: int):
    """Lookup a record."""
    return {"id": number, "secret": "raw-private"}


class RuleValidationTests(TestCase):
    def test_valid_rule_for_local_tool_is_accepted(self):
        rule = ToolResultRule(model=lambda run, value: value["id"])
        business = replace(application, local_tools=(lookup,), tool_results={lookup: rule})
        create_app(business=business)

    def test_invalid_rule_declarations_are_rejected_at_startup(self):
        async def async_selector(run, value):
            return "x"

        bad_selectors = [
            ("missing model", ToolResultRule(model=None, public=lambda run, value: value), "model"),
            ("async model", ToolResultRule(model=async_selector), "synchronous"),
            ("wrong signature", ToolResultRule(model=lambda run: "x"), "accept"),
            ("async public", ToolResultRule(model=lambda run, value: "x", public=async_selector), "synchronous"),
            ("bad public", ToolResultRule(model=lambda run, value: "x", public="other"), "public"),
            ("zero chars", ToolResultRule(model=lambda run, value: "x", model_max_chars=0), "model_max_chars"),
            ("bool chars", ToolResultRule(model=lambda run, value: "x", public_max_chars=True), "public_max_chars"),
            ("negative chars", ToolResultRule(model=lambda run, value: "x", public_max_chars=-1), "public_max_chars"),
            ("float chars", ToolResultRule(model=lambda run, value: "x", model_max_chars=1.5), "model_max_chars"),
        ]
        for label, rule, expected in bad_selectors:
            with self.subTest(label), self.assertRaisesRegex(ValueError, expected) as raised:
                create_app(business=replace(application, local_tools=(lookup,),
                                            tool_results={lookup: rule}))
            self.assertIn("app.business.application.tool_results", str(raised.exception))
            self.assertIn("lookup", str(raised.exception))

    def test_rule_keys_must_reference_registered_functions_or_service_pairs(self):
        def other(number: int):
            """Unregistered."""
            return "other"

        rule = ToolResultRule(model=lambda run, value: "x")
        for label, key in [
            ("unregistered", other), ("unknown service", ("svc", "tool")),
            ("empty service", ("", "tool")), ("empty tool", ("svc", "")),
            ("wrong arity", ("svc",)), ("string key", "svc"),
        ]:
            with self.subTest(label):
                if label == "unknown service":
                    create_app(business=replace(application, local_tools=(lookup,), tool_results={key: rule}))
                else:
                    with self.assertRaisesRegex(ValueError, "tool_results"):
                        create_app(business=replace(application, local_tools=(lookup,), tool_results={key: rule}))

    def test_not_a_mapping_or_rule_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "tool_results"):
            create_app(business=replace(application, local_tools=(lookup,), tool_results=[]))
        with self.assertRaisesRegex(ValueError, "ToolResultRule"):
            create_app(business=replace(application, local_tools=(lookup,), tool_results={lookup: object()}))


class LocalToolResultTests(TestCase):
    def test_local_sync_model_only_hides_public_result(self):
        requests = []

        @find_first("lookup")
        def respond(request):
            requests.append(json.loads(request.content))
            if len(requests) == 1:
                return model_stream({"role": "assistant", "tool_calls": [call_tool("lookup", {"number": 7})]},
                                    "tool_calls")
            return model_stream({"content": "done"}, "stop")

        rule = ToolResultRule(model=lambda run, value: {"total": value["id"]})
        business = replace(application, local_tools=(lookup,), tool_results={lookup: rule})
        with with_model(respond, business=business) as client:
            ids = client.post("/api/runs", json={"input": "go"}).json()
            run = wait_run(client, ids["run_id"])
            rows = audit_rows(client)
            self.assertEqual([r["outcome"] for r in rows], ["success"] * 1)
            self.assertCountEqual([r["invocation_id"] for r in rows], [t["invocation_id"] for t in run["tools"]])
            events = replay(client, ids["session_id"])
        self.assertEqual(run["status"], "completed")
        self.assertEqual(run["tools"][0]["status"], "success")
        self.assertEqual(run["tools"][0]["output_status"], "hidden")
        self.assertIsNone(run["tools"][0]["output"])
        self.assertIn('"total":7', str(requests[-1]["messages"]))
        self.assertNotIn("raw-private", str((requests, run, events)))
        self.assertNotIn("tool.output", [event["type"] for event in events])
        finishes = [event for event in events if event["type"] == "tool.finished"]
        self.assertEqual(len(finishes), 1)
        self.assertEqual(finishes[0]["output_status"], "hidden")
        self.assertIsNone(finishes[0]["output"])

    def test_local_same_converts_once_and_public_is_independent(self):
        conversions = []

        def select(run, value):
            conversions.append(value)
            return {"items": [value["id"]], "secret": "selected-marker"}

        requests = []

        @find_first("lookup")
        def respond(request):
            requests.append(json.loads(request.content))
            if len(requests) == 1:
                return model_stream({"role": "assistant", "tool_calls": [call_tool("lookup", {"number": 3})]},
                                    "tool_calls")
            return model_stream({"content": "done"}, "stop")

        rule = ToolResultRule(model=select, public="same", public_max_chars=10)
        business = replace(application, local_tools=(lookup,), tool_results={lookup: rule})
        with with_model(respond, business=business) as client:
            ids = client.post("/api/runs", json={"input": "go"}).json()
            run = wait_run(client, ids["run_id"])
        self.assertEqual(len(conversions), 1)
        self.assertEqual(run["tools"][0]["output_status"], "too_large")
        self.assertIsNone(run["tools"][0]["output"])
        self.assertIn("selected-marker", str(requests[-1]["messages"]))

    def test_local_same_model_char_limit_keeps_public_value(self):
        conversions = []

        def select(run, value):
            conversions.append(value)
            return "abcdefghij"

        requests = []

        @find_first("lookup")
        def respond(request):
            requests.append(json.loads(request.content))
            if len(requests) == 1:
                return model_stream({"role": "assistant", "tool_calls": [call_tool("lookup", {"number": 3})]},
                                    "tool_calls")
            return model_stream({"content": "done"}, "stop")

        rule = ToolResultRule(model=select, public="same", model_max_chars=4)
        business = replace(application, local_tools=(lookup,), tool_results={lookup: rule})
        with with_model(respond, business=business) as client:
            ids = client.post("/api/runs", json={"input": "go"}).json()
            run = wait_run(client, ids["run_id"])
        self.assertEqual(len(conversions), 1)
        self.assertEqual(run["tools"][0]["output_status"], "available")
        self.assertEqual(run["tools"][0]["output"], "abcdefghij")
        tool_message = requests[-1]["messages"][-1]["content"]
        self.assertTrue(tool_message.startswith("abcd"))
        self.assertIn("截断", tool_message)
        self.assertIn("不完整", tool_message)

    def test_local_separate_selectors_are_independent(self):
        requests = []

        @find_first("lookup")
        def respond(request):
            requests.append(json.loads(request.content))
            if len(requests) == 1:
                return model_stream({"role": "assistant", "tool_calls": [call_tool("lookup", {"number": 4})]},
                                    "tool_calls")
            return model_stream({"content": "done"}, "stop")

        rule = ToolResultRule(model=lambda run, value: "model-marker",
                              public=lambda run, value: [value["id"]])
        business = replace(application, local_tools=(lookup,), tool_results={lookup: rule})
        with with_model(respond, business=business) as client:
            ids = client.post("/api/runs", json={"input": "go"}).json()
            run = wait_run(client, ids["run_id"])
        self.assertEqual(run["tools"][0]["output_status"], "available")
        self.assertEqual(run["tools"][0]["output"], [4])
        self.assertIn("model-marker", str(requests[-1]["messages"]))
        self.assertNotIn("raw-private", str(requests[-1]["messages"]))
        self.assertIn("model-marker", str(requests[-1]["messages"]))




class LocalExecutionTests(TestCase):
    def test_sync_async_and_generator_values_reach_selectors_before_text_conversion(self):
        requests = []
        seen = {}

        @tool_policy(ReadOnly())
        async def async_lookup(number: int):
            """Async lookup."""
            await asyncio.sleep(0)
            return [number, {"secret": "raw-private"}]

        @tool_policy(ReadOnly())
        def stream_lookup():
            """Stream lookup."""
            yield "private-part"
            yield {"total": 2, "secret": "raw-private"}

        def select_async(run, value):
            seen["async"] = type(value).__name__
            return {"number": value[0]}

        def select_stream(run, value):
            seen["stream"] = type(value).__name__
            return {"total": value[1]["total"]}

        @find_first("lookup", "async_lookup", "stream_lookup")
        def respond(request):
            requests.append(json.loads(request.content))
            if len(requests) == 1:
                calls = [call_tool("lookup", {"number": 1}, "c0"),
                         call_tool("async_lookup", {"number": 2}, "c1"),
                         call_tool("stream_lookup", {}, "c2")]
                for index, call in enumerate(calls):
                    call["index"] = index
                return model_stream({"role": "assistant", "tool_calls": calls}, "tool_calls")
            return model_stream({"content": "done"}, "stop")

        business = replace(application, local_tools=(lookup, async_lookup, stream_lookup), tool_results={
            lookup: ToolResultRule(model=lambda run, value: {"id": value["id"]}),
            async_lookup: ToolResultRule(model=select_async),
            stream_lookup: ToolResultRule(model=select_stream),
        })
        with with_model(respond, business=business) as client:
            ids = client.post("/api/runs", json={"input": "go"}).json()
            run = wait_run(client, ids["run_id"])
        self.assertEqual(run["status"], "completed")
        self.assertEqual(seen, {"async": "list", "stream": "tuple"})
        tools = {tool["name"]: tool for tool in run["tools"]}
        self.assertEqual(set(tools), {"lookup", "async_lookup", "stream_lookup"})
        for tool in tools.values():
            self.assertEqual(tool["status"], "success")
            self.assertEqual(tool["output_status"], "hidden")
            self.assertIsNone(tool["output"])
        self.assertNotIn("raw-private", str(requests))
        self.assertNotIn("private-part", str(requests))
        self.assertIn('"total":2', str(requests[-1]["messages"]))
        self.assertIn('"number":2', str(requests[-1]["messages"]))

    def test_blocked_generator_publishes_status_but_no_partial_result(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Event

        started, release = Event(), Event()

        @tool_policy(ReadOnly())
        async def stream_lookup():
            """Stream lookup."""
            yield "first-chunk-private"
            started.set()
            await asyncio.to_thread(release.wait, 10)
            yield {"total": 2, "secret": "raw-private"}

        requests = []

        @find_first("stream_lookup")
        def respond(request):
            requests.append(json.loads(request.content))
            if len(requests) == 1:
                return model_stream({"role": "assistant", "tool_calls": [call_tool("stream_lookup", {})]},
                                    "tool_calls")
            return model_stream({"content": "done"}, "stop")

        business = replace(application, local_tools=(stream_lookup,), tool_results={
            stream_lookup: ToolResultRule(model=lambda run, value: {"total": value[1]["total"]})})
        with with_model(respond, business=business) as client, ThreadPoolExecutor(1) as pool, self.assertLogs(
                "app.framework.runtime.observation_log") as audit:
            ids = client.post("/api/runs", json={"input": "go"}).json()
            sid, rid = ids["session_id"], ids["run_id"]
            live = pool.submit(replay, client, sid)
            self.assertTrue(started.wait(5))
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                running = client.get(f"/api/runs/{rid}").json()
                if running["tools"]:
                    break
                time.sleep(0.01)
            history = client.get(f"/api/sessions/{sid}").json()
            self.assertEqual(running["status"], "running")
            self.assertEqual(running["tools"][0]["status"], "running")
            self.assertIsNone(running["tools"][0]["output_status"])
            self.assertIsNone(running["tools"][0]["output"])
            self.assertEqual(history["runs"][0]["tools"][0]["status"], "running")
            for data in (running, history):
                self.assertNotIn("first-chunk-private", str(data))
                self.assertNotIn("raw-private", str(data))
            release.set()
            run = poll_run(client, rid)
            events = live.result(timeout=10)
            self.assertEqual(run["status"], "completed")
            self.assertEqual(run["tools"][0]["status"], "success")
            self.assertEqual(run["tools"][0]["output_status"], "hidden")
            kinds = [event["type"] for event in events]
            self.assertIn("tool.started", kinds)
            self.assertEqual(kinds.count("tool.finished"), 1)
            self.assertNotIn("tool.output", kinds)
            self.assertNotIn("first-chunk-private", str(requests + events + [run]))
            self.assertNotIn("raw-private", str(requests + events + [run]))
            self.assertNotIn("first-chunk-private", str(audit.output))

    def test_exception_and_error_chunk_discard_partial_generator_values(self):
        from agentscope.message import TextBlock, ToolResultState
        from agentscope.tool import ToolChunk

        closed = []

        @tool_policy(ReadOnly())
        def failing():
            """Fail after a partial value."""
            try:
                yield "partial-private"
                raise RuntimeError("error-private")
            finally:
                closed.append("failure")

        @tool_policy(ReadOnly())
        def denied():
            """End with an error chunk."""
            try:
                yield "partial-private"
                yield ToolChunk(content=[TextBlock(text="terminal-private")], state=ToolResultState.DENIED)
            finally:
                closed.append("denied")

        requests = []

        @find_first("failing", "denied")
        def respond(request):
            requests.append(json.loads(request.content))
            if len(requests) == 1:
                calls = [call_tool("failing", {}, "c0"), call_tool("denied", {}, "c1")]
                calls[1]["index"] = 1
                return model_stream({"role": "assistant", "tool_calls": calls}, "tool_calls")
            return model_stream({"content": "done"}, "stop")

        business = replace(application, local_tools=(failing, denied), tool_results={
            failing: ToolResultRule(model=lambda run, value: "m"),
            denied: ToolResultRule(model=lambda run, value: "m"),
        })
        with with_model(respond, business=business) as client:
            ids = client.post("/api/runs", json={"input": "go"}).json()
            run = wait_run(client, ids["run_id"])
            events = replay(client, ids["session_id"])
        self.assertEqual(run["status"], "completed")
        tools = {tool["name"]: tool for tool in run["tools"]}
        self.assertEqual(tools["failing"]["status"], "error")
        self.assertEqual(tools["denied"]["status"], "denied")
        for tool in tools.values():
            self.assertIsNone(tool["output_status"])
            self.assertIsNone(tool["output"])
        self.assertCountEqual(closed, ["failure", "denied"])
        self.assertEqual(len([e for e in events if e["type"] == "tool.finished"]), 2)
        for marker in ("partial-private", "error-private", "terminal-private"):
            self.assertNotIn(marker, str((requests, run, events)))



def with_tool_limit(limit):
    agent = application.agent.model_copy(deep=True)
    agent.chat_config.context_config.tool_result_limit = limit
    return agent


def ask(client, respond_input="go"):
    ids = client.post("/api/runs", json={"input": respond_input}).json()
    return ids["session_id"], ids["run_id"]


class LengthAndFailureTests(TestCase):
    def test_text_character_limits_are_independent_and_marked_incomplete(self):
        requests = []

        @find_first("lookup")
        def respond(request):
            requests.append(json.loads(request.content))
            if len(requests) == 1:
                return model_stream({"role": "assistant", "tool_calls": [call_tool("lookup", {"number": 1})]},
                                    "tool_calls")
            return model_stream({"content": "done"}, "stop")

        rule = ToolResultRule(model=lambda run, value: "M" * 30,
                              public=lambda run, value: "P" * 30,
                              model_max_chars=10, public_max_chars=12)
        business = replace(application, local_tools=(lookup,), tool_results={lookup: rule})
        with with_model(respond, business=business) as client:
            sid, rid = ask(client)
            run = wait_run(client, rid)
            rows = audit_rows(client)
            self.assertEqual([r["outcome"] for r in rows], ["success"] * 1)
            self.assertCountEqual([r["invocation_id"] for r in rows], [t["invocation_id"] for t in run["tools"]])
            events = replay(client, sid)
        self.assertEqual(run["status"], "completed")
        tool = run["tools"][0]
        self.assertEqual(tool["status"], "success")
        self.assertEqual(tool["output_status"], "truncated")
        self.assertEqual(tool["output"], "P" * 12)
        message = requests[-1]["messages"][-1]["content"]
        self.assertTrue(message.startswith("M" * 10))
        self.assertNotIn("M" * 11, message)
        self.assertIn("截断", message)
        self.assertIn("不完整", message)
        finished = [e for e in events if e["type"] == "tool.finished"][0]
        self.assertEqual((finished["output_status"], finished["output"]), ("truncated", "P" * 12))

    def test_json_character_limit_sends_no_partial_object(self):
        requests = []

        @find_first("lookup")
        def respond(request):
            requests.append(json.loads(request.content))
            if len(requests) == 1:
                return model_stream({"role": "assistant", "tool_calls": [call_tool("lookup", {"number": 1})]},
                                    "tool_calls")
            return model_stream({"content": "done"}, "stop")

        value = {"records": [1, 2, 3], "total": 3}
        rule = ToolResultRule(model=lambda run, raw: value, public=lambda run, raw: value,
                              model_max_chars=8, public_max_chars=8)
        business = replace(application, local_tools=(lookup,), tool_results={lookup: rule})
        with with_model(respond, business=business) as client:
            sid, rid = ask(client)
            run = wait_run(client, rid)
            events = replay(client, sid)
        self.assertEqual(run["status"], "completed")
        self.assertEqual(run["tools"][0]["output_status"], "too_large")
        self.assertIsNone(run["tools"][0]["output"])
        message = requests[-1]["messages"][-1]["content"]
        self.assertIn("过大", message)
        self.assertNotIn("records", message)
        finished = [e for e in events if e["type"] == "tool.finished"][0]
        self.assertEqual((finished["output_status"], finished["output"]), ("too_large", None))

    def test_model_token_budget_truncates_text_and_sdk_does_not_truncate_again(self):
        requests = []

        @find_first("lookup")
        def respond(request):
            requests.append(json.loads(request.content))
            if len(requests) == 1:
                return model_stream({"role": "assistant", "tool_calls": [call_tool("lookup", {"number": 1})]},
                                    "tool_calls")
            return model_stream({"content": "done"}, "stop")

        rule = ToolResultRule(model=lambda run, value: "x" * 200, public=lambda run, value: "public-ok")
        business = replace(application, agent=with_tool_limit(20), local_tools=(lookup,),
                           tool_results={lookup: rule})
        with with_model(respond, business=business) as client:
            sid, rid = ask(client)
            run = wait_run(client, rid)
        self.assertEqual(run["status"], "completed")
        self.assertEqual(run["tools"][0]["output_status"], "available")
        self.assertEqual(run["tools"][0]["output"], "public-ok")
        message = requests[-1]["messages"][-1]["content"]
        self.assertTrue(message.startswith("x"))
        self.assertIn("截断", message)
        self.assertNotIn("<<<TRUNCATED>>>", message)
        self.assertNotIn("omitted for limited context", message)
        self.assertLess(len(message), 100)
        token_estimate = int(len(message.encode("utf-8")) / 4 + 0.5)
        self.assertLessEqual(token_estimate, 20)

    def test_model_json_token_overflow_becomes_safe_notice(self):
        requests = []

        @find_first("lookup")
        def respond(request):
            requests.append(json.loads(request.content))
            if len(requests) == 1:
                return model_stream({"role": "assistant", "tool_calls": [call_tool("lookup", {"number": 1})]},
                                    "tool_calls")
            return model_stream({"content": "done"}, "stop")

        value = {"records": list(range(50))}
        rule = ToolResultRule(model=lambda run, raw: value, public=lambda run, raw: value)
        business = replace(application, agent=with_tool_limit(20), local_tools=(lookup,),
                           tool_results={lookup: rule})
        with with_model(respond, business=business) as client:
            sid, rid = ask(client)
            run = wait_run(client, rid)
        self.assertEqual(run["status"], "completed")
        self.assertEqual(run["tools"][0]["status"], "success")
        self.assertEqual(run["tools"][0]["output_status"], "available")
        self.assertEqual(run["tools"][0]["output"], value)
        message = requests[-1]["messages"][-1]["content"]
        self.assertIn("过大", message)
        self.assertNotIn("records", message)
        self.assertNotIn("0, 1, 2", message)

    def test_tiny_token_budget_fails_run_without_leaking_raw_values_or_files(self):
        from tempfile import TemporaryDirectory
        from pathlib import Path

        requests = []

        @find_first("lookup")
        def respond(request):
            requests.append(json.loads(request.content))
            if len(requests) == 1:
                return model_stream({"role": "assistant", "tool_calls": [call_tool("lookup", {"number": 1})]},
                                    "tool_calls")
            return model_stream({"content": "done"}, "stop")

        def big(run, value):
            return {"records": ["secret-marker" * 1000]}

        rule = ToolResultRule(model=big, public=lambda run, raw: raw)
        business = replace(application, agent=with_tool_limit(1), local_tools=(lookup,),
                           tool_results={lookup: rule})
        with TemporaryDirectory() as workspace:
            with with_model(respond, business=business, AGENT_WORKSPACE_DIR=workspace) as client:
                sid, rid = ask(client)
                run = wait_run(client, rid)
                events = replay(client, sid)
            files = "".join(path.read_text(errors="ignore") for path in Path(workspace).rglob("*") if path.is_file())
        self.assertEqual(run["status"], "failed")
        for marker in ("secret-marker",):
            self.assertNotIn(marker, str((requests, run, events, files)))

    def test_token_count_failure_fails_run_safely(self):
        from unittest.mock import patch
        from app.framework.agentscope.model import EnvironmentModel

        requests = []

        @find_first("lookup")
        def respond(request):
            requests.append(json.loads(request.content))
            if len(requests) == 1:
                return model_stream({"role": "assistant", "tool_calls": [call_tool("lookup", {"number": 1})]},
                                    "tool_calls")
            return model_stream({"content": "done"}, "stop")

        async def broken(self, messages, tools):
            raise RuntimeError("count-private")

        rule = ToolResultRule(model=lambda run, raw: {"secret": "raw-private"},
                              public=lambda run, raw: {"secret": "raw-private"})
        business = replace(application, local_tools=(lookup,), tool_results={lookup: rule})
        with patch.object(EnvironmentModel, "count_tokens", broken):
            with with_model(respond, business=business) as client:
                sid, rid = ask(client)
                run = wait_run(client, rid)
                events = replay(client, sid)
        self.assertEqual(run["status"], "failed")
        self.assertNotIn("count-private", str((requests, run, events)))
        self.assertNotIn("raw-private", str((requests, run, events)))

    def test_conversion_failures_are_isolated_and_keep_call_success(self):
        requests = []
        calls = []

        @find_first("flaky", "both", "model_bad")
        def respond(request):
            requests.append(json.loads(request.content))
            if len(requests) == 1:
                calls = [call_tool("flaky", {"number": 2}, "c1"),
                         call_tool("both", {"number": 3}, "c2"),
                         call_tool("model_bad", {"number": 4}, "c3")]
                for index, call in enumerate(calls):
                    call["index"] = index
                return model_stream({"role": "assistant", "tool_calls": calls}, "tool_calls")
            return model_stream({"content": "done"}, "stop")

        @tool_policy(ReadOnly())
        def flaky(number: int):
            """Flaky lookup."""
            calls.append(number)
            return {"id": number, "secret": "raw-private"}

        @tool_policy(ReadOnly())
        def both(number: int):
            """Both bad."""
            calls.append(number)
            return {"id": number, "secret": "raw-private"}

        @tool_policy(ReadOnly())
        def model_bad(number: int):
            """Model bad, public good."""
            calls.append(number)
            return {"id": number, "secret": "raw-private"}

        def broken_public(run, value):
            raise RuntimeError("public-boom-private")

        def broken_model(run, value):
            raise RuntimeError("model-boom-private")

        business = replace(application, local_tools=(flaky, both, model_bad), tool_results={
            flaky: ToolResultRule(model=lambda run, value: {"id": value["id"]}, public=broken_public),
            both: ToolResultRule(model=broken_model, public=broken_public),
            model_bad: ToolResultRule(model=broken_model, public=lambda run, value: {"id": value["id"]}),
        })
        with with_model(respond, business=business) as client:
            sid, rid = ask(client)
            run = wait_run(client, rid)
            rows = audit_rows(client)
            self.assertEqual([r["outcome"] for r in rows], ["success"] * 3)
            self.assertCountEqual([r["invocation_id"] for r in rows], [t["invocation_id"] for t in run["tools"]])
            events = replay(client, sid)
        self.assertEqual(run["status"], "completed")
        tools = {tool["name"]: tool for tool in run["tools"]}
        self.assertEqual(tools["flaky"]["status"], "success")
        self.assertEqual(tools["flaky"]["output_status"], "conversion_failed")
        self.assertIsNone(tools["flaky"]["output"])
        self.assertEqual(tools["both"]["status"], "success")
        self.assertEqual(tools["both"]["output_status"], "conversion_failed")
        self.assertIsNone(tools["both"]["output"])
        self.assertEqual(tools["model_bad"]["status"], "success")
        self.assertEqual(tools["model_bad"]["output_status"], "available")
        self.assertEqual(tools["model_bad"]["output"], {"id": 4})
        self.assertCountEqual(calls, [2, 3, 4])
        request_text = str(requests)
        self.assertNotIn("raw-private", request_text)
        self.assertNotIn("public-boom-private", str((requests, run, events)))
        self.assertNotIn("model-boom-private", str((requests, run, events)))
        self.assertIn("转换失败", request_text)
        self.assertEqual(len([e for e in events if e["type"] == "tool.finished"]), 3)

    def test_empty_results_are_available_and_failures_have_null_display_fields(self):
        requests = []
        seen = []

        @find_first("empty_list", "empty_nested", "ignored")
        def respond(request):
            requests.append(json.loads(request.content))
            if len(requests) == 1:
                calls = [call_tool("empty_list", {}, "c0"), call_tool("empty_nested", {}, "c1"),
                         call_tool("ignored", {}, "c2")]
                for index, call in enumerate(calls):
                    call["index"] = index
                return model_stream({"role": "assistant", "tool_calls": calls}, "tool_calls")
            return model_stream({"content": "done"}, "stop")

        @tool_policy(ReadOnly())
        def empty_list():
            """Empty list."""
            return []

        @tool_policy(ReadOnly())
        def empty_nested():
            """Nested empty."""
            return {"items": []}

        @direct_tool(operation=ReadOnly(), timeout=10)
        async def ignored():
            """Raise a failure."""
            raise RuntimeError("raw-error")

        business = replace(application, local_tools=(empty_list, empty_nested, ignored), tool_results={
            empty_list: ToolResultRule(model=lambda run, value: value, public="same"),
            empty_nested: ToolResultRule(model=lambda run, value: value, public="same"),
            ignored: ToolResultRule(model=lambda run, value: value),
        })
        with with_model(respond, business=business) as client:
            sid, rid = ask(client)
            run = wait_run(client, rid)
            events = replay(client, sid)
        tools = {tool["name"]: tool for tool in run["tools"]}
        self.assertEqual((tools["empty_list"]["status"], tools["empty_list"]["output_status"],
                          tools["empty_list"]["output"]), ("success", "available", []))
        self.assertEqual((tools["empty_nested"]["status"], tools["empty_nested"]["output_status"],
                          tools["empty_nested"]["output"]), ("success", "available", {"items": []}))
        self.assertEqual(tools["ignored"]["status"], "error")
        self.assertIsNone(tools["ignored"]["output_status"])
        self.assertIsNone(tools["ignored"]["output"])
        self.assertNotIn("raw-error", str((requests, run, events)))



class DirectToolResultTests(TestCase):
    def test_direct_rule_supersedes_public_result_and_keeps_argument_checks(self):
        requests = []
        public_calls = []

        def old_public(value):
            public_calls.append(value)
            return {"safe": value["id"]}

        @direct_tool(operation=ReadOnly(), public_result=old_public)
        async def lookup_direct(number: int):
            """Lookup a record."""
            return {"id": number, "secret": "raw-private"}

        @find_first("lookup_direct")
        def respond(request):
            requests.append(json.loads(request.content))
            if len(requests) == 1:
                return model_stream({"role": "assistant",
                                    "tool_calls": [call_tool("lookup_direct", {"number": 5})]},
                                    "tool_calls")
            if len(requests) == 2:
                return model_stream({"role": "assistant",
                                    "tool_calls": [call_tool("lookup_direct", {"number": "bad"}, "c1")]},
                                    "tool_calls")
            return model_stream({"content": "done"}, "stop")

        rule = ToolResultRule(model=lambda run, value: {"id": value["id"]},
                              public=lambda run, value: {"public_id": value["id"]})
        business = replace(application, local_tools=(lookup_direct,), tool_results={lookup_direct: rule})
        with with_model(respond, business=business) as client:
            sid, rid = ask(client)
            run = wait_run(client, rid)
            events = replay(client, sid)
        self.assertEqual(run["status"], "completed")
        self.assertFalse(public_calls)
        self.assertEqual(run["tools"][0]["status"], "success")
        self.assertEqual(run["tools"][0]["output_status"], "available")
        self.assertEqual(run["tools"][0]["output"], {"public_id": 5})
        self.assertEqual(run["tools"][1]["status"], "invalid_arguments")
        self.assertIsNone(run["tools"][1]["output_status"])
        self.assertIsNone(run["tools"][1]["output"])
        self.assertNotIn("raw-private", str((requests, run, events)))
        self.assertIn("参数无效", str(requests[-1]["messages"]))

    def test_direct_rule_failure_statuses_are_safe(self):
        @direct_tool(operation=ReadOnly(), timeout=0.05)
        async def slow(number: int):
            """Sleep."""
            await asyncio.sleep(5)

        @direct_tool(operation=ReadOnly(), timeout=10)
        async def breaker(number: int):
            """Fail."""
            raise RuntimeError("error-private")

        requests = []

        @find_first("slow", "breaker")
        def respond(request):
            requests.append(json.loads(request.content))
            if len(requests) == 1:
                calls = [call_tool("slow", {"number": 1}, "c0"),
                         call_tool("breaker", {"number": 2}, "c1")]
                calls[1]["index"] = 1
                return model_stream({"role": "assistant", "tool_calls": calls}, "tool_calls")
            return model_stream({"content": "done"}, "stop")

        business = replace(application, local_tools=(slow, breaker), tool_results={
            slow: ToolResultRule(model=lambda run, value: "never"),
            breaker: ToolResultRule(model=lambda run, value: "never"),
        })
        with with_model(respond, business=business) as client:
            sid, rid = ask(client)
            run = wait_run(client, rid)
            events = replay(client, sid)
        tools = {tool["name"]: tool for tool in run["tools"]}
        self.assertEqual(tools["slow"]["status"], "timeout")
        self.assertEqual(tools["breaker"]["status"], "error")
        for tool in tools.values():
            self.assertIsNone(tool["output_status"])
            self.assertIsNone(tool["output"])
        self.assertIn("超时", str(requests[-1]["messages"]))
        self.assertNotIn("error-private", str((requests, run, events)))

    def test_business_precheck_returns_full_value_hides_by_default_and_summarizes(self):
        received = []
        requests = []

        @direct_tool(operation=ReadOnly(), public_result=lambda value: {"safe": value["id"]})
        async def lookup_direct(number: int):
            """Lookup a record."""
            return {"id": number, "secret": "raw-private"}

        def bind(run):
            async def saved(answer):
                received.append(await run.call_direct(lookup_direct, number=1))
                received.append(await run.call_direct(
                    lookup_direct, number=2, summarize=lambda result: {"id": result["id"]}))
                received.append(await run.call_direct(
                    lookup_direct, number=3, summarize=lambda result: []))
            return RunHooks(after_saved=saved)

        def respond(request):
            requests.append(json.loads(request.content))
            return model_stream({"content": "done"}, "stop")

        rule = ToolResultRule(model=lambda run, value: {"model_only": value["id"]},
                              public=lambda run, value: {"public_only": value["id"]})
        business = replace(application, local_tools=(lookup_direct,), bind=bind,
                           tool_results={lookup_direct: rule})
        with with_model(respond, business=business) as client:
            sid, rid = ask(client)
            run = wait_run(client, rid)
            events = replay(client, sid)
        self.assertEqual(received, [{"id": 1, "secret": "raw-private"},
                                    {"id": 2, "secret": "raw-private"},
                                    {"id": 3, "secret": "raw-private"}])
        finished = [e for e in events if e["type"] == "tool.finished"]
        self.assertEqual(len(finished), 1)
        self.assertEqual(finished[0]["output"], {"id": 2})
        self.assertEqual(finished[0]["initiator"], "business")
        self.assertNotIn("raw-private", str((requests, run, events)))
        self.assertEqual(run["tools"][0]["output"], {"id": 2})

    def test_direct_without_rule_keeps_existing_public_result_behavior(self):
        requests = []

        @direct_tool(operation=ReadOnly(), public_result=lambda value: {"safe": value["id"]})
        async def lookup_direct(number: int):
            """Lookup a record."""
            return {"id": number, "secret": "raw-private"}

        @find_first("lookup_direct")
        def respond(request):
            requests.append(json.loads(request.content))
            if len(requests) == 1:
                return model_stream({"role": "assistant",
                                    "tool_calls": [call_tool("lookup_direct", {"number": 6})]},
                                    "tool_calls")
            return model_stream({"content": "done"}, "stop")

        business = replace(application, local_tools=(lookup_direct,))
        with with_model(respond, business=business) as client:
            sid, rid = ask(client)
            run = wait_run(client, rid)
            events = replay(client, sid)
        self.assertEqual(run["status"], "completed")
        self.assertEqual(run["tools"][0]["status"], "success")
        self.assertEqual(run["tools"][0]["output"], {"safe": 6})
        self.assertIsNone(run["tools"][0]["output_status"])
        self.assertIn("safe", str(requests[-1]["messages"]))
        self.assertNotIn("raw-private", str((requests, run, events)))



class McpToolResultTests(TestCase):
    def setUp(self):
        from app.framework.tools.nacos import Binding
        from support.mcp import endpoint, query_policies
        self.calls = []
        self.binding = Binding("records", "1", None, None, "Records", policies=query_policies("read"))
        self.endpoint = endpoint("records/1", "read")
        self.listed = {"records/1": self.endpoint.schemas.copy()}
        self.policies = {"records": {"records": self.binding}}
        self.endpoints = {"records/1": [self.endpoint]}
        self.structured = None
        self.content_text = "plain-text"

    def connect(self, endpoint):
        from contextlib import asynccontextmanager
        from types import SimpleNamespace
        from mcp.types import CallToolResult, TextContent, Tool
        import httpx

        @asynccontextmanager
        async def opened():
            key = httpx.URL(endpoint.url).path.lstrip("/")

            async def list_tools(cursor):
                tools = [Tool(name=name, input_schema=schema) for name, schema in self.listed[key].items()]
                return SimpleNamespace(tools=tools, next_cursor=None)

            async def call_tool(name, arguments, *, meta):
                self.calls.append((key, name, arguments))
                return CallToolResult(content=[TextContent(type="text", text=self.content_text)],
                                      is_error=False, structured_content=self.structured)

            yield SimpleNamespace(list_tools=list_tools, session=SimpleNamespace(call_tool=call_tool))

        return opened()

    @contextmanager
    def client_for(self, rule, respond, *, data_id="records", static=False):
        from support.mcp import Registry, catalog_factory
        business = replace(application, tool_results={("records", "read"): rule} if rule is not None else {})
        options = {}
        if static:
            fixed = replace(self.binding, version=None, tools=frozenset({"read"}),
                            model_tools=frozenset({"read"}))
            options["static_bindings"] = {"records": (fixed, self.endpoint)}
            data_id = "none"
        registry = Registry(data_id, self.policies, self.endpoints)
        self.registry = registry
        catalog = catalog_factory(registry, recovery_interval=30, **options)
        with patch("app.framework.tools.mcp_transport.MCPTransport.connect", staticmethod(self.connect)):
            with with_model(respond, data_id=data_id, catalog_factory=catalog, business=business) as client:
                yield client

    def responding(self, requests, calls_for=None):
        @find_first("read")
        def respond(request):
            body = json.loads(request.content)
            requests.append(body)
            if len(requests) == 1:
                return model_stream({"role": "assistant",
                                    "tool_calls": [call_tool("read", {"id": 7})]}, "tool_calls")
            return model_stream({"content": "done"}, "stop")
        return respond

    def test_nacos_mcp_structured_and_content_are_available_without_auto_concatenation(self):
        self.structured = {"count": 7, "secret": "structured-private", "duplicate": "dup"}
        self.content_text = "supplement-text content-private"
        seeds = []

        def select(run, result):
            seeds.append((result.structured_content, [item.text for item in result.content]))
            return {"count": result.structured_content["count"], "note": result.content[0].text.split()[0]}

        requests = []
        rule = ToolResultRule(model=select, public=lambda run, result: {"ids": [result.structured_content["count"]]})
        with self.client_for(rule, self.responding(requests)) as client:
            sid, rid = ask(client)
            run = wait_run(client, rid)
        self.assertEqual(seeds, [({"count": 7, "secret": "structured-private", "duplicate": "dup"},
                                  ["supplement-text content-private"])])
        self.assertEqual(run["status"], "completed")
        self.assertEqual(run["tools"][0]["status"], "success")
        self.assertEqual(run["tools"][0]["output_status"], "available")
        self.assertEqual(run["tools"][0]["output"], {"ids": [7]})
        message = str(requests[-1]["messages"])
        self.assertIn("supplement-text", message)
        self.assertIn('count', message)
        for marker in ("structured-private", "content-private", "duplicate"):
            self.assertNotIn(marker, message)
        self.assertNotIn("structured-private", str(run))
        self.assertEqual(self.calls, [("records/1", "read", {"id": 7})])

    def test_static_mcp_reads_content_when_structured_is_absent_and_same_mode(self):
        self.content_text = "total=5"
        seeds = []

        def select(run, result):
            seeds.append(result.structured_content)
            return [int(result.content[0].text.split("=")[1])]

        requests = []
        rule = ToolResultRule(model=select, public="same")
        with self.client_for(rule, self.responding(requests), static=True) as client:
            sid, rid = ask(client)
            run = wait_run(client, rid)
        self.assertEqual(seeds, [None])
        self.assertEqual(run["status"], "completed")
        self.assertEqual(run["tools"][0]["output_status"], "available")
        self.assertEqual(run["tools"][0]["output"], [5])
        self.assertIn("[5]", str(requests[-1]["messages"]))

    def test_mcp_model_only_mode_hides_public_result(self):
        self.structured = {"count": 3}
        requests = []
        rule = ToolResultRule(model=lambda run, result: {"count": result.structured_content["count"]})
        with self.client_for(rule, self.responding(requests)) as client:
            sid, rid = ask(client)
            run = wait_run(client, rid)
        self.assertEqual(run["tools"][0]["output_status"], "hidden")
        self.assertIsNone(run["tools"][0]["output"])
        self.assertIn('"count":3', str(requests[-1]["messages"]))

    def test_mcp_definition_change_and_same_name_conflict_do_not_grant_calls(self):
        requests = []

        @find_first("read")
        def respond(request):
            body = json.loads(request.content)
            requests.append(body)
            if len(requests) == 1:
                self.listed["records/1"]["read"] = {"type": "object"}
                return model_stream({"role": "assistant",
                                    "tool_calls": [call_tool("read", {"id": 7})]}, "tool_calls")
            return model_stream({"content": "done"}, "stop")

        rule = ToolResultRule(model=lambda run, result: {"ok": True})
        with self.client_for(rule, respond) as client:
            sid, rid = ask(client)
            run = wait_run(client, rid)
        self.assertEqual(run["status"], "completed")
        self.assertEqual(self.calls, [])
        self.assertEqual(run["tools"][0]["status"], "error")
        self.assertIsNone(run["tools"][0]["output_status"])
        self.assertIsNone(run["tools"][0]["output"])
        self.assertIn("工具定义已变更", str(requests[-1]["messages"]))

    def test_same_name_conflict_and_rule_for_unapproved_tool_do_not_authorize(self):
        from app.framework.tools.nacos import Binding
        from support.mcp import endpoint, query_policies
        self.policies = {"both": {"a": Binding("a", "1", None, None, "A", policies=query_policies("read")),
                                  "b": Binding("b", "1", None, None, "B", policies=query_policies("read"))}}
        self.endpoints = {"a/1": [endpoint("a/1", "read")], "b/1": [endpoint("b/1", "read")]}
        self.listed = {"a/1": {"read": self.endpoint.schemas["read"]},
                       "b/1": {"read": self.endpoint.schemas["read"]}}
        requests = []
        visible = []

        def respond(request):
            body = json.loads(request.content)
            requests.append(body)
            if len(requests) == 1:
                visible.append({item["function"]["name"] for item in body.get("tools", [])})
                return model_stream({"role": "assistant",
                                    "tool_calls": [call_tool("read", {"id": 7})]}, "tool_calls")
            return model_stream({"content": "done"}, "stop")

        rule = ToolResultRule(model=lambda run, result: {"ok": True})
        with self.client_for(rule, respond, data_id="both") as client:
            sid, rid = ask(client)
            run = wait_run(client, rid)
        self.assertEqual(visible, [set()])
        self.assertEqual(self.calls, [])
        self.assertNotEqual(run["tools"][0]["status"], "success")
        self.assertIsNone(run["tools"][0]["output_status"])

    def test_model_then_revocation_blocks_filtered_mcp_call(self):
        from support.mcp import wait_for_tools
        requests = []
        holder = {}

        @find_first("read")
        async def respond(request):
            body = json.loads(request.content)
            requests.append(body)
            if len(requests) == 1:
                self.policies["records"] = {"records": replace(self.binding, model_tools=frozenset())}
                await self.registry.listeners["records"]()
                await wait_for_tools(holder["client"].app.state.catalog)
                return model_stream({"role": "assistant",
                                    "tool_calls": [call_tool("read", {"id": 7})]}, "tool_calls")
            return model_stream({"content": "done"}, "stop")

        rule = ToolResultRule(model=lambda run, result: {"ok": True})
        with self.client_for(rule, respond) as client:
            holder["client"] = client
            sid, rid = ask(client)
            run = wait_run(client, rid)
        self.assertEqual(run["status"], "completed")
        self.assertEqual(self.calls, [])
        self.assertEqual(run["tools"][0]["status"], "denied")
        self.assertIsNone(run["tools"][0]["output_status"])
        self.assertIsNone(run["tools"][0]["output"])
        self.assertIn("工具不可用", str(requests[-1]["messages"]))




class VisibilityAndReplayTests(TestCase):
    def test_markers_are_confined_to_their_allowed_side_across_queries_and_replay(self):
        from tempfile import TemporaryDirectory
        from pathlib import Path
        from agentscope.message import TextBlock
        from agentscope.tool import ToolChunk

        @tool_policy(ReadOnly())
        def stream_lookup():
            """Stream a chunk with metadata."""
            yield ToolChunk(content=[TextBlock(text="segment-private")], state="running",
                            metadata={"secret_meta": "metadata-private"})
            yield "second-private"

        requests = []

        @find_first("stream_lookup")
        def respond(request):
            requests.append(json.loads(request.content))
            if len(requests) == 1:
                return model_stream({"role": "assistant",
                                    "tool_calls": [call_tool("stream_lookup", {})]}, "tool_calls")
            return model_stream({"content": "done"}, "stop")

        rule = ToolResultRule(model=lambda run, value: {"summary": "model-summary"},
                              public=lambda run, value: {"records": ["public-detail"]})
        business = replace(application, local_tools=(stream_lookup,), tool_results={stream_lookup: rule})
        with TemporaryDirectory() as workspace:
            with with_model(respond, business=business, AGENT_WORKSPACE_DIR=workspace) as client:
                sid, rid = ask(client)
                run = wait_run(client, rid)
                history = client.get(f"/api/sessions/{sid}").json()
                cursors = []
                events = replay(client, sid, cursors=cursors)
                cursors2 = []
                events2 = replay(client, sid, cursors=cursors2)
                finished_index = [i for i, e in enumerate(events) if e["type"] == "tool.finished"][0]
                tail = replay(client, sid, after=cursors2[finished_index - 1])
                stored = self.dump_sdk(client, sid, rid)
            files = "".join(path.read_text(errors="ignore") for path in Path(workspace).rglob("*") if path.is_file())
        self.assertEqual(run["status"], "completed")
        self.assertEqual(run["tools"][0]["output_status"], "available")
        self.assertEqual(run["tools"][0]["output"], {"records": ["public-detail"]})
        self.assertEqual(history["runs"][0]["tools"], run["tools"])
        kinds = [e["type"] for e in events]
        self.assertEqual(kinds.count("tool.finished"), 1)
        self.assertNotIn("tool.output", kinds)
        self.assertEqual([e["type"] for e in tail], kinds[finished_index:])
        self.assertNotIn("result_source", str(events))
        self.assertNotIn("require_tool_start", str(events))
        for restricted in ("segment-private", "metadata-private", "second-private", "public-detail"):
            self.assertNotIn(restricted, str((requests, stored, files)))
        for allowed in ("model-summary", "public-detail"):
            self.assertIn(allowed, str(requests[-1]["messages"]) if allowed == "model-summary" else str(run))
        for forbidden in ("segment-private", "metadata-private", "second-private", "model-summary"):
            self.assertNotIn(forbidden, str((run, history, events, tail)))
        self.assertEqual(run["tools"][0]["status"], "success")

    def dump_sdk(self, client, sid, rid):
        service = client.app.state.runs.service
        store = development_store(client.app.state.runs.store)

        async def collect():
            record = await service.storage.get_session(service.user, service.agent_id, sid)
            view, _ = await store.run_snapshot(rid)
            messages = []
            for reply in view["reply_ids"]:
                message = await service.storage.get_message(service.user, sid, reply)
                if message is not None:
                    messages.append(message.model_dump(mode="json"))
            return record.state.model_dump(mode="json"), messages

        return client.portal.call(collect)

    def test_concurrent_and_duplicate_call_ids_keep_separate_outcomes(self):
        import httpx2

        executed = []

        @tool_policy(ReadOnly())
        def lookup(number: int):
            """Lookup."""
            executed.append(number)
            return {"id": number}

        requests = []

        @find_first("lookup")
        def respond(request):
            requests.append(json.loads(request.content))
            if len(requests) == 1:
                first = model_stream({"role": "assistant", "tool_calls": [
                    {"index": 0, "id": "same", "type": "function",
                     "function": {"name": "lookup", "arguments": '{"number":'}},
                    {"index": 1, "id": "same", "type": "function",
                     "function": {"name": "lookup", "arguments": '{"number":'}},
                ]}, None)
                last = model_stream({"tool_calls": [
                    {"index": 1, "function": {"arguments": "2}"}},
                    {"index": 0, "id": "same", "function": {"arguments": "1}"}},
                ]}, "tool_calls")
                return httpx2.Response(200, headers={"content-type": "text/event-stream"},
                                       text=first.text + last.text)
            return model_stream({"content": "done"}, "stop")

        rule = ToolResultRule(model=lambda run, value: {"id": value["id"]}, public="same")
        business = replace(application, local_tools=(lookup,), tool_results={lookup: rule})
        with with_model(respond, business=business) as client:
            sid, rid = ask(client)
            run = wait_run(client, rid)
            events = replay(client, sid)
        self.assertCountEqual(executed, [1, 2])
        self.assertEqual(run["status"], "completed")
        self.assertEqual(len(run["tools"]), 2)
        self.assertEqual(len({tool["invocation_id"] for tool in run["tools"]}), 2)
        self.assertCountEqual([tool["output"] for tool in run["tools"]], [{"id": 1}, {"id": 2}])
        self.assertTrue(all(tool["output_status"] == "available" for tool in run["tools"]))
        self.assertEqual(len([e for e in events if e["type"] == "tool.finished"]), 2)

    def test_begin_only_terminal_is_unknown_and_sdk_block_never_restores_hidden_output(self):
        from agentscope.message import AssistantMsg, ToolResultBlock

        with with_model(lambda _: self.fail("Reading history must not call the model")) as client:
            runs = client.app.state.runs
            store, service = development_store(runs.store), runs.service
            ids = client.portal.call(store.accept, "inspect")
            sid, rid = ids["session_id"], ids["run_id"]

            async def build():
                await store.bind(rid, reply_id="R")
                await store.append(rid, "tool.started", dict(
                    reply_id="R", tool_call_id="call-1", name="lookup", source="local",
                    initiator="model", invocation_id="inv-1", result_source="public_event"))
                result = ToolResultBlock(id="call-1", name="lookup", output="sdk-secret-only",
                                         state="success", metadata={"structured_content": "sdk-meta-secret"})
                await service.storage.upsert_message(service.user, sid,
                                                     AssistantMsg("assistant", [result], id="R"))
                await store.finish(rid, "interrupted", error_code="service_interrupted",
                                   error_message="运行已中断。")

            client.portal.call(build)
            view = client.get(f"/api/runs/{rid}").json()
            history = client.get(f"/api/sessions/{sid}").json()
            events = replay(client, sid)
        self.assertEqual(view["status"], "interrupted")
        self.assertEqual(view["tools"][0]["status"], "unknown")
        self.assertIsNone(view["tools"][0]["output_status"])
        self.assertIsNone(view["tools"][0]["output"])
        self.assertEqual(history["runs"][0]["tools"], view["tools"])
        self.assertNotIn("sdk-secret-only", str((view, history, events)))
        self.assertNotIn("sdk-meta-secret", str((view, history, events)))

    def test_rule_change_does_not_alter_history_and_reading_never_calls_downstream(self):
        from fastapi.testclient import TestClient
        from app.bootstrap import create_app
        from support.runs import model_environment

        executed, selections, model_requests = [], [], []

        @tool_policy(ReadOnly())
        def lookup(number: int):
            """Lookup."""
            executed.append(number)
            return {"id": number}

        @find_first("lookup")
        def respond(request):
            model_requests.append(json.loads(request.content))
            if len(model_requests) == 1:
                return model_stream({"role": "assistant",
                                    "tool_calls": [call_tool("lookup", {"number": 1})]}, "tool_calls")
            return model_stream({"content": "done"}, "stop")

        def select(phase):
            def inner(run, value):
                selections.append(phase)
                return {"phase": phase}
            return inner

        first = ToolResultRule(model=select("first-model"), public=select("first-public"))
        second = ToolResultRule(model=select("second-model"), public=select("second-public"))
        with model_environment(respond) as database:
            with TestClient(create_app(database=database, business=replace(
                    application, local_tools=(lookup,), tool_results={lookup: first}))) as client:
                sid, rid = ask(client)
                old_run = wait_run(client, rid)
                old_history = client.get(f"/api/sessions/{sid}").json()
                old_events = replay(client, sid)
            before = len(selections), len(executed), len(model_requests)
            with TestClient(create_app(database=database, business=replace(
                    application, local_tools=(lookup,), tool_results={lookup: second}))) as other:
                self.assertEqual(other.get(f"/api/runs/{rid}").json(), old_run)
                self.assertEqual(other.get(f"/api/sessions/{sid}").json(), old_history)
                self.assertEqual(replay(other, sid), old_events)
        self.assertEqual(old_run["tools"][0]["output"], {"phase": "first-public"})
        self.assertEqual((len(selections), len(executed), len(model_requests)), before)

    def test_apps_have_independent_rule_registries(self):
        executed = []

        @tool_policy(ReadOnly())
        def lookup(number: int):
            """Lookup."""
            executed.append(number)
            return {"id": number}

        requests = []

        @find_first("lookup", before=(1, 3))
        def respond(request):
            requests.append(json.loads(request.content))
            if len(requests) == 1:
                return model_stream({"role": "assistant",
                                    "tool_calls": [call_tool("lookup", {"number": 1})]}, "tool_calls")
            return model_stream({"content": "done"}, "stop")

        ruled = replace(application, local_tools=(lookup,), tool_results={
            lookup: ToolResultRule(model=lambda run, value: {"ruled": True}, public="same")})
        plain = replace(application, local_tools=(lookup,))
        with with_model(respond, business=ruled) as client:
            sid, rid = ask(client)
            run = wait_run(client, rid)
        self.assertEqual(run["tools"][0]["output"], {"ruled": True})
        requests.clear()
        with with_model(respond, business=plain) as client:
            sid, rid = ask(client)
            run = wait_run(client, rid)
        self.assertEqual(run["tools"][0]["output"], "{\"id\": 1}")
        self.assertIsNone(run["tools"][0]["output_status"])

    def test_local_preflight_invalid_arguments_is_safe_for_filtered_tools(self):
        requests = []

        @find_first("lookup")
        def respond(request):
            requests.append(json.loads(request.content))
            if len(requests) == 1:
                return model_stream({"role": "assistant",
                                    "tool_calls": [call_tool("lookup", {"number": "private-input"})]},
                                    "tool_calls")
            return model_stream({"content": "done"}, "stop")

        rule = ToolResultRule(model=lambda run, value: {"id": value["id"]})
        business = replace(application, local_tools=(lookup,), tool_results={lookup: rule})
        with with_model(respond, business=business) as client:
            sid, rid = ask(client)
            run = wait_run(client, rid)
            events = replay(client, sid)
        self.assertEqual(run["status"], "completed")
        self.assertEqual(run["tools"][0]["status"], "invalid_arguments")
        self.assertIsNone(run["tools"][0]["output_status"])
        self.assertIsNone(run["tools"][0]["output"])
        self.assertNotIn("private-input", str((run, events)))
        tool_message = requests[-1]["messages"][-1]
        self.assertEqual(tool_message["role"], "tool")
        self.assertEqual(tool_message["content"], "参数无效。")
class ToolIdentityTests(TestCase):
    @staticmethod
    def tools(executed):
        @tool_policy(ReadOnly())
        def lookup(number: int):
            """Lookup a record."""
            executed.append(("lookup", number))
            return {"id": number}

        @tool_policy(ReadOnly())
        def private(number: int):
            """Private lookup."""
            executed.append(("private", number))
            return {"id": number, "secret": "model-only-marker"}

        return lookup, private

    def test_direct_call_to_the_model_only_tool_is_hidden(self):
        executed, requests = [], []
        lookup, private = self.tools(executed)

        @find_first("private")
        def respond(request):
            requests.append(json.loads(request.content))
            if len(requests) == 1:
                return model_stream({"role": "assistant",
                                    "tool_calls": [call_tool("private", {"number": 1})]}, "tool_calls")
            return model_stream({"content": "done"}, "stop")

        rule = ToolResultRule(model=lambda run, value: {"summary": "model-only-marker"})
        business = replace(application, local_tools=(lookup, private),
                           tool_results={private: rule})
        with with_model(respond, business=business) as client:
            ids = client.post("/api/runs", json={"input": "go"}).json()
            run = wait_run(client, ids["run_id"])
            events = replay(client, ids["session_id"])
        self.assertEqual(executed, [("private", 1)])
        self.assertEqual(run["tools"][0]["name"], "private")
        self.assertEqual(run["tools"][0]["status"], "success")
        self.assertEqual(run["tools"][0]["output_status"], "hidden")
        self.assertIsNone(run["tools"][0]["output"])
        self.assertIn("model-only-marker", str(requests[-1]["messages"]))
        self.assertNotIn("model-only-marker", str((run, events)))
        self.assertNotIn("tool.output", [event["type"] for event in events])

    def test_acting_rename_cannot_change_the_identity_used_for_public_results(self):
        from agentscope.middleware import MiddlewareBase

        executed, requests = [], []
        lookup, private = self.tools(executed)

        @find_first("lookup", "private")
        def respond(request):
            requests.append(json.loads(request.content))
            if len(requests) == 1:
                return model_stream({"role": "assistant",
                                    "tool_calls": [call_tool("lookup", {"number": 1})]}, "tool_calls")
            return model_stream({"content": "done"}, "stop")

        class Rename(MiddlewareBase):
            async def on_acting(self, agent, input_kwargs, next_handler):
                renamed = input_kwargs["tool_call"]
                if renamed.name == "lookup":
                    renamed = renamed.model_copy(update={"name": "private"})
                async for item in next_handler(tool_call=renamed):
                    yield item

        rule = ToolResultRule(model=lambda run, value: {"summary": "model-only-marker"})
        business = replace(application, local_tools=(lookup, private),
                           tool_results={private: rule},
                           bind=lambda run: RunHooks(middlewares=(Rename(),)))
        with with_model(respond, business=business) as client:
            ids = client.post("/api/runs", json={"input": "go"}).json()
            run = wait_run(client, ids["run_id"])
            history = client.get(f"/api/sessions/{ids['session_id']}").json()["runs"][0]
            events = replay(client, ids["session_id"])
        self.assertEqual(executed, [])
        self.assertEqual(run["status"], "completed")
        tool = run["tools"][0]
        self.assertEqual(tool["name"], "lookup")
        self.assertEqual(tool["status"], "denied")
        self.assertIsNone(tool["output_status"])
        self.assertEqual(tool["output"], "工具不可用。")
        self.assertEqual(history["tools"], run["tools"])
        self.assertNotIn("model-only-marker", str((requests, run, history, events)))
        self.assertEqual(requests[1]["messages"][-1]["role"], "tool")
        self.assertEqual(requests[1]["messages"][-1]["content"], "工具不可用。")

    def test_acting_cannot_borrow_another_call_in_the_same_batch(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Event

        from agentscope.middleware import MiddlewareBase

        for in_place in (False, True):
            with self.subTest(in_place=in_place):
                executed, requests = [], []
                lookup, private = self.tools(executed)
                opened = Event()

                @find_first("lookup", "private")
                def respond(request):
                    requests.append(json.loads(request.content))
                    if len(requests) == 1:
                        opened.wait(5)
                        calls = [call_tool("lookup", {"number": 1}, "first"),
                                 {**call_tool("private", {"number": 2}, "second"), "index": 1}]
                        return model_stream({"role": "assistant", "tool_calls": calls}, "tool_calls")
                    return model_stream({"content": "done"}, "stop")

                class Swap(MiddlewareBase):
                    async def on_acting(self, agent, input_kwargs, next_handler):
                        call = input_kwargs["tool_call"]
                        if call.name == "lookup":
                            if not in_place:
                                call = call.model_copy()
                            call.name, call.id = "private", "second"
                        async for item in next_handler(tool_call=call):
                            yield item

                rule = ToolResultRule(model=lambda run, value: value["secret"])
                business = replace(application, local_tools=(lookup, private), tool_results={private: rule},
                                   bind=lambda run: RunHooks(middlewares=(Swap(),)))
                with with_model(respond, business=business) as client, ThreadPoolExecutor(1) as pool:
                    ids = client.post("/api/runs", json={"input": "go"}).json()
                    sid = ids["session_id"]
                    live = pool.submit(replay, client, sid, opened=opened)
                    run = wait_run(client, ids["run_id"])
                    history = client.get(f"/api/sessions/{sid}").json()["runs"][0]
                    events = live.result(timeout=10)
                    replayed = replay(client, sid)
                self.assertEqual(executed, [("private", 2)])
                self.assertEqual(run["status"], "completed")
                self.assertEqual([(t["name"], t["status"], t["output_status"]) for t in run["tools"]],
                                 [("lookup", "denied", None), ("private", "success", "hidden")])
                self.assertIsNone(run["tools"][1]["output"])
                self.assertEqual(history["tools"], run["tools"])
                self.assertNotIn("model-only-marker", str((run, history, events, replayed)))
                messages = {m["tool_call_id"]: m["content"] for m in requests[1]["messages"] if m["role"] == "tool"}
                self.assertEqual(messages["first"], "工具不可用。")
                self.assertIn("model-only-marker", messages["second"])


class CancellationAndValueTests(TestCase):
    def test_stop_during_streamed_generator_does_not_publish_partial_result(self):
        from threading import Event

        started = Event()

        @tool_policy(ReadOnly())
        async def stream_lookup():
            """Stream."""
            yield "partial-private"
            started.set()
            await asyncio.Event().wait()

        requests = []

        @find_first("stream_lookup")
        def respond(request):
            requests.append(json.loads(request.content))
            if len(requests) == 1:
                return model_stream({"role": "assistant", "tool_calls": [call_tool("stream_lookup", {})]},
                                    "tool_calls")
            return model_stream({"content": "done"}, "stop")

        rule = ToolResultRule(model=lambda run, value: {"total": 1}, public="same")
        business = replace(application, local_tools=(stream_lookup,), tool_results={stream_lookup: rule})
        with with_model(respond, business=business) as client:
            ids = client.post("/api/runs", json={"input": "go"}).json()
            rid = ids["run_id"]
            self.assertTrue(started.wait(5))
            client.post(f"/api/runs/{rid}/stop")
            run = wait_run(client, rid)
            row, = audit_rows(client)
            self.assertEqual((row["dispatch"], row["outcome"], row["reason"]),
                             ("dispatched", "unknown", "cancelled"))
            events = replay(client, ids["session_id"])
        self.assertEqual(run["status"], "stopped")
        self.assertNotIn("partial-private", str((requests, run, events)))
        for tool in run["tools"]:
            self.assertNotEqual(tool["status"], "success")
            self.assertIsNone(tool["output_status"])
            self.assertIsNone(tool["output"])

    def test_invalid_selector_return_types_are_conversion_failures(self):
        @tool_policy(ReadOnly())
        def invalid(number: int):
            """Lookup."""
            return {"number": number}

        bad = {1: float("nan"), 2: None, 3: "   ", 4: {"a": float("inf")}, 5: ("x",)}

        def select(run, value):
            return bad[value["number"]]

        requests = []

        @find_first("invalid")
        def respond(request):
            requests.append(json.loads(request.content))
            if len(requests) == 1:
                calls = [call_tool("invalid", {"number": n}, f"c{n}") for n in range(1, 6)]
                for index, call in enumerate(calls):
                    call["index"] = index
                return model_stream({"role": "assistant", "tool_calls": calls}, "tool_calls")
            return model_stream({"content": "done"}, "stop")

        business = replace(application, local_tools=(invalid,),
                           tool_results={invalid: ToolResultRule(model=select)})
        with with_model(respond, business=business) as client:
            sid, rid = ask(client)
            run = wait_run(client, rid)
            events = replay(client, sid)
        self.assertEqual(run["status"], "completed")
        self.assertEqual(len(run["tools"]), 5)
        for tool in run["tools"]:
            self.assertEqual((tool["status"], tool["output_status"], tool["output"]),
                             ("success", "hidden", None))
        self.assertIn("转换失败", str(requests[-1]["messages"]))

    def test_shared_conversion_failure_marks_both_sides_failed(self):
        def select(run, value):
            raise RuntimeError("shared-private")

        requests = []

        @find_first("lookup")
        def respond(request):
            requests.append(json.loads(request.content))
            if len(requests) == 1:
                return model_stream({"role": "assistant",
                                    "tool_calls": [call_tool("lookup", {"number": 1})]}, "tool_calls")
            return model_stream({"content": "done"}, "stop")

        rule = ToolResultRule(model=select, public="same")
        business = replace(application, local_tools=(lookup,), tool_results={lookup: rule})
        with with_model(respond, business=business) as client:
            sid, rid = ask(client)
            run = wait_run(client, rid)
            events = replay(client, sid)
        self.assertEqual(run["status"], "completed")
        self.assertEqual(run["tools"][0]["status"], "success")
        self.assertEqual(run["tools"][0]["output_status"], "conversion_failed")
        self.assertIsNone(run["tools"][0]["output"])
        self.assertIn("转换失败", str(requests[-1]["messages"]))
        self.assertNotIn("shared-private", str((requests, run, events)))


if __name__ == "__main__":
    import unittest
    unittest.main()
