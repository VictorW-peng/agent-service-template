import json
import unittest
from dataclasses import replace

import httpx2 as httpx

from app.extensions import ReadOnly, tool_policy
from app.bootstrap import application
from support.tool_audit import tool_logs
from support.runs import find_first, model_stream, replay, wait_run, with_model


def call(index):
    return {"index": index, "id": "same", "type": "function",
            "function": {"name": "lookup", "arguments": '{"key":'}}


class StreamCallTests(unittest.TestCase):
    def setUp(self):
        self.executed = []

        @tool_policy(ReadOnly())
        def lookup(key: str) -> str:
            """Return the supplied key."""
            self.executed.append(key)
            return key.upper()

        self.business = replace(application, local_tools=(lookup,))

    def test_reused_id_in_same_chunk_preserves_interleaved_arguments_and_results(self):
        requests = []

        @find_first("lookup")
        def respond(request):
            requests.append(json.loads(request.content)["messages"])
            if len(requests) > 1:
                return model_stream({"content": "ok"}, "stop")
            first = model_stream({"role": "assistant", "tool_calls": [call(0), call(1)]}, None)
            last = model_stream({"tool_calls": [
                {"index": 1, "function": {"arguments": '"two"}'}},
                {"index": 0, "id": "same", "function": {"arguments": '"one"}'}},
            ]}, "tool_calls")
            return httpx.Response(200, headers={"content-type": "text/event-stream"}, text=first.text + last.text)

        with with_model(respond, business=self.business) as client, self.assertLogs("app.framework.runtime.observation_log") as audit:
            ids = client.post("/api/runs", json={"input": "test"}).json()
            run = wait_run(client, ids["run_id"])
            self.assertEqual(run["status"], "completed")
            self.assertCountEqual(self.executed, ["one", "two"])
            expected = {c["id"]: json.loads(c["function"]["arguments"])["key"].upper()
                        for msg in requests[-1] for c in msg.get("tool_calls", [])}
            self.assertEqual(len(expected), 2)
            self.assertEqual(expected, {m["tool_call_id"]: m["content"] for m in requests[-1] if m["role"] == "tool"})
            self.assertEqual(expected, {t["tool_call_id"]: t["output"] for t in run["tools"]})
            finished = [e["invocation_id"] for e in replay(client, ids["session_id"]) if e["type"] == "tool.finished"]
            self.assertEqual(len(set(finished)), 2)
            self.assertCountEqual(finished, [t["invocation_id"] for t in run["tools"]])
            for invocation in finished:
                self.assertEqual(sum(r["invocation_id"] == invocation and r["status"] == "success" for r in tool_logs(audit)), 1)

    def test_conflicting_ids_for_one_index_fail_before_execution(self):
        @find_first("lookup")
        def respond(request):
            second = {"index": 0, "id": "another", "function": {"arguments": '"one"}'}}
            return model_stream({"role": "assistant", "tool_calls": [call(0), second]}, "tool_calls")

        with with_model(respond, business=self.business) as client:
            ids = client.post("/api/runs", json={"input": "test"}).json()
            run = wait_run(client, ids["run_id"])
            self.assertEqual(run["status"], "failed")
            self.assertIn("未完整", run["error"])
            self.assertEqual(self.executed, [])
