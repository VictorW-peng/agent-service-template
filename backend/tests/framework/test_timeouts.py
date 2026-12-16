import asyncio
import unittest
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import patch

import httpx2

from app.bootstrap import application
from app.framework.config.settings import TimeoutSettings
from support.runs import model_stream, replay, wait_run, with_model


class TimeoutSettingsTests(unittest.TestCase):
    def test_each_limit_rejects_invalid_seconds_and_uses_its_own_default(self):
        limits = {
            "MODEL_CONNECT_TIMEOUT_SECONDS": ("connect", 10),
            "MODEL_FIRST_RESPONSE_TIMEOUT_SECONDS": ("first_response", 60),
            "MODEL_STREAM_IDLE_TIMEOUT_SECONDS": ("stream_idle", 60),
            "MCP_CALL_TIMEOUT_SECONDS": ("mcp_call", 20),
            "RUN_TIMEOUT_SECONDS": ("run", 600),
        }
        for name, (attr, default) in limits.items():
            with self.subTest(name=name), patch.dict("os.environ", clear=True):
                self.assertEqual(getattr(TimeoutSettings(), attr), default)
                for value, expected in ((" ", default), (" 0.25 ", 0.25)):
                    with patch.dict("os.environ", {name: value}):
                        self.assertEqual(getattr(TimeoutSettings(), attr), expected)
                for value in ("0", "-2", "inf", "-inf", "NaN", "secret"):
                    with patch.dict("os.environ", {name: value}), self.assertRaisesRegex(
                        ValueError, f"^{name} must be a positive finite number of seconds$"
                    ):
                        TimeoutSettings()


class Frames(httpx2.AsyncByteStream):
    def __init__(self, frames):
        self.frames = frames

    async def __aiter__(self):
        for delay, frame in self.frames:
            await asyncio.sleep(delay)
            yield frame


def stream(*frames):
    return httpx2.Response(200, headers={"content-type": "text/event-stream"}, stream=Frames(frames))


class TimeoutTests(unittest.TestCase):
    def assert_timeout(self, client, stage, answer="", sid=None):
        with self.assertLogs("app.framework", "WARNING") as log:
            ids = client.post("/api/runs", json={"input": "timeout", "session_id": sid}).json()
            run = wait_run(client, ids["run_id"])
        self.assertEqual((run["status"], run["error"], run["answer"]), ("failed", "本次请求超时。", answer))
        self.assertIn(f"run_id={ids['run_id']} stage={stage} elapsed_ms=", str(log.output))
        self.assertEqual(run["run_id"], ids["run_id"])

    def test_proxy_tunnel_does_not_end_connect_timeout(self):
        async def connect(request):
            await request.extensions["trace"]("http11.send_request_headers.started",
                                              {"request": SimpleNamespace(method=b"CONNECT")})
            await asyncio.sleep(0.4)

        with with_model(lambda _: model_stream({"content": "late"}, "stop"), connect=connect,
                        MODEL_CONNECT_TIMEOUT_SECONDS="0.1") as client:
            self.assert_timeout(client, "model_connect")

    def test_connection_and_headers_have_distinct_budgets(self):
        async def slow_headers(request):
            await asyncio.sleep(0.15)
            return model_stream({"content": "ok"}, "stop")

        with with_model(slow_headers, MODEL_CONNECT_TIMEOUT_SECONDS="0.05",
                        MODEL_FIRST_RESPONSE_TIMEOUT_SECONDS="0.5") as client:
            rid = client.post("/api/runs", json={"input": "test"}).json()["run_id"]
            self.assertEqual(wait_run(client, rid)["status"], "completed")

        with with_model(slow_headers, MODEL_FIRST_RESPONSE_TIMEOUT_SECONDS="0.05") as client:
            self.assert_timeout(client, "model_first_response")

    def test_headers_heartbeats_usage_and_empty_frames_share_first_response_budget(self):
        async def no_progress(request):
            await asyncio.sleep(0.12)
            return stream(
                (0.04, b": heartbeat\n\n"),
                (0.04, model_stream({"role": "assistant"}, None).content),
                (0.04, model_stream({"content": ""}, None).content),
                (0.04, b'data: {"choices": [], "usage": {"prompt_tokens": 3, "completion_tokens": 0}}\n\n'),
                (0.04, model_stream({"content": "late"}, "stop").content),
            )

        with with_model(no_progress, MODEL_FIRST_RESPONSE_TIMEOUT_SECONDS="0.25") as client:
            self.assert_timeout(client, "model_first_response")

    def test_idle_timeout_preserves_answer_and_previous_success_for_follow_up(self):
        messages = []

        def respond(request):
            messages.append(request.content.decode())
            if len(messages) == 2:
                return stream((0, model_stream({"content": "partial"}, None).content),
                              (0.05, b": heartbeat\n\n"),
                              (0.05, model_stream({}, None).content),
                              (0.05, model_stream({"content": "late"}, "stop").content))
            return model_stream({"content": "baseline"}, "stop")

        with with_model(respond, MODEL_STREAM_IDLE_TIMEOUT_SECONDS="0.12") as client:
            ids = client.post("/api/runs", json={"input": "first"}).json()
            self.assertEqual(wait_run(client, ids["run_id"])["status"], "completed")
            sid = ids["session_id"]
            self.assert_timeout(client, "model_stream_idle", "partial", sid)
            rid = client.post("/api/runs", json={"input": "next", "session_id": sid}).json()["run_id"]
            self.assertEqual(wait_run(client, rid)["base_run_id"], ids["run_id"])
            self.assertIn("baseline", messages[-1])
            self.assertNotIn("partial", messages[-1])

    def test_recognized_reasoning_resets_idle_without_public_text_or_log(self):
        def respond(request):
            return stream(
                (0.01, model_stream({"reasoning_content": "private-marker"}, None).content),
                (0.15, model_stream({"reasoning": "private-marker"}, None).content),
                (0.15, model_stream({"content": "visible"}, "stop").content),
            )

        with with_model(respond, MODEL_FIRST_RESPONSE_TIMEOUT_SECONDS="0.1",
                        MODEL_STREAM_IDLE_TIMEOUT_SECONDS="0.25") as client, self.assertLogs(level="INFO") as log:
            ids = client.post("/api/runs", json={"input": "hi"}).json()
            run = wait_run(client, ids["run_id"])
            self.assertEqual((run["status"], run["answer"]), ("completed", "visible"))
            self.assertNotIn("private-marker", str((run, replay(client, ids["session_id"]), log.output)))

    def test_tool_deltas_reset_idle_and_execution_does_not_use_next_models_budget(self):
        calls = []

        async def lookup() -> str:
            """Get the value."""
            calls.append("lookup")
            await asyncio.sleep(0.4)
            return "found"

        async def respond(request):
            if calls:
                await asyncio.sleep(0.17)
                return model_stream({"content": "done"}, "stop")
            start = {"index": 0, "id": "tool", "type": "function", "function": {"name": "lookup"}}

            def argument(text):
                return {"tool_calls": [{"index": 0, "function": {"arguments": text}}]}
            return stream(
                (0.17, model_stream({"tool_calls": [start]}, None).content),
                (0.17, model_stream(argument("{"), None).content),
                (0.17, model_stream(argument("}"), "tool_calls").content),
            )

        with with_model(respond, business=replace(application, local_tools=(lookup,)),
                        MODEL_FIRST_RESPONSE_TIMEOUT_SECONDS="0.28", MODEL_STREAM_IDLE_TIMEOUT_SECONDS="0.28") as client:
            rid = client.post("/api/runs", json={"input": "tool"}).json()["run_id"]
            run = wait_run(client, rid)
            self.assertEqual((run["status"], run["answer"]), ("completed", "done"))
            self.assertEqual(calls, ["lookup"])
