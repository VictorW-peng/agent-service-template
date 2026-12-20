import os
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
    def test_startup_requires_identity_before_opening_storage(self):
        def no_database():
            self.fail("opened storage before checking identity")

        with patch.dict(os.environ):
            os.environ.pop("AGENT_AUTH_MODE", None)
            for storage in ("", "postgresql+asyncpg://test.invalid/unused"):
                os.environ["POSTGRESQL_DATABASE_URL"] = storage
                with self.assertRaisesRegex(ValueError, "application.access"):
                    with TestClient(create_app(database=no_database)):
                        pass
            for mode in ("", "test", "Development"):
                os.environ["AGENT_AUTH_MODE"] = mode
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

        @router.get("/profile")
        async def profile(request: Request):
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
