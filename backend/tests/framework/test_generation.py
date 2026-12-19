import io
import json
import os
import runpy
import unittest
from collections.abc import Iterable
from contextlib import redirect_stdout
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

import httpx2 as httpx
from fastapi.testclient import TestClient
from pydantic import AliasPath, BaseModel, Field

from app.bootstrap import application, create_app
from support.runs import model_environment, model_stream, read_marker, wait_run, with_model


class Thinking(BaseModel):
    enabled: bool
    budget: int = 100


def ask(client, **options):
    rid = client.post("/api/runs", json={"input": "marker?", **options}).json()["run_id"]
    return wait_run(client, rid)


class GenerationTests(unittest.TestCase):
    def test_endpoint_switch(self):
        business = replace(application, generation_extensions={"thinking": Thinking, "ids": list[int]},
                           generation_defaults={"temperature": 1, "top_p": 0.7, "max_tokens": 512,
                                                "thinking": {"enabled": True, "budget": 50}, "ids": [1, 2]})
        requests = []

        def respond(request):
            requests.append((request.url.host, json.loads(request.content)))
            return model_stream({"content": "ok"}, "stop")

        overrides = {"temperature": 0, "top_p": None, "max_tokens": 128,
                     "thinking": {"enabled": False}, "ids": [3]}
        with with_model(respond, business=business) as client:
            business.generation_defaults["ids"].append(99)
            self.assertEqual(ask(client)["status"], "completed")
        with with_model(respond, business=business, OPENAI_BASE_URL="http://other.invalid/v1",
                        MODEL_GENERATION_PARAMS=json.dumps(overrides), MODEL_MAX_TOKENS_FIELD="max_tokens") as client:
            self.assertEqual(ask(client)["status"], "completed")
        cancelled = {"temperature": None, "top_p": 1, "max_tokens": None, "thinking": None, "ids": None}
        with with_model(respond, business=business, MODEL_GENERATION_PARAMS=json.dumps(cancelled)) as client:
            self.assertEqual(ask(client)["status"], "completed")
        (host, first), (other, second), (_, third) = requests
        self.assertEqual(third["top_p"], 1)
        self.assertFalse({"temperature", "max_tokens", "max_completion_tokens", "thinking", "ids"} & third.keys())
        self.assertEqual((host, other), ("test.invalid", "other.invalid"))
        self.assertNotIn("max_tokens", first)
        self.assertEqual(first["max_completion_tokens"], 512)
        self.assertEqual(first["ids"], [1, 2])
        for key in ("temperature", "top_p", "thinking"):
            self.assertEqual(first[key], business.generation_defaults[key])
        self.assertNotIn("max_completion_tokens", second)
        self.assertNotIn("top_p", second)
        for key in ("temperature", "max_tokens", "thinking", "ids"):
            self.assertEqual(second[key], overrides[key])

    def test_invalid_configuration(self):
        for key, value in (("temperature", -1), ("temperature", 3), ("top_p", 0), ("top_p", 2),
                           ("max_tokens", True), ("max_tokens", 0), ("unknown", None),
                           ("thinking", {"enabled": "secret"}), ("thinking", {"enabled": True, "bad": 1}),
                           ("thinking", {"enabled": True, "budget": float("inf")})):
            with self.subTest(key=key, value=value), self.assertRaisesRegex(ValueError, "MODEL_GENERATION_PARAMS." + key) as caught:
                with with_model(None, business=replace(application, generation_extensions={"thinking": Thinking}),
                                MODEL_GENERATION_PARAMS=json.dumps({key: value})):
                    self.fail("invalid value accepted")
            self.assertNotIn("secret", str(caught.exception))
        for key in ("temperature", "max_tokens", "max_completion_tokens", "messages", "tools", "model",
                    "tool_choice", "stream", "stream_options", "api_key", "extra_body", "client_kwargs"):
            with self.subTest(key=key), self.assertRaisesRegex(ValueError, "generation_extensions." + key):
                with with_model(None, business=replace(application, generation_extensions={key: str})):
                    self.fail("protected name accepted")
        for env in ({"MODEL_GENERATION_PARAMS": "{"}, {"MODEL_GENERATION_PARAMS": "[]"},
                    {"MODEL_MAX_TOKENS_FIELD": "other"}):
            with self.assertRaisesRegex(ValueError, next(iter(env))), with_model(None, **env):
                self.fail("invalid environment accepted")
        with self.assertRaisesRegex(ValueError, "generation_defaults.temperature"), with_model(
            None, business=replace(application, generation_defaults={"temperature": "0"}),
            MODEL_GENERATION_PARAMS='{"temperature": null}'
        ):
            self.fail("invalid default accepted")

    def test_rejected_request(self):
        for status in (400, 422):
            requests = []

            def respond(request):
                requests.append(request)
                return httpx.Response(status, json={"error": {"message": "private detail"}})

            with self.subTest(status=status), with_model(respond) as client:
                run = ask(client)
                self.assertEqual(run["status"], "failed")
                self.assertEqual(len(requests), 1)
                self.assertIn("请检查生成参数和工具定义", run["error"])
                self.assertNotIn("private detail", run["error"])

    def test_debug_output_matches_both_tool_steps(self):
        business = replace(application, local_tools=(read_marker,), generation_defaults={"temperature": 0, "top_k": 3},
                           generation_extensions={"top_k": int})
        requests = []

        def respond(request):
            requests.append(json.loads(request.content))
            if len(requests) == 3:
                call = {"index": 0, "id": "marker", "type": "function",
                        "function": {"name": "read_marker", "arguments": "{}"}}
                return model_stream({"role": "assistant", "tool_calls": [call]}, "tool_calls")
            return model_stream({"content": "ok"}, "stop")

        with redirect_stdout(io.StringIO()) as silent, with_model(respond) as client:
            ask(client)
        self.assertNotIn("marker?", silent.getvalue())
        self.assertFalse({"temperature", "top_p", "max_tokens", "max_completion_tokens"} & requests[0].keys())
        with redirect_stdout(io.StringIO()) as console, with_model(
            respond, business=business, debug_model_requests=True, NACOS_PASSWORD="3"
        ) as client:
            previous = ask(client, input="previous question")
            run = ask(client, input="marker? test-only 3", session_id=previous["session_id"])
            self.assertEqual(run["status"], "completed")
        output = console.getvalue()
        self.assertIn("敏感", output)
        for secret in ("test-only", "test.invalid", "Authorization"):
            self.assertNotIn(secret, output)
        records = [json.loads(line) for line in output.splitlines() if line.startswith('{"run_id"')]
        records = [record for record in records if record["run_id"] == run["run_id"]]
        self.assertEqual(len(records), 2)
        for number, record in enumerate(records, 1):
            self.assertEqual((record["run_id"], record["sequence"]), (run["run_id"], number))
            body = requests[number + 1]
            self.assertIn("previous question", str(body["messages"]))
            self.assertEqual((body["temperature"], body["top_k"]), (0, 3))
            for key in ("model", "messages", "tools", "temperature", "top_k"):
                expected = json.dumps(body[key], ensure_ascii=False).replace("test-only", "***")
                if key in ("messages", "tools"):
                    expected = expected.replace("3", "***")
                self.assertEqual(record["request"][key], json.loads(expected))

    def test_local_debug_flag(self):
        from app import serve

        script = Path(__file__).resolve().parents[3] / "scripts" / "dev.py"
        for flags in ([], ["--show-model-requests"]):
            with (self.subTest(flags=flags), patch("sys.argv", ["dev.py", "backend", "--start", *flags]),
                  patch("subprocess.run"), patch("subprocess.Popen") as launch):
                launch.return_value.__enter__.return_value.wait.return_value = 0
                with self.assertRaises(SystemExit) as result:
                    runpy.run_path(str(script), run_name="__main__")
                self.assertEqual(result.exception.code, 0)
                command = launch.call_args.args[0]
                self.assertEqual(command, ["uv", "run", "--no-sync", "python", "-m", "app.serve", *flags])
                with (patch("sys.argv", command[5:]), patch("app.bootstrap.create_app") as factory,
                      patch.object(serve, "AgentServer") as server):
                    serve.main()
                    self.assertEqual(factory.call_args.kwargs.get("debug_model_requests", False), bool(flags))
                    server.assert_called_once_with(factory.return_value, host="127.0.0.1", port=15002)

    def test_automatic_summary_uses_original_model_defaults(self):
        agent = application.agent.model_copy(deep=True)
        config = agent.chat_config.context_config
        config.trigger_ratio, config.reserve_ratio, config.context_buffer_ratio = 0.02, 0.005, 0
        business = replace(application, agent=agent, generation_defaults={"temperature": 0.2, "top_k": 1},
                           generation_extensions={"top_k": int})
        requests = []

        def respond(request):
            body = json.loads(request.content)
            requests.append(body)
            if body.get("tools"):
                summary = {key: "summary text" for key in ("task_overview", "current_state",
                           "important_discoveries", "next_steps", "context_to_preserve")}
                call = {"index": 0, "id": "summary", "type": "function",
                        "function": {"name": "generate_structured_output", "arguments": json.dumps(summary)}}
                return model_stream({"role": "assistant", "tool_calls": [call]}, "tool_calls")
            return model_stream({"content": "history " * 6000 if len(requests) == 1 else "ok"}, "stop")

        with with_model(respond, business=business) as client:
            first = ask(client)
            self.assertEqual(first["status"], "completed")
            self.assertEqual(ask(client, session_id=first["session_id"])["status"], "completed")
        initial, summary, followup = requests
        self.assertEqual(summary["tools"][0]["function"]["name"], "generate_structured_output")
        self.assertNotIn("temperature", summary)
        self.assertNotIn("top_k", summary)
        for body in (initial, followup):
            self.assertEqual(body["model"], summary["model"])
            self.assertEqual((body["temperature"], body["top_k"]), (0.2, 1))
        self.assertIn("summary text", str(followup["messages"]))

    def test_retry_after_restart(self):
        requests = []

        def respond(request):
            requests.append(json.loads(request.content))
            return model_stream({"content": "ok"}, "stop")

        with model_environment(respond, MODEL_GENERATION_PARAMS='{"temperature": 1}') as database:
            with TestClient(create_app(database=database)) as client:
                first = ask(client)
                self.assertEqual(first["status"], "completed")
            path = f"/api/runs/{first['run_id']}"
            with patch.dict(os.environ, OPENAI_API_KEY=""), TestClient(create_app(database=database)) as client:
                self.assertEqual(client.get(path).json()["status"], "completed")
                self.assertEqual(client.post("/api/runs", json={"input": "x"}).status_code, 503)
                self.assertEqual(client.post(path + "/retry").status_code, 503)
            os.environ["MODEL_GENERATION_PARAMS"] = '{"temperature": 0}'
            with TestClient(create_app(database=database)) as client:
                retry = client.post(path + "/retry").json()["run_id"]
                self.assertEqual(wait_run(client, retry)["status"], "completed")
        self.assertEqual([body["temperature"] for body in requests], [1, 0])
        for body in requests:
            self.assertIn("marker?", str([msg for msg in body["messages"] if msg["role"] == "user"]))

    def test_lazy_parameters_are_rejected_at_startup(self):
        class Nested(BaseModel):
            levels: Iterable[int]

        requests = []
        for annotation, value in (
            (Iterable[Thinking], [{"enabled": True, "other": 2}]),
            (Iterable[int], ["3"]),
            (Nested, {"levels": ["3"]}),
            (list[Nested], [{"levels": [3]}]),
        ):
            business = replace(application, generation_extensions={"thinking": annotation})
            with self.subTest(annotation=annotation):
                with self.assertRaisesRegex(ValueError, r"generation_extensions\.thinking"):
                    with with_model(requests.append, business=business,
                                    MODEL_GENERATION_PARAMS=json.dumps({"thinking": value})):
                        self.fail("lazy parameter declaration accepted")
                self.assertEqual(requests, [])

    def test_object_parameters_require_declared_fields(self):
        class OpenSettings(BaseModel):
            metadata: dict

        class PathSettings(BaseModel):
            enabled: bool = Field(validation_alias=AliasPath("options", "enabled"))

        for annotation, value in ((dict, {"unexpected": 3}), (list[dict], [{"more": 2}]),
                                  (PathSettings, {"options": {"enabled": True, "unknown": 3}}),
                                  (list, [{"more": 2}]), (OpenSettings, {"metadata": {"more": 2}}),
                                  (dict[str, int], {"more": 2}), (list[Thinking], [{"enabled": True, "more": 2}])):
            business = replace(application, generation_extensions={"thinking": annotation})
            with self.subTest(annotation=annotation), self.assertRaisesRegex(ValueError, "thinking"):
                with with_model(None, business=business, MODEL_GENERATION_PARAMS=json.dumps({"thinking": value})):
                    self.fail("undeclared object fields accepted")

        requests = []

        def respond(request):
            requests.append(json.loads(request.content))
            return model_stream({"content": "ok"}, "stop")

        business = replace(application, generation_extensions={"thinking": list[Thinking]})
        with with_model(respond, business=business, MODEL_GENERATION_PARAMS='{"thinking":[{"enabled":false}]}') as client:
            self.assertEqual(ask(client)["status"], "completed")
        self.assertEqual(requests[0]["thinking"], [{"enabled": False}])

    def test_invalid_extension_schema(self):
        with self.assertRaisesRegex(ValueError, "generation_extensions.top_k"), with_model(
            None, business=replace(application, generation_extensions={"top_k": "missing_type"})
        ):
            self.fail("invalid declaration accepted")
