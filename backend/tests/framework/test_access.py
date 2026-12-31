import asyncio
import os
import tempfile
from dataclasses import replace
from unittest import TestCase
from unittest.mock import patch

from fastapi import APIRouter, Request
from fastapi.testclient import TestClient

from app.bootstrap import application
from app.main import create_app
from support.access import TestAccess
from support.runs import model_stream, wait_run, with_model


class AccessTests(TestCase):
    def test_no_model_still_checks_ownership_and_context(self):
        from app.extensions import ContextPolicy
        from pydantic import BaseModel

        class Context(BaseModel, frozen=True, strict=True, extra="forbid"):
            allowed: bool

        async def authorize(request, context):
            if context and not context.allowed:
                raise PermissionError

        auth = TestAccess()
        failing = False

        async def decide(login, target):
            if target.kind == "object" and failing:
                raise TimeoutError()
            return await auth.decide(login, target)

        app = replace(application, access=replace(auth.policy, decide=decide), context=ContextPolicy(Context, authorize))
        with tempfile.TemporaryDirectory() as folder:
            opts = dict(business=app, default_storage=True, AGENT_WORKSPACE_DIR=folder, AGENT_AUTH_MODE="required")
            with with_model(lambda _: model_stream({"content": "visible"}, "stop"), **opts) as client:
                client.headers.update(auth.headers("alice"))
                ids = client.post("/api/runs", json={"input": "saved", "context": {"allowed": True}}).json()
                self.assertEqual(wait_run(client, ids["run_id"])["status"], "completed")
            with with_model(None, **opts, OPENAI_MODEL="") as client:
                for identity in (auth.headers("alice"), {"Cookie": "session=web-alice"}):
                    snapshot = client.get("/api/sessions/" + ids["session_id"], headers=identity).json()
                    for status, code in ((403, "object_denied"), (503, "access_unavailable"),
                                         (503, "model_not_configured")):
                        failing = code == "access_unavailable"
                        auth.denied = {("alice", "object")} if status == 403 else set()
                        for path, data in (("/api/runs", {"input": "new", "context": {"allowed": True}}),
                                           ("/api/runs/" + ids["run_id"] + "/retry", None)):
                            response = client.post(path, headers=identity, json=data)
                            self.assertEqual((response.status_code, response.json()["code"]), (status, code))
                    self.assertEqual(client.get("/api/sessions/" + ids["session_id"], headers=identity).json(), snapshot)
                for identity in (auth.headers("bob"), {"Cookie": "session=web-bob"}):
                    for path in ("/api/sessions/" + ids["session_id"], "/api/runs/" + ids["run_id"]):
                        self.assertEqual(client.get(path, headers=identity).status_code, 404)
                    response = client.post("/api/runs", headers=identity,
                                           json={"session_id": ids["session_id"], "input": "follow"})
                    self.assertEqual(response.status_code, 404)
                    response = client.post("/api/runs/" + ids["run_id"] + "/retry", headers=identity)
                    self.assertEqual(response.status_code, 404)
                    response = client.post("/api/runs", headers=identity,
                                           json={"input": "new", "context": {"allowed": False}})
                    self.assertEqual(response.status_code, 403)

    def test_startup_requires_identity_before_opening_storage(self):
        from app.framework.config import settings

        def no_database():
            self.fail("opened storage before checking identity")

        self.assertEqual(settings.auth_mode({}), "required")
        for env in ("test", "production", "local"):
            for storage in ("sqlite", "postgresql"):
                with self.subTest(env=env, storage=storage), patch.dict(os.environ, APP_ENV=env, DATABASE_TYPE=storage):
                    if env == "local":
                        os.environ["AGENT_AUTH_MODE"] = "required"
                    else:
                        os.environ.pop("AGENT_AUTH_MODE", None)
                    with self.assertRaisesRegex(ValueError, r"application\.access"):
                        with TestClient(create_app(database=no_database)):
                            pass

        for mode in ("", "test", "Development"):
            with self.subTest(mode=mode), patch.dict(os.environ, APP_ENV="local", AGENT_AUTH_MODE=mode):
                with self.assertRaisesRegex(ValueError, "AGENT_AUTH_MODE"):
                    with TestClient(create_app(database=no_database)):
                        pass

    def test_policy_declarations_checked_at_startup(self):
        from app.extensions import AccessPolicy

        async def resolve(request):
            return None

        async def decide(login, target):
            return None

        policy = AccessPolicy(resolve=resolve, decide=decide)
        for invalid in (True, replace(policy, resolve=decide), replace(policy, decide=resolve),
                        replace(policy, resolve=lambda request: None), replace(policy, decide=lambda *_: True)):
            with self.subTest(invalid=invalid), self.assertRaisesRegex(ValueError, "application.access"):
                create_app(business=replace(application, access=invalid))
        business = replace(application, access=policy)
        with patch.dict(os.environ, AGENT_AUTH_MODE="required"):
            with self.assertRaisesRegex(ValueError, "debug_model_requests"):
                with TestClient(create_app(business=business, debug_model_requests=True)):
                    pass
            for key in ("AGENT_ACCESS_TIMEOUT_SECONDS", "AGENT_ACCESS_RECHECK_SECONDS"):
                with patch.dict(os.environ, {key: "inf"}), self.assertRaisesRegex(ValueError, key):
                    with TestClient(create_app(business=business)):
                        pass

    def test_business_request_exposes_only_one_authenticated_principal(self):
        from app.extensions import principal_for

        auth = TestAccess()
        router = APIRouter()
        reads = []
        retained = []

        @router.get("/profile")
        async def profile(request: Request):
            retained.append(request)
            reads.append(principal_for(request))
            return principal_for(request).user_id

        business = replace(application, access=auth.policy, router=router)
        path = "/api/business/profile"
        with with_model(None, business=business, AGENT_AUTH_MODE="required") as client:
            self.assertEqual(client.get("/api/health").status_code, 200)
            self.assertEqual(auth.resolutions, 0)
            for headers in ({}, {"Authorization": "expired"}, {"Authorization": "service"}, {"X-User": "alice"}):
                self.assertEqual(client.get(path, headers=headers).status_code, 401)
            auth.denied.add(("alice", "app"))
            self.assertEqual(client.get(path, headers=auth.headers("alice")).status_code, 403)
            self.assertEqual(reads, [])
            auth.denied.clear()
            auth.denied.add(("alice", "agent"))
            for headers in ({"Cookie": "session=web-alice"}, auth.headers("alice")):
                response = client.get(path, headers={**headers, "X-User": "bob"})
                self.assertEqual(response.json(), "alice")
            with self.assertRaises(RuntimeError):
                principal_for(retained[-1])
            self.assertEqual(auth.resolutions, 7)
            self.assertEqual([target.kind for _, target in auth.calls], ["app"] * 3)

    def test_each_assistant_request_requires_both_grants_even_after_prior_success(self):
        calls = []

        def model(request):
            calls.append(request)
            return model_stream({"content": "private-result"}, "stop")

        auth = TestAccess()
        with with_model(model, business=replace(application, access=auth.policy), AGENT_AUTH_MODE="required") as client:
            for headers in ({}, {"Authorization": "expired"}, {"Authorization": "service"}, {"X-User": "alice"}):
                self.assertEqual(client.post("/api/runs", json={"input": "bad"}, headers=headers).status_code, 401)
            client.headers.update(auth.headers("alice"))
            self.assertEqual(client.get("/api/sessions").json(), [])
            self.assertEqual(calls, [])
            self.assertEqual(client.get("/api/app").status_code, 200)
            self.assertEqual([t.kind for _, t in auth.calls], ["app", "agent"] * 2)
            ids = client.post("/api/runs", json={"input": "private-question"}).json()
            rid, sid = ids["run_id"], ids["session_id"]
            self.assertEqual(wait_run(client, rid)["status"], "completed")
            before = len(calls)
            for grant in ("app", "agent"):
                auth.denied = {("alice", grant)}
                for method, path, options in (
                    ("GET", "/app", {}), ("GET", "/sessions", {}), ("GET", f"/sessions/{sid}", {}),
                    ("GET", f"/runs/{rid}", {}), ("GET", f"/sessions/{sid}/events?after={sid}:0", {}),
                    ("GET", f"/sessions/{sid}/events?live=1", {"headers": {"Last-Event-ID": f"{sid}:0"}}),
                    ("POST", "/runs", {"json": {"input": "new"}}),
                    ("POST", "/runs", {"json": {"input": "again", "session_id": sid}}),
                    ("POST", f"/runs/{rid}/retry", {}), ("POST", f"/runs/{rid}/stop", {}),
                    ("DELETE", f"/sessions/{sid}", {}),
                ):
                    response = client.request(method, "/api" + path, **options)
                    self.assertEqual(response.status_code, 403, path)
                    self.assertEqual(response.json()["code"], "access_denied")
                    self.assertNotIn("private-", response.text)
            auth.denied.clear()
            self.assertEqual(len(client.get(f"/api/sessions/{sid}").json()["runs"]), 1)
            self.assertEqual(len(calls), before)

    def test_stale_viewer_cannot_read_or_write_for_a_new_login(self):
        auth = TestAccess()
        calls = []
        with with_model(calls.append, business=replace(application, access=auth.policy),
                        AGENT_AUTH_MODE="required") as client:
            first = client.get("/api/app", headers=auth.headers("alice"))
            key = first.json()["viewer_key"]
            self.assertEqual(first.headers["cache-control"], "no-store")
            self.assertNotIn("alice", first.text)
            self.assertEqual(client.get("/api/app", headers=auth.headers("alice")).json()["viewer_key"], key)
            viewer = {"X-Chat-Viewer": key}
            self.assertEqual(client.get("/api/sessions", headers=viewer).status_code, 401)
            client.headers.update(auth.headers("bob"))
            self.assertNotEqual(client.get("/api/app").json()["viewer_key"], key)
            for response in (client.get("/api/sessions", headers=viewer),
                             client.post("/api/runs", headers=viewer, json={"input": "stale"})):
                self.assertEqual(response.status_code, 409)
                self.assertEqual(response.json()["code"], "viewer_changed")
                self.assertEqual(response.headers["cache-control"], "no-store")
            self.assertEqual(client.get("/api/sessions").json(), [])
            self.assertEqual(calls, [])

    def test_invalid_payload_never_echoes_user_content_or_overrides_identity(self):
        from app.extensions import ContextPolicy, principal_for
        from pydantic import BaseModel, ConfigDict

        class Reference(BaseModel):
            model_config = ConfigDict(strict=True, frozen=True, extra="forbid")
            user_id: str

        observed = []
        calls = []

        async def authorize(request, context):
            observed.append(principal_for(request).user_id)
            if context.user_id != observed[-1]:
                raise PermissionError("private-exception")

        auth = TestAccess()
        business = replace(application, access=auth.policy, context=ContextPolicy(Reference, authorize))
        with with_model(calls.append, business=business, AGENT_AUTH_MODE="required") as client:
            client.headers.update({**auth.headers("alice"), "X-User": "bob"})
            for body in ({"input": "private-question", "user_id": "private-bob"},
                         {"input": "private-question", "context": {"private-field": "private-content"}},
                         {"input": {"token": "private-token"}}):
                response = client.post("/api/runs", json=body)
                self.assertEqual(response.status_code, 422)
                self.assertNotIn("private-", response.text)
            response = client.post("/api/runs", json={"input": "act as bob", "context": {"user_id": "bob"}})
            self.assertEqual(response.status_code, 403)
            self.assertNotIn("private-", response.text)
            self.assertEqual(observed, ["alice"])
            self.assertEqual(client.get("/api/sessions").json(), [])
            self.assertEqual(calls, [])

    def test_auth_failures_are_classified_without_leaking_secrets(self):
        from app.extensions import AccessPolicy, Login, Principal

        auth = TestAccess()
        calls = []

        async def fail():
            if outcome == "timeout":
                await asyncio.Event().wait()
            if isinstance(outcome, Exception):
                raise outcome
            return outcome

        async def resolve(request):
            return await fail() if stage == "resolve" else await auth.resolve(request)

        async def decide(login, target):
            return await fail() if stage == "decide" else await auth.decide(login, target)

        business = replace(application, access=AccessPolicy(resolve=resolve, decide=decide))
        with with_model(calls.append, business=business, AGENT_AUTH_MODE="required",
                        AGENT_ACCESS_TIMEOUT_SECONDS="0.1") as client:
            client.headers.update(auth.headers("alice"))
            for stage in ("resolve", "decide"):
                invalid = ["timeout", True, ValueError("private-raw"), PermissionError("private-secret")]
                if stage == "resolve":
                    invalid.extend(Login(principal=Principal(user_id=value)) for value in (
                        "", " alice", "alice ", "a\x00b", "a" * 256))
                for outcome in invalid:
                    with self.subTest(stage=stage, outcome=outcome), self.assertLogs(level="WARNING") as captured:
                        response = client.post("/api/runs", json={"input": "private-question"})
                        status = (401 if stage == "resolve" else 403) if isinstance(outcome, PermissionError) else 503
                        self.assertEqual(response.status_code, status)
                        code = {401: "unauthenticated", 403: "access_denied", 503: "access_unavailable"}[status]
                        self.assertEqual(response.json()["code"], code)
                        logs = "\n".join(captured.output)
                        self.assertIn(code, logs)
                        self.assertNotIn("private-", logs + response.text)
                        self.assertNotIn("alice", logs + response.text)
            self.assertEqual(calls, [])

    def test_raw_business_routes_cannot_bypass_admission(self):
        from fastapi.responses import JSONResponse

        router = APIRouter()

        async def report(request):
            return JSONResponse({"result": "sensitive"})

        router.add_route("/report", report, methods=["GET"])
        auth = TestAccess()
        business = replace(application, router=router, access=auth.policy)
        with with_model(None, business=business, AGENT_AUTH_MODE="required") as client:
            self.assertEqual(client.get("/api/business/report").status_code, 401)
            self.assertEqual(client.get("/api/business/report", headers=auth.headers("alice")).status_code, 200)

    def test_local_example_selects_a_fixed_identity_independent_of_storage(self):
        from app.framework.config.environment import read_example
        from app.framework.config.paths import ROOT

        example = read_example(ROOT)
        self.assertEqual(example["AGENT_AUTH_MODE"], "development")
        self.assertIsNone(application.access)
        auth = TestAccess()
        auth.denied.add(("local", "agent"))
        for storage in ("sqlite", "postgresql"):
            with with_model(None, business=replace(application, access=auth.policy),
                            DATABASE_TYPE=storage, AGENT_AUTH_MODE=example["AGENT_AUTH_MODE"]) as client:
                self.assertEqual(client.get("/api/app", headers=auth.headers("bob")).status_code, 403)
        self.assertEqual(auth.resolutions, 0)
        self.assertEqual([login.principal.user_id for login, _ in auth.calls], ["local"] * 4)

        with with_model(lambda _: model_stream({"content": "ok"}, "stop"),
                        default_storage=True, AGENT_AUTH_MODE=example["AGENT_AUTH_MODE"]) as client:
            ids = client.post("/api/runs", json={"input": "test"}).json()
            self.assertEqual(wait_run(client, ids["run_id"])["status"], "completed")

    def test_late_login_and_admission_cannot_create_a_run(self):
        import time
        from unittest.mock import AsyncMock

        from app.extensions import AccessPolicy, Permit

        auth = TestAccess()
        model = AsyncMock()

        async def resolve(request):
            if stage == "login":
                time.sleep(0.06)
            return await auth.resolve(request)

        async def decide(login, target):
            if stage == "batch":
                time.sleep(0.025)
            if target.kind == "agent" and stage == "blocking":
                time.sleep(0.06)
            if target.kind == "agent" and stage == "cancel":
                try:
                    await asyncio.Event().wait()
                except asyncio.CancelledError:
                    return Permit()
            return Permit()

        policy = AccessPolicy(resolve=resolve, decide=decide)
        with with_model(model, business=replace(application, access=policy), AGENT_AUTH_MODE="required",
                        AGENT_ACCESS_TIMEOUT_SECONDS="0.04") as client:
            client.headers.update(auth.headers("alice"))
            for stage in ("login", "blocking", "cancel", "batch"):
                with self.subTest(stage=stage):
                    response = client.post("/api/runs", json={"input": "late"})
                    self.assertEqual(response.status_code, 503)
                    self.assertEqual(response.json()["code"], "access_unavailable")
            stage = "ok"
            self.assertEqual(client.get("/api/sessions").json(), [])
            model.assert_not_called()
