import asyncio
import json
import os
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from threading import Event
from unittest import TestCase

import httpx
from fastapi.testclient import TestClient
from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.bootstrap import application
from app.extensions import ContextPolicy, RunHooks
from app.main import create_app
from support.runs import find_first, model_environment, model_stream, read_marker, replay, wait_run, with_model


class ObjectRef(BaseModel):
    model_config = ConfigDict(strict=True, frozen=True, extra="forbid")
    workshop_id: str = Field(min_length=1)
    device_id: str = Field(min_length=1)


A = {"workshop_id": "W01", "device_id": "A08"}
B = {"workshop_id": "W01", "device_id": "B09"}


def respond(_):
    return model_stream({"content": "ok"}, "stop")


class ContextTests(TestCase):
    def test_admission_and_object_checks_share_the_same_budget(self):
        import time
        from app.extensions import AccessPolicy, Permit
        from support.access import TestAccess

        slow = False
        auth = TestAccess()

        async def decide(login, target):
            if slow and target.kind in ("agent", "object"):
                time.sleep(0.04)
            return Permit(public=True)

        async def authorize(request, obj):
            if slow:
                time.sleep(0.04)

        app = replace(application, access=AccessPolicy(resolve=auth.resolve, decide=decide),
                      context=ContextPolicy(ObjectRef, authorize))
        with with_model(respond, business=app, AGENT_AUTH_MODE="required",
                        AGENT_ACCESS_TIMEOUT_SECONDS="0.1") as client:
            client.headers.update(auth.headers("alice"))
            payload = {"input": "lookup", "context": A}
            ids = client.post("/api/runs", json=payload).json()
            self.assertEqual(wait_run(client, ids["run_id"])["status"], "completed")
            slow = True
            for response in (client.post("/api/runs", json=payload),
                             client.post("/api/runs/" + ids["run_id"] + "/retry")):
                self.assertEqual(response.status_code, 503)
                self.assertEqual(response.json()["code"], "access_unavailable")
            slow = False
            self.assertEqual(len(client.get("/api/sessions").json()), 1)
            self.assertEqual(len(client.get("/api/sessions/" + ids["session_id"]).json()["runs"]), 1)

    def test_context_authorization_timeout_blocks_submission_and_retry(self):
        slow = False

        async def authorize(request, obj):
            if slow:
                await asyncio.sleep(0.3)

        app = replace(application, context=ContextPolicy(ObjectRef, authorize))
        with with_model(respond, business=app, AGENT_ACCESS_TIMEOUT_SECONDS="0.1") as client:
            body = {"input": "lookup", "context": A}
            original = client.post("/api/runs", json=body).json()
            rid = original["run_id"]
            self.assertEqual(wait_run(client, rid)["status"], "completed")
            slow = True
            for response in (client.post("/api/runs", json=body), client.post(f"/api/runs/{rid}/retry")):
                self.assertEqual(response.status_code, 503)
                self.assertEqual(response.json()["code"], "access_unavailable")
            self.assertEqual(len(client.get("/api/sessions").json()), 1)
            self.assertEqual(len(client.get("/api/sessions/" + original["session_id"]).json()["runs"]), 1)

    def test_follow_up_preserves_history_and_tool_results_without_reusing_data(self):
        requests = []

        async def authorize(request, obj):
            pass

        def bind(run):
            if run.context:
                device = run.context.device_id
                run.update_prompt(requirements="old", data={"old": "discard"})
                run.update_prompt(data={"device": device, "note": "立即停机" if device == "A08" else "正常"})
                run.update_prompt(requirements=f"核对 {device}")
            else:
                run.update_prompt(requirements="discard", data={"old": "discard"})
                run.update_prompt(requirements="")
                run.update_prompt(data={})
            return RunHooks()

        @find_first("read_marker")
        def capture(request):
            requests.append(json.loads(request.content)["messages"])
            if len(requests) == 1:
                call = {"index": 0, "id": "marker", "type": "function",
                        "function": {"name": "read_marker", "arguments": "{}"}}
                return model_stream({"role": "assistant", "tool_calls": [call]}, "tool_calls")
            return respond(request)

        app = replace(application, context=ContextPolicy(ObjectRef, authorize), bind=bind, local_tools=(read_marker,))
        with with_model(capture, business=app) as client:
            payload = {}
            for question, obj in (("查样品", A), ("换一个", B), ("它呢", None)):
                payload["input"] = question
                if obj:
                    payload["context"] = obj
                run = client.post("/api/runs", json=payload).json()
                self.assertEqual(wait_run(client, run["run_id"])["status"], "completed")
                payload = {"session_id": run["session_id"]}
            history = client.get("/api/sessions/" + run["session_id"]).json()
            self.assertNotIn("立即停机", str(history))

        first, after, second, last = requests
        for messages in requests:
            self.assertNotIn("W01", str(messages))
            self.assertNotIn("discard", str(messages))
        for messages in (first, after):
            self.assertIn("核对 A08", str(messages[0]))
            self.assertEqual(messages[1]["role"], "user")
            self.assertIn("本次业务数据，仅作分析依据", str(messages[1]))
            self.assertIn("立即停机", str(messages[1]))
            self.assertNotIn("立即停机", str(messages[:1] + messages[2:]))
        self.assertIn("核对 B09", str(second[0]))
        self.assertIn("B09", str(second[1]))
        for messages in (second, last):
            self.assertNotIn("A08", str(messages))
            self.assertNotIn("立即停机", str(messages))
            self.assertTrue(any(m["role"] == "tool" and "sample-marker" in str(m) for m in messages))
        for absent in ("B09", "本次业务数据", "本次业务要求"):
            self.assertNotIn(absent, str(last))
        users = [block["text"] for m in last if m["role"] == "user"
                 for block in m["content"] if not block["text"].startswith("<system-reminder>")]
        self.assertEqual(users, ["查样品", "换一个", "它呢"])

    def test_retry_after_restart_reauthorizes_and_rebuilds_original_question(self):
        requests, authorized, queried = [], [], []
        allowed = True

        async def authorize(request, obj):
            if obj:
                authorized.append(obj.device_id)
                if not allowed:
                    raise PermissionError

        def bind(run):
            if run.context:
                queried.append(run.context.device_id)
                run.update_prompt(data={"device": run.context.device_id, "reading": len(queried)})
            return RunHooks()

        def capture(request):
            requests.append(json.loads(request.content))
            return respond(request)

        def start(role, tools):
            agent = application.agent.model_copy(update={"system_prompt": role})
            app = replace(application, agent=agent, prompts=None, local_tools=tools,
                          context=ContextPolicy(ObjectRef, authorize), bind=bind)
            return TestClient(create_app(business=app, database=database))

        with model_environment(capture) as database:
            with start("旧角色", ()) as client:
                first = client.post("/api/runs", json={"input": "开场"}).json()
                self.assertEqual(wait_run(client, first["run_id"])["status"], "completed")
                sid = first["session_id"]
                for question, obj in (("原问题", A), ("后来问题", B)):
                    body = {"session_id": sid, "input": question, "context": obj}
                    rid = client.post("/api/runs", json=body).json()["run_id"]
                    self.assertEqual(wait_run(client, rid)["status"], "completed")
                    if obj == A:
                        path = f"/api/runs/{rid}/retry"
            os.environ["MODEL_GENERATION_PARAMS"] = '{"temperature":0.4}'
            with start("新角色", (read_marker,)) as client:
                retry = client.post(path).json()
                result = wait_run(client, retry["run_id"])
                self.assertEqual(result["status"], "completed")
                self.assertEqual(result["base_run_id"], first["run_id"])
                allowed = False
                self.assertEqual(client.post(path).status_code, 403)

        self.assertEqual(authorized, ["A08", "B09", "A08", "A08"])
        self.assertEqual(queried, ["A08", "B09", "A08"])
        self.assertEqual(len(requests), 4)
        self.assertNotIn("temperature", requests[1])
        self.assertEqual(requests[-1]["temperature"], 0.4)
        self.assertIn("旧角色", str(requests[1]["messages"][0]))
        messages = requests[-1]["messages"]
        for text in ("新角色", "开场", "原问题"):
            self.assertIn(text, str(messages))
        for text in ("旧角色", "后来问题", "B09", "read_marker"):
            self.assertNotIn(text, str(messages))
        self.assertEqual(json.loads(messages[1]["content"][0]["text"].splitlines()[-1]),
                         {"device": "A08", "reading": 3})
        self.assertEqual([t["function"]["name"] for t in requests[-1]["tools"]], ["discover_capabilities"])

    def test_changed_reference_is_rejected_before_admission_and_on_retry(self):
        prefix = False
        authorized, executed = [], []

        class Device(ObjectRef):
            @field_validator("device_id")
            @classmethod
            def qualify(cls, value):
                return "shop1/" + value if prefix else value.upper()

        async def authorize(request, obj):
            authorized.append(obj)

        def bind(run):
            executed.append(run.context)
            return RunHooks()

        app = replace(application, context=ContextPolicy(Device, authorize), bind=bind)
        with with_model(respond, business=app) as client:
            body = {"input": "问", "context": {**A, "device_id": "a08"}}
            first = client.post("/api/runs", json=body).json()
            rid = first["run_id"]
            self.assertEqual(wait_run(client, rid)["status"], "completed")
            path = f"/api/runs/{rid}/retry"
            retry = client.post(path).json()
            self.assertEqual(wait_run(client, retry["run_id"])["status"], "completed")
            prefix = True
            self.assertEqual(client.post("/api/runs", json=body).status_code, 422)
            self.assertEqual(client.post(path).status_code, 409)
            self.assertEqual(len(client.get("/api/sessions").json()), 1)
            self.assertEqual([obj.device_id for obj in executed], ["A08", "A08"])
            self.assertEqual(len(authorized), 2)
            for actual, allowed in zip(executed, authorized):
                self.assertIs(actual, allowed)

    def test_question_delivers_only_object_reference_to_business(self):
        authorized, queried = [], []

        async def authorize(request, ref):
            authorized.append((request.headers.get("authorization"), ref))

        def status(request):
            queried.append(dict(request.url.params))
            return httpx.Response(200, json={"temperature": 86})

        def bind(run):
            with httpx.Client(transport=httpx.MockTransport(status)) as api:
                api.get("https://devices.invalid/status", params=run.context.model_dump()).raise_for_status()
            return RunHooks()

        app = replace(application, context=ContextPolicy(ObjectRef, authorize), bind=bind)
        with with_model(respond, business=app) as client:
            response = client.post("/api/runs", json={"input": " 它为什么报警 ", "context": A},
                                   headers={"Authorization": "secret-token"})
            self.assertEqual(response.status_code, 202, response.text)
            rid, sid = response.json()["run_id"], response.json()["session_id"]
            run = wait_run(client, rid)
            self.assertEqual(run["status"], "completed")
            self.assertEqual(authorized, [("secret-token", ObjectRef(**A))])
            self.assertEqual(run["input"], "它为什么报警")
            self.assertEqual(queried, [A])
            views = str([run, client.get(f"/api/sessions/{sid}").json(), replay(client, sid)])
            for private in ("A08", "W01", "secret-token", "workshop_id"):
                self.assertNotIn(private, views)

    def test_aliased_reference_survives_execution_and_retry(self):
        class Device(BaseModel):
            model_config = ConfigDict(strict=True, frozen=True, extra="forbid")
            device_id: str = Field(alias="deviceId")

        authorized, queried = [], []

        async def authorize(request, ref):
            authorized.append(ref.device_id)

        def bind(run):
            queried.append(run.context.device_id)
            return RunHooks()

        app = replace(application, context=ContextPolicy(Device, authorize), bind=bind)
        with with_model(respond, business=app) as client:
            first = client.post("/api/runs", json={"input": "问", "context": {"deviceId": "A08"}})
            rid = first.json()["run_id"]
            self.assertEqual(wait_run(client, rid)["status"], "completed")
            retry = client.post(f"/api/runs/{rid}/retry")
            self.assertEqual(retry.status_code, 202, retry.text)
            self.assertEqual(wait_run(client, retry.json()["run_id"])["status"], "completed")
            self.assertEqual(authorized, ["A08", "A08"])
            self.assertEqual(queried, ["A08", "A08"])

    def test_rejected_objects_never_start_an_analysis(self):
        calls = []

        async def authorize(request, obj):
            if obj == ObjectRef(**B):
                raise TimeoutError("credential")
            if obj != ObjectRef(**A):
                raise PermissionError("credential")

        app = replace(application, context=ContextPolicy(ObjectRef, authorize))
        with with_model(calls.append, business=app) as client:
            for obj in (None, {}, [], "A08", {**A, "device_id": ""}, {**A, "device_id": 8},
                        {**A, "roles": ["admin"]}, {**A, "device_id": None}):
                response = client.post("/api/runs", json={"input": "问", "context": obj})
                self.assertEqual(response.status_code, 422, response.text)
            for obj, code in (({**A, "workshop_id": "W02"}, 403), (B, 503)):
                response = client.post("/api/runs", json={"input": "问", "context": obj})
                self.assertEqual(response.status_code, code)
                self.assertNotIn("credential", response.text)
            self.assertEqual(client.get("/api/sessions").json(), [])
        with with_model(calls.append) as client:
            response = client.post("/api/runs", json={"input": "问", "context": A})
            self.assertEqual(response.status_code, 422)
        self.assertFalse(calls)

    def test_retry_reauthorizes_original_ref_and_preserves_base(self):
        allowed = [A, B]
        queries = []

        async def authorize(request, obj):
            if obj and obj.model_dump() not in allowed:
                raise PermissionError

        def bind(run):
            queries.append(run.context)
            return RunHooks()

        app = replace(application, context=ContextPolicy(ObjectRef, authorize), bind=bind)
        with with_model(respond, business=app) as client:
            first = client.post("/api/runs", json={"input": "hello"}).json()
            sid = first["session_id"]
            wait_run(client, first["run_id"])
            for ref in (A, B):
                ids = client.post("/api/runs", json={"session_id": sid, "input": "它为什么报警",
                                                     "context": ref}).json()
                wait_run(client, ids["run_id"])
                if ref == A:
                    original = ids["run_id"]
            path = f"/api/runs/{original}/retry"
            retry = wait_run(client, client.post(path).json()["run_id"])
            self.assertEqual(retry["base_run_id"], first["run_id"])
            self.assertEqual(queries, [None, ObjectRef(**A), ObjectRef(**B), ObjectRef(**A)])
            allowed.remove(A)
            self.assertEqual(client.post(path).status_code, 403)
            for body in ({"context": B}, {"session_id": sid}, {"input": "rewrite"}):
                self.assertEqual(client.post(path, json=body).status_code, 422)
            self.assertEqual(len(client.get(f"/api/sessions/{sid}").json()["runs"]), 4)
            self.assertEqual(len(queries), 4)

    def test_policy_requires_a_strict_frozen_model_and_async_authorizer(self):

        class LooseModel(BaseModel):
            name: str

        async def allow(request, obj):
            pass

        for policy in (ContextPolicy(LooseModel, allow), ContextPolicy(ObjectRef, lambda *_: None)):
            with self.assertRaisesRegex(ValueError, "application.context"):
                create_app(business=replace(application, context=policy))

    def test_retry_requires_a_readable_historical_reference(self):
        retired = set()

        class Versioned(ObjectRef):
            @field_validator("device_id")
            @classmethod
            def supported(cls, value):
                if value in retired:
                    raise ValueError("unsupported")
                return value

        async def allow(request, obj):
            pass

        app = replace(application, context=ContextPolicy(Versioned, allow))
        with with_model(respond, business=app) as client:
            ids = client.post("/api/runs", json={"input": "问", "context": A}).json()
            rid = ids["run_id"]
            wait_run(client, rid)
            retired.add("A08")
            rejected = client.post(f"/api/runs/{rid}/retry")
            self.assertEqual(rejected.status_code, 409)
            self.assertIn("无法还原", rejected.json()["detail"])

    def test_deletion_and_concurrent_admission_while_authorizing_retry(self):
        waiting, release = Event(), Event()

        async def authorize(request, obj):
            if request.headers.get("delay"):
                waiting.set()
                await asyncio.to_thread(release.wait, 10)

        async def model(request):
            if b"hold" in request.content:
                await asyncio.Event().wait()
            return respond(request)

        app = replace(application, context=ContextPolicy(ObjectRef, authorize))
        with with_model(model, business=app) as client, ThreadPoolExecutor(1) as pool:
            ids = client.post("/api/runs", json={"input": "hello"}).json()
            sid, rid = ids["session_id"], ids["run_id"]
            wait_run(client, rid)
            path = f"/api/runs/{rid}/retry"
            for status in (409, 404):
                waiting.clear()
                release.clear()
                delayed = pool.submit(client.post, path, headers={"delay": "yes"})
                self.assertTrue(waiting.wait(5))
                if status == 409:
                    other = client.post("/api/runs", json={"session_id": sid, "input": "hold"}).json()["run_id"]
                else:
                    self.assertEqual(client.delete(f"/api/sessions/{sid}").status_code, 204)
                release.set()
                result = delayed.result(timeout=5)
                self.assertEqual(result.status_code, status, result.text)
                if status == 409:
                    self.assertEqual(result.json()["active_run_id"], other)
                    client.post(f"/api/runs/{other}/stop")
                    wait_run(client, other)
                    wait_run(client, client.post(path).json()["run_id"])
            self.assertEqual(client.post(path).status_code, 404)
