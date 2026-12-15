import asyncio
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from threading import Event
from unittest import TestCase

import httpx
from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.bootstrap import application
from app.extensions import ContextPolicy, RunHooks
from support.runs import model_stream, replay, wait_run, with_model


class ObjectRef(BaseModel):
    model_config = ConfigDict(strict=True, frozen=True, extra="forbid")
    workshop_id: str = Field(min_length=1)
    device_id: str = Field(min_length=1)


A = {"workshop_id": "W01", "device_id": "A08"}
B = {"workshop_id": "W01", "device_id": "B09"}


def respond(_):
    return model_stream({"content": "ok"}, "stop")


class ContextTests(TestCase):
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
        from app.main import create_app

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
