import asyncio
import json
from contextlib import aclosing
from dataclasses import replace
from threading import Event
from unittest import TestCase

from agentscope.agent import Agent
from agentscope.message import SystemMsg, UserMsg
from agentscope.middleware import MiddlewareBase

from app.bootstrap import application
from app.extensions import RunHooks, run_for
from support.runs import find_first, model_stream, read_marker, replay, wait_run, with_model


class ExtensionTests(TestCase):
    def test_invalid_retention_declarations_fail_before_first_request(self):
        from app.extensions import Keep, ToolResultRule
        from .test_structured_results import CHECKLIST

        with self.assertRaises(ValueError):
            Keep(scope="device", fields=("/id",))
        keep = Keep(scope="session", fields=("/id",))
        with self.assertRaises(ValueError):
            ToolResultRule(retain=(keep, keep))
        for bad in (Keep(scope="session", each="/title", fields=("",)),
                    Keep(scope="object", each="/items", fields=("/name",), evidence=("/missing",)),
                    Keep(scope="session", fields=("/items/bad",))):
            app = replace(application, output_types=(replace(CHECKLIST, retain=(bad,)),))
            with self.assertRaises(ValueError), with_model(None, business=app):
                self.fail("Invalid output path accepted")

    def test_malformed_system_messages_fail_before_sending(self):
        requests = []

        class ChangeMessages(MiddlewareBase):
            async def on_model_call(self, agent, input_kwargs, next_handler):
                messages = input_kwargs["messages"]
                return await next_handler(messages=messages[1:] if drop else [*messages, messages[0]])

        def respond(request):
            requests.append(request)
            return model_stream({"content": "unexpected"}, "stop")

        business = replace(application, bind=lambda run: RunHooks(middlewares=(ChangeMessages(),)))
        with with_model(respond, business=business) as client:
            for drop in (True, False):
                with self.subTest(drop=drop):
                    rid = client.post("/api/runs", json={"input": "user question"}).json()["run_id"]
                    self.assertEqual(wait_run(client, rid)["status"], "failed")
                    self.assertEqual(requests, [])

    def test_bound_middleware_is_reused_for_reasoning_only_within_one_attempt(self):
        bound, agents, requests = [], [], []
        waiting = Event()
        lookups = []

        class Analysis(Agent):
            async def reply_stream(self, **kwargs):
                run = run_for(self)
                agents.append((self, run))
                async with aclosing(super().reply_stream(**kwargs)) as stream:
                    async for event in stream:
                        yield event

        def bind(run):
            bound.append(run)

            class Hint(MiddlewareBase):
                async def on_reply(self, agent, input_kwargs, next_handler):
                    lookups.append(run.run_id)
                    data = {"value": run.run_id}
                    run.update_prompt(requirements="before lookup", data=data)
                    data.clear()
                    async with aclosing(next_handler(**input_kwargs)) as stream:
                        async for event in stream:
                            yield event

                async def on_model_call(self, agent, input_kwargs, next_handler):
                    if any(b.type == "tool_result" and b.name == "read_marker"
                           for b in input_kwargs["messages"][-1].content):
                        run.update_prompt(requirements="after lookup")
                    return await next_handler(**input_kwargs)

                async def on_system_prompt(self, agent, current_prompt):
                    return f"{current_prompt}\nanalysis={run.run_id}"

                async def list_tools(self):
                    raise AssertionError("middleware cannot register extra tools")

            return RunHooks(middlewares=(Hint(),))

        @find_first("read_marker")
        async def respond(request):
            body = json.loads(request.content)
            requests.append(body)
            if len(requests) == 1:
                call = {"index": 0, "id": "marker", "type": "function",
                        "function": {"name": "read_marker", "arguments": "{}"}}
                return model_stream({"role": "assistant", "tool_calls": [call]}, "tool_calls")
            if len(requests) == 2:
                waiting.set()
                await asyncio.Event().wait()
            return model_stream({"content": "ok"}, "stop")

        app = replace(application, agent_cls=Analysis, bind=bind, local_tools=(read_marker,))
        with with_model(respond, business=app) as client:
            first = client.post("/api/runs", json={"input": "inspect"}).json()
            rid, sid = first["run_id"], first["session_id"]
            self.assertTrue(waiting.wait(8))
            other = client.post("/api/runs", json={"input": "other"}).json()["run_id"]
            self.assertEqual(wait_run(client, other)["answer"], "ok")
            self.assertEqual(client.post(f"/api/runs/{rid}/stop").status_code, 202)
            self.assertEqual(wait_run(client, rid)["status"], "stopped")
            retry = client.post(f"/api/runs/{rid}/retry").json()["run_id"]
            self.assertEqual(wait_run(client, retry)["status"], "completed")
            history = client.get(f"/api/sessions/{sid}").json()["runs"]
            self.assertEqual([r["status"] for r in history], ["stopped", "completed"])
            follow = client.post("/api/runs", json={"input": "again", "session_id": sid}).json()["run_id"]
            self.assertEqual(wait_run(client, follow)["base_run_id"], retry)

        self.assertEqual([r.run_id for r in bound], [rid, other, retry, follow])
        self.assertEqual(lookups, [rid, other, retry, follow])
        for i, body in enumerate(requests):
            prompt = body["messages"][0]["content"][0]["text"]
            headings = ["以下是平台固定规则", "你是服务于半导体制造企业的企业智能助手",
                        "## 数据与证据", "## 本次运行上下文", "analysis=",
                        "本次业务要求", "运行环境", "可用能力"]
            offsets = [prompt.index(h) for h in headings]
            self.assertEqual(offsets, sorted(offsets))
            self.assertIn("after lookup" if i == 1 else "before lookup", prompt)
            self.assertNotIn("before lookup" if i == 1 else "after lookup", prompt)
        retried = bound[2]
        self.assertEqual((retried.input, retried.session_id, retried.retry_of_run_id, retried.original_run_id),
                         ("inspect", sid, rid, rid))
        self.assertEqual([id(r) for _, r in agents], list(map(id, bound)))
        for agent, _ in agents:
            with self.assertRaises(RuntimeError):
                run_for(agent)
        for body, marker in zip(requests, [rid, rid, other, retry, follow], strict=True):
            self.assertIn(marker, str(body["messages"][1]))
            messages = str(body["messages"])
            self.assertIn(f"analysis={marker}", messages)
            self.assertEqual(messages.count("analysis="), 1)
            expected = ["read_marker", "discover_capabilities"] if marker == rid else ["discover_capabilities"]
            self.assertEqual([t["function"]["name"] for t in body["tools"]], expected)
        self.assertIn("inspect", str(requests[-1]["messages"]))

    def test_token_budget_includes_temporary_data_only_for_complete_input(self):
        counts = []

        class Estimate(MiddlewareBase):
            async def on_reply(self, agent, input_kwargs, next_handler):
                question = UserMsg("user", "hello")
                messages = [SystemMsg("system", "role"), question]
                for data in ({}, {"note": "a" * 8000}, {}):
                    run_for(agent).update_prompt(data=data)
                    counts.append((await agent.model.count_tokens(messages, []),
                                   await agent.model.count_tokens([question], [])))
                async with aclosing(next_handler(**input_kwargs)) as stream:
                    async for event in stream:
                        yield event

        app = replace(application, bind=lambda run: RunHooks(middlewares=(Estimate(),)))
        with with_model(lambda _: model_stream({"content": "ok"}, "stop"), business=app) as client:
            rid = client.post("/api/runs", json={"input": "hi"}).json()["run_id"]
            self.assertEqual(wait_run(client, rid)["status"], "completed")
        before, loaded, cleared = counts
        self.assertGreater(loaded[0], before[0] + 1000)
        self.assertEqual(before[1], loaded[1])
        self.assertEqual(before, cleared)

    def test_exception_after_reply_end_keeps_answer_but_fails_the_run(self):
        class Reject(MiddlewareBase):
            async def on_reply(self, agent, input_kwargs, next_handler):
                async with aclosing(next_handler(**input_kwargs)) as stream:
                    async for event in stream:
                        yield event
                raise RuntimeError("private reason")

        app = replace(application, bind=lambda run: RunHooks(middlewares=(Reject(),)))
        with (self.assertLogs("as", level="ERROR") as sdk,
              self.assertLogs("app.framework.runtime.observation_log") as logs,
              with_model(lambda _: model_stream({"content": "visible"}, "stop"), business=app) as client):
            ids = client.post("/api/runs", json={"input": "test"}).json()
            result = wait_run(client, ids["run_id"])
            self.assertEqual((result["status"], result["answer"]), ("failed", "visible"))
            history = client.get(f"/api/sessions/{ids['session_id']}").json()
            events = replay(client, ids["session_id"])
        self.assertNotIn("private reason", str((result, history, events, sdk.output, logs.output)))
        self.assertIn("stage=reply", str(sdk.output))
        records = [json.loads(record.getMessage()) for record in logs.records]
        self.assertTrue(any(item.get("reason") == "agent_error" and item.get("stage") == "execute"
                            and item["run_id"] == ids["run_id"] for item in records))
        self.assertNotIn("RuntimeError", str(logs.output))

    def test_subclass_cannot_drop_service_bindings(self):
        class Broken(Agent):
            def __init__(self, **kwargs):
                kwargs.pop("toolkit")
                super().__init__(**kwargs)

        with with_model(lambda _: model_stream({"content": "unexpected"}, "stop"),
                        business=replace(application, agent_cls=Broken)) as client:
            rid = client.post("/api/runs", json={"input": "test"}).json()["run_id"]
            self.assertEqual(wait_run(client, rid)["status"], "failed")

    def test_invalid_agent_or_bind_fails_at_startup(self):
        from app.main import create_app

        async def deferred(run):
            return RunHooks()

        for key, value in (("agent_cls", object), ("agent_cls", 1), ("bind", deferred), ("bind", lambda: None)):
            with self.subTest(key=key, value=value), self.assertRaisesRegex(ValueError, f"app.business.application.{key}"):
                create_app(business=replace(application, **{key: value}))
