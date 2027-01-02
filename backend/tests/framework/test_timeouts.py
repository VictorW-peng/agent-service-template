import asyncio
import time
import unittest
from contextlib import contextmanager
from dataclasses import replace
from threading import Event
from types import SimpleNamespace
from unittest.mock import patch

import httpx2
from aiohttp import web

from app.extensions import ReadOnly, tool_policy
from app.bootstrap import application
from app.framework.config.settings import TimeoutSettings
from support.store_fixture import instrument_development_runs
from support.run_tasks import assert_timeout_record
from support.runs import find_response, find_first, model_stream, read_marker, replay, run_metrics, wait_run, with_model


class TimeoutSettingsTests(unittest.TestCase):
    def test_each_limit_rejects_invalid_seconds_and_uses_its_own_default(self):
        limits = {
            "MODEL_CONNECT_TIMEOUT_SECONDS": ("connect", 10),
            "MODEL_FIRST_RESPONSE_TIMEOUT_SECONDS": ("first_response", 60),
            "MODEL_STREAM_IDLE_TIMEOUT_SECONDS": ("stream_idle", 60),
            "MCP_CALL_TIMEOUT_SECONDS": ("mcp_call", 20),
            "AGENT_CONFIRMATION_TIMEOUT_SECONDS": ("confirmation", 120),
            "RUN_TIMEOUT_SECONDS": ("run", 600),
        }
        for name, (attr, default) in limits.items():
            with self.subTest(name=name), patch.dict("os.environ", clear=True):
                self.assertEqual(getattr(TimeoutSettings(), attr), default)
                with patch.dict("os.environ", {name: " 0.25 "}):
                    self.assertEqual(getattr(TimeoutSettings(), attr), 0.25)
                for value in ("", " ", "0", "-2", "inf", "-inf", "NaN", "secret"):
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


@contextmanager
def loopback(chat):
    async def start_server():
        app = web.Application()
        app.router.add_post("/v1/chat/completions", chat)
        runner = web.AppRunner(app, handler_cancellation=True)
        await runner.setup()
        await web.TCPSite(runner, "127.0.0.1", 0).start()
        return runner, f"http://127.0.0.1:{runner.addresses[0][1]}/v1"

    with with_model(None, loopback=True, business=replace(application, local_tools=(read_marker,)),
                    NO_PROXY="127.0.0.1", MODEL_FIRST_RESPONSE_TIMEOUT_SECONDS="0.25",
                    MODEL_STREAM_IDLE_TIMEOUT_SECONDS="0.25") as client:
        runner, url = client.portal.call(start_server)
        try:
            with patch.dict("os.environ", OPENAI_BASE_URL=url):
                yield client
        finally:
            client.portal.call(runner.cleanup)


class TimeoutTests(unittest.TestCase):
    def assert_timeout(self, client, stage, answer="", sid=None):
        with self.assertLogs("app.framework.runtime.observation_log", "WARNING") as log:
            body = {"input": "timeout"}
            if sid is not None:
                body["session_id"] = sid
            response = client.post("/api/runs", json=body)
            self.assertEqual(response.status_code, 202, response.text)
            ids = response.json()
            run = wait_run(client, ids["run_id"])
        self.assertEqual((run["status"], run["error"], run["answer"]), ("failed", "本次请求超时。", answer))
        assert_timeout_record(log, ids["run_id"], stage)
        self.assertNotIn("error_code", run)
        self.assertEqual(run["run_id"], ids["run_id"])
        return ids

    def test_expired_connect_cannot_switch_to_first_response_before_timer_runs(self):
        async def blocked(request):
            time.sleep(0.12)

        with with_model(lambda _: model_stream({"content": "late"}, "stop"), connect=blocked,
                        MODEL_CONNECT_TIMEOUT_SECONDS="0.05") as client:
            self.assert_timeout(client, "model_connect")

    def test_blocked_headers_cannot_hand_off_an_expired_first_response(self):
        def respond(request):
            time.sleep(0.12)
            return model_stream({"content": "late"}, "stop")

        with with_model(respond, MODEL_FIRST_RESPONSE_TIMEOUT_SECONDS="0.05") as client:
            self.assert_timeout(client, "model_first_response")

    def test_buffered_frames_cannot_renew_expired_budget_or_finish_late(self):
        calls = []
        requests = []

        @tool_policy(ReadOnly())
        def lookup() -> str:
            """Read a marker."""
            calls.append("lookup")
            return "marker"

        class Buffered(httpx2.AsyncByteStream):
            async def __aiter__(self):
                if prefix:
                    yield model_stream({"content": prefix}, None).content
                yield model_stream({"role": "assistant"}, None).content
                # Synchronous decoding can exhaust the budget without a loop turn.
                time.sleep(0.12)
                yield final

        def respond(request):
            requests.append(request.content.decode())
            if len(requests) == 1:
                return httpx2.Response(200, headers={"content-type": "text/event-stream"}, stream=Buffered())
            return model_stream({"content": "next"}, "stop")

        call = {"id": "c", "index": 0, "type": "function", "function": {"name": "lookup", "arguments": "{}"}}
        app = replace(application, local_tools=(lookup,))
        with with_model(respond, business=app, MODEL_FIRST_RESPONSE_TIMEOUT_SECONDS="0.05",
                        MODEL_STREAM_IDLE_TIMEOUT_SECONDS="0.05") as client:
            for prefix, stage in (("", "model_first_response"), ("start", "model_stream_idle")):
                for delta, finish in (({"content": "late"}, "stop"), ({"tool_calls": [call]}, "tool_calls"),
                                      ({}, "stop")):
                    with self.subTest(prefix=prefix, delta=delta):
                        calls.clear()
                        requests.clear()
                        final = model_stream(delta, finish).content
                        ids = self.assert_timeout(client, stage, prefix)
                        self.assertEqual((len(requests), calls), (1, []))
                        follow = client.post("/api/runs", json={"input": "again", "session_id": ids["session_id"]})
                        run = wait_run(client, follow.json()["run_id"])
                        self.assertEqual((run["status"], run["base_run_id"]), ("completed", None))
                        self.assertNotIn('"timeout"', requests[-1])

    def test_buffered_eof_after_finish_cannot_hide_idle_timeout(self):
        class LateEnd(httpx2.AsyncByteStream):
            async def __aiter__(self):
                yield model_stream({"content": "kept"}, "stop").content.split(b"data: [DONE]")[0]
                time.sleep(0.12)

        with with_model(lambda _: httpx2.Response(200, headers={"content-type": "text/event-stream"},
                                                 stream=LateEnd()), MODEL_STREAM_IDLE_TIMEOUT_SECONDS="0.05") as client:
            self.assert_timeout(client, "model_stream_idle", "kept")

    def test_buffered_read_honors_run_limit_and_classifies_late_parse_errors(self):
        class Buffered(httpx2.AsyncByteStream):
            async def __aiter__(self):
                yield model_stream({"content": "kept"}, None).content
                time.sleep(delay)
                yield final

        def respond(request):
            return httpx2.Response(200, headers={"content-type": "text/event-stream"}, stream=Buffered())

        for stage, run_limit, idle, delay, final in (
            ("run", "1", "5", 1.25, model_stream({"content": "late"}, "stop").content),
            ("model_stream_idle", "5", "0.05", 0.12, b"data: {bad-json}\n\n"),
        ):
            with self.subTest(stage=stage), with_model(respond, RUN_TIMEOUT_SECONDS=run_limit,
                                                       MODEL_STREAM_IDLE_TIMEOUT_SECONDS=idle) as client:
                self.assert_timeout(client, stage, "kept")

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
            ids = self.assert_timeout(client, "model_first_response")
            _, (model,) = run_metrics(client, ids["run_id"])
            self.assertIsNone(model.first_response_ms)
            self.assertEqual(model.reason, "model_first_response")

    def test_first_answer_time_ignores_empty_and_usage_frames(self):
        def respond(request):
            return stream(
                (0, b": heartbeat\n\n"),
                (0, model_stream({"role": "assistant", "content": ""}, None).content),
                (0, b'data: {"choices":[],"usage":{"prompt_tokens":4}}\n\n'),
                (0.08, model_stream({"content": "start"}, None).content),
                (0.08, model_stream({"content": "end"}, "stop").content),
            )

        with with_model(respond) as client:
            rid = client.post("/api/runs", json={"input": "answer"}).json()["run_id"]
            self.assertEqual(wait_run(client, rid)["answer"], "startend")
            summary, (model,) = run_metrics(client, rid)
            self.assertEqual((summary.input_tokens, summary.output_tokens), (4, None))
            self.assertGreaterEqual(model.first_response_ms, 65)
            self.assertGreaterEqual(model.duration_ms - model.first_response_ms, 65)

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

    def test_interrupted_stream_drains_preview_before_ending_and_keeps_last_good_context(self):
        messages = []

        class Partial(httpx2.AsyncByteStream):
            async def __aiter__(self):
                yield model_stream({"content": "pending-"}, None, usage={"completion_tokens": 5}).content
                yield model_stream({"content": "tail"}, None).content
                try:
                    while outcome == "run":
                        await asyncio.sleep(0.1)
                        yield model_stream({"reasoning_content": "thinking"}, None).content
                    if outcome != "truncated":
                        await asyncio.Event().wait()
                finally:
                    closed.set()

        def respond(request):
            messages.append(request.content.decode())
            if outcome is None:
                return model_stream({"content": "baseline"}, "stop")
            return httpx2.Response(200, headers={"content-type": "text/event-stream"}, stream=Partial())

        outcome = None
        with with_model(respond, single_connection=True, RUN_TIMEOUT_SECONDS="2",
                        MODEL_STREAM_IDLE_TIMEOUT_SECONDS="0.5") as client:
            ids = client.post("/api/runs", json={"input": "first"}).json()
            sid, head = ids["session_id"], ids["run_id"]
            self.assertEqual(wait_run(client, head)["status"], "completed")
            runs = instrument_development_runs(client.app.state.runs)
            append = runs.store.append

            async def paused(target, kind, data, **kwargs):
                if kind == "answer.delta":
                    blocked.set()
                    await release.wait()
                return await append(target, kind, data, **kwargs)

            for outcome, status, error in (
                ("stop", "stopped", None),
                ("truncated", "failed", "模型回答未完整结束，请重新提问。"),
                ("idle", "failed", "本次请求超时。"),
                ("run", "failed", "本次请求超时。"),
            ):
                blocked, closed, release = Event(), Event(), asyncio.Event()
                with self.subTest(outcome=outcome), patch.object(runs.store, "append", paused):
                    rid = client.post("/api/runs", json={"input": outcome, "session_id": sid}).json()["run_id"]
                    try:
                        self.assertTrue(blocked.wait(5))
                        if outcome == "stop":
                            self.assertEqual(client.post(f"/api/runs/{rid}/stop").json()["status"], "stopping")
                        self.assertTrue(closed.wait(5))
                        view = client.get(f"/api/sessions/{sid}").json()
                        self.assertEqual((view["active_run_id"], view["runs"][-1]["answer"]), (rid, ""))
                    finally:
                        client.portal.call(release.set)
                    result = wait_run(client, rid)
                    summary, (model,) = run_metrics(client, rid)
                    self.assertEqual((summary.output_tokens, model.output_tokens), (5, 5))
                    self.assertIsNotNone(model.finished_at)
                    self.assertNotEqual(model.status, "success")
                    self.assertEqual((result["status"], result["error"], result["answer"]),
                                     (status, error, "pending-tail"))
                    view = client.get(f"/api/sessions/{sid}").json()
                    self.assertEqual(view["runs"][-1]["answer"], "pending-tail")
                    self.assertEqual(view["context_head_run_id"], head)
            outcome = None
            follow = client.post("/api/runs", json={"input": "next", "session_id": sid}).json()
            self.assertEqual(client.post(f"/api/runs/{rid}/stop").json()["status"], "failed")
            self.assertEqual(wait_run(client, follow["run_id"])["status"], "completed")
            for request in messages[1:]:
                self.assertIn("baseline", request)
                self.assertNotIn("pending-", request)

    def test_recognized_reasoning_resets_idle_and_streams_thinking(self):
        def respond(request):
            return stream(
                (0.01, model_stream({"reasoning_content": "private-marker"}, None).content),
                (0.15, model_stream({"reasoning": "private-marker"}, None).content),
                (0.15, model_stream({"content": "visible"}, "stop").content),
            )

        # Keep SQLite write contention from dropping first-response metrics.
        with with_model(respond, single_connection=True, MODEL_FIRST_RESPONSE_TIMEOUT_SECONDS="0.1",
                        MODEL_STREAM_IDLE_TIMEOUT_SECONDS="0.25") as client, self.assertLogs(level="INFO") as log:
            ids = client.post("/api/runs", json={"input": "hi"}).json()
            run = wait_run(client, ids["run_id"])
            self.assertEqual((run["status"], run["answer"]), ("completed", "visible"))
            events = replay(client, ids["session_id"])
            self.assertNotIn("private-marker", str((run, events, log.output)))
            self.assertEqual([block["text"] for block in run["thinking"]], [""])
            self.assertEqual(run["thinking"][0]["status"], "finished")
            finished = next(event for event in events if event["type"] == "thinking.finished")
            self.assertGreaterEqual(finished["duration_ms"], 250)
            self.assertNotIn("private-marker", run["answer"])
            self.assertNotIn("private-marker", str(log.output))
            _, (model,) = run_metrics(client, ids["run_id"])
            self.assertGreaterEqual(model.first_response_ms, 5)
            self.assertGreaterEqual(model.duration_ms - model.first_response_ms, 250)

    def test_tool_deltas_reset_idle_and_execution_does_not_use_next_models_budget(self):
        calls = []

        @tool_policy(ReadOnly())
        async def lookup() -> str:
            """Get the value."""
            calls.append("lookup")
            await asyncio.sleep(0.4)
            return "found"

        @find_first("lookup")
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
            _, steps = run_metrics(client, rid)
            _, tool, _ = [s for s in steps if s.kind == "model"]
            self.assertGreaterEqual(tool.first_response_ms, 150)
            self.assertGreaterEqual(tool.duration_ms - tool.first_response_ms, 300)

    def test_loopback_reuses_connection_and_times_out_waiting_for_headers_after_tool(self):
        connections = []

        async def chat(request):
            await request.read()
            connections.append(request.transport)
            if len(connections) == 1:
                frame = find_response("read_marker")
            elif len(connections) == 2:
                call = {"id": "c", "index": 0, "type": "function",
                        "function": {"name": "read_marker", "arguments": "{}"}}
                frame = model_stream({"tool_calls": [call]}, "tool_calls")
            else:
                await asyncio.sleep(0.6)
                frame = model_stream({"content": "late"}, "stop")
            return web.Response(body=frame.content, content_type="text/event-stream")

        with loopback(chat) as client:
            self.assert_timeout(client, "model_first_response")
            self.assertEqual(len(connections), 3)
            self.assertTrue(all(c is connections[0] for c in connections))

    def test_loopback_heartbeats_cannot_extend_first_or_idle_wait(self):
        async def chat(request):
            await request.read()
            response = web.StreamResponse(headers={"Content-Type": "text/event-stream"})
            await response.prepare(request)
            if answer:
                await response.write(model_stream({"content": answer}, None).content)
            for _ in range(12):
                await response.write(b": heartbeat\n\n" + model_stream({}, None).content)
                await asyncio.sleep(0.05)
            return response

        for answer, stage in (("", "model_first_response"), ("partial", "model_stream_idle")):
            with self.subTest(stage=stage), loopback(chat) as client:
                self.assert_timeout(client, stage, answer)

    def test_run_limit_interrupts_continuous_progress_after_tool_without_replay(self):
        calls = []

        @tool_policy(ReadOnly())
        async def lookup() -> str:
            """Look up a result."""
            calls.append("sent")
            await asyncio.sleep(0.35)
            return "result"

        @find_first("lookup")
        def respond(request):
            if not calls:
                call = {"id": "c", "index": 0, "type": "function",
                        "function": {"name": "lookup", "arguments": "{}"}}
                return model_stream({"tool_calls": [call]}, "tool_calls")
            return stream(*[(0.04, model_stream({"content": "x"}, None).content)] * 60)

        with with_model(respond, business=replace(application, local_tools=(lookup,)),
                        RUN_TIMEOUT_SECONDS="1.5", MODEL_STREAM_IDLE_TIMEOUT_SECONDS="0.4") as client:
            with self.assertLogs("app.framework.runtime.observation_log") as log:
                ids = client.post("/api/runs", json={"input": "hi"}).json()
                run = wait_run(client, ids["run_id"])
            self.assertEqual((run["status"], run["error"]), ("failed", "本次请求超时。"))
            self.assertRegex(run["answer"], "^xx+$")
            assert_timeout_record(log, ids["run_id"], "run")
            self.assertEqual(calls, ["sent"])
