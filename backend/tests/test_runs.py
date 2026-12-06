from contextlib import contextmanager
import json
import os
import unittest
from unittest.mock import patch

import httpx
from openai import AsyncOpenAI
from fastapi.testclient import TestClient

from app.main import app


def model_stream(delta: dict, finish: str | None) -> httpx.Response:
    choice = {"index": 0, "delta": delta, "finish_reason": finish}
    chunk = {"id": "chat-1", "object": "chat.completion.chunk", "created": 1,
             "model": "test-model", "choices": [choice]}
    terminal = "data: [DONE]\n\n" if finish else ""
    return httpx.Response(200, headers={"content-type": "text/event-stream"},
                          text=f"data: {json.dumps(chunk)}\n\n{terminal}")


@contextmanager
def with_model(respond):
    def test_client(**kwargs):
        return AsyncOpenAI(**kwargs, http_client=httpx.AsyncClient(transport=httpx.MockTransport(respond)))

    env = {"OPENAI_MODEL": "test-model", "OPENAI_API_KEY": "test-only",
           "OPENAI_BASE_URL": "http://test.invalid/v1"}
    with patch.dict(os.environ, env), patch("openai.AsyncClient", test_client), TestClient(app) as client:
        yield client


class RunTests(unittest.TestCase):
    def test_health_validation_and_missing_model(self):
        with patch.dict(os.environ, {"OPENAI_API_KEY": ""}), TestClient(app) as client:
            self.assertFalse(client.get("/api/health").json()["model_configured"])
            bad = client.post("/api/runs", json={"messages": [{"role": "system", "content": "x"}]})
            self.assertEqual(bad.status_code, 422)
            result = client.post("/api/runs", json={"messages": [{"role": "user", "content": "hi"}]})
            self.assertEqual(result.status_code, 503)
            self.assertTrue(result.json()["run_id"])

    def test_model_access_denied_is_visible_to_streaming_client(self):
        def reject(request):
            return httpx.Response(401, json={"error": {"message": "private upstream detail"}})

        with with_model(reject) as client, self.assertLogs("app.main", "WARNING") as logs:
            response = client.post("/api/runs", json={"messages": [{"role": "user", "content": "hi"}]},
                                   headers={"Accept": "text/event-stream"})
            event = json.loads(response.text.strip().removeprefix("data: "))
            self.assertEqual(event["type"], "error")
            self.assertIn("API Key", event["error"])
            self.assertTrue(event["run_id"])
            self.assertIn(event["run_id"], " ".join(logs.output))
            self.assertNotIn("private upstream detail", response.text + " ".join(logs.output))

    def test_tool_execution_and_followup_over_chat_completions(self):
        requests = []

        async def respond(request):
            payload = json.loads(request.content)
            requests.append(payload)
            self.assertEqual(request.url.path, "/v1/chat/completions")
            self.assertEqual(payload["model"], "test-model")
            if len(requests) == 1:
                self.assertIn("get_current_time", [t["function"]["name"] for t in payload["tools"]])
                call = {"index": 0, "id": "clock-1", "type": "function",
                        "function": {"name": "get_current_time", "arguments": "{}"}}
                return model_stream({"role": "assistant", "tool_calls": [call]}, "tool_calls")
            answer = payload["messages"][-1]["content"] if len(requests) == 2 else "UTC"
            return model_stream({"role": "assistant", "content": answer}, "stop")

        with with_model(respond) as client:
            messages = [{"role": "user", "content": "What time is it?"}]
            response = client.post("/api/runs", json={"messages": messages})
            self.assertEqual(response.status_code, 200, response.text)
            data = response.json()
            self.assertEqual(data["answer"], "".join(t["text"] for t in data["tools"] if t["type"] == "tool_output"))
            self.assertTrue(any(t.get("name") == "get_current_time" for t in data["tools"]))
            self.assertTrue(any("+00:00" in t.get("text", "") for t in data["tools"]))
            self.assertTrue(any(m["role"] == "tool" for m in requests[1]["messages"]))

            messages.extend([{"role": "assistant", "content": data["answer"]},
                             {"role": "user", "content": "Which timezone?"}])
            response = client.post("/api/runs", json={"messages": messages}, headers={"Accept": "text/event-stream"})
            events = [json.loads(line[6:]) for line in response.text.splitlines() if line.startswith("data: ")]
            self.assertEqual(events[-1]["type"], "done")
            self.assertIn("text", [event["type"] for event in events])
            self.assertIn(data["answer"], json.dumps(requests[-1]["messages"]))
            self.assertNotEqual(events[-1]["run_id"], data["run_id"])

    def test_truncated_model_stream_fails_for_both_clients(self):
        for reason in (None, "length", "content_filter"):
            with self.subTest(reason=reason), with_model(
                lambda request: model_stream({"role": "assistant", "content": "partial"}, reason)
            ) as client:
                body = {"messages": [{"role": "user", "content": "hi"}]}
                response = client.post("/api/runs", json=body, headers={"Accept": "text/event-stream"})
                events = [json.loads(line[6:]) for line in response.text.splitlines() if line.startswith("data: ")]
                self.assertEqual(events[-1]["type"], "error")
                self.assertNotIn("done", [event["type"] for event in events])
                response = client.post("/api/runs", json=body)
                self.assertEqual(response.status_code, 502)
                self.assertTrue(response.json()["run_id"])

    def test_long_answer_can_be_replayed_as_history(self):
        answer = "x" * 16001
        def respond(request):
            history = json.loads(request.content)["messages"]
            if any(message["role"] == "assistant" for message in history):
                self.assertIn(answer, json.dumps(history))
                return model_stream({"role": "assistant", "content": "continued"}, "stop")
            return model_stream({"role": "assistant", "content": answer}, "stop")

        with with_model(respond) as client:
            messages = [{"role": "user", "content": "hi"}]
            first = client.post("/api/runs", json={"messages": messages})
            self.assertEqual(first.json()["answer"], answer)
            messages.extend([{"role": "assistant", "content": first.json()["answer"]},
                             {"role": "user", "content": "continue"}])
            self.assertEqual(client.post("/api/runs", json={"messages": messages}).json()["answer"], "continued")
            self.assertEqual(client.post("/api/runs", json={"messages": [{"role": "user", "content": answer}]}).status_code, 422)
