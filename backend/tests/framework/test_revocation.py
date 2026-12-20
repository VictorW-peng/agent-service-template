"""An in-use object can be revoked without losing other conversations."""
import asyncio
from dataclasses import replace
from threading import Event
from unittest import TestCase

from pydantic import BaseModel, ConfigDict

from app.bootstrap import application
from app.extensions import ContextPolicy, RunHooks
from support.access import TestAccess
from support.runs import model_stream, wait_run, with_model


class Device(BaseModel):
    model_config = ConfigDict(strict=True, frozen=True, extra="forbid")
    device: str


class RevocationTests(TestCase):
    def test_revoked_queue_claim_is_withdrawn_before_the_first_model_call(self):
        from unittest.mock import AsyncMock, patch

        auth = TestAccess()
        queued, withdrawn = Event(), Event()

        async def enqueue(*args):
            queued.set()
            return {"id": "pending"}

        async def withdraw(*args):
            self.assertEqual(args[-1], "pending")
            withdrawn.set()

        model = AsyncMock()
        sdk = "app.framework.agentscope.service."
        with with_model(model, business=replace(application, access=auth.policy),
                        AGENT_AUTH_MODE="required", AGENT_ACCESS_RECHECK_SECONDS="0.1") as client, \
             patch(sdk + "enqueue_chat_input", enqueue), patch(sdk + "delete_chat_input", withdraw):
            client.headers.update(auth.headers("alice"))
            rid = client.post("/api/runs", json={"input": "queued"}).json()["run_id"]
            self.assertTrue(queued.wait(4))
            auth.denied.add(("alice", "agent"))
            self.assertTrue(withdrawn.wait(3))
            auth.denied.clear()
            self.assertEqual(wait_run(client, rid)["error_code"], "access_revoked")
            model.assert_not_called()

    def test_current_request_observing_lost_admission_interrupts_only_that_login(self):
        auth = TestAccess()
        started, cancelled = Event(), Event()

        async def model(request):
            if b"first-user" in request.content:
                started.set()
                try:
                    await asyncio.Event().wait()
                finally:
                    cancelled.set()
            return model_stream({"content": "other-user"}, "stop")

        with with_model(model, business=replace(application, access=auth.policy),
                        AGENT_AUTH_MODE="required", AGENT_ACCESS_RECHECK_SECONDS="60") as client:
            alice, bob = auth.headers("alice"), auth.headers("bob")
            client.headers.update(alice)
            rid = client.post("/api/runs", json={"input": "first-user"}).json()["run_id"]
            self.assertTrue(started.wait(5))
            auth.denied.add(("alice", "agent"))
            self.assertEqual(client.get("/api/app").status_code, 403)
            self.assertTrue(cancelled.wait(2))
            other = client.post("/api/runs", headers=bob, json={"input": "second-user"}).json()
            client.headers.update(bob)
            self.assertEqual(wait_run(client, other["run_id"])["answer"], "other-user")
            auth.denied.clear()
            client.headers.update(alice)
            self.assertEqual(wait_run(client, rid)["error_code"], "access_revoked")

    def test_lost_object_discards_late_success_and_preserves_last_good_turn(self):
        auth = TestAccess()
        calls = []
        model_started, hook_started, interrupted = Event(), Event(), Event()

        async def authorize(request, context):
            pass

        async def delayed(entered):
            entered.set()
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                interrupted.set()

        async def model(request):
            calls.append(request.content)
            if b"hold-model" in request.content:
                await delayed(model_started)
                return model_stream({"content": "never-public"}, "stop")
            return model_stream({"content": "safe"}, "stop")

        def bind(run):
            async def on_saved(answer):
                if run.input == "hold-hook":
                    await delayed(hook_started)
            return RunHooks(after_saved=on_saved)

        business = replace(application, access=auth.policy, bind=bind, context=ContextPolicy(Device, authorize))
        with with_model(model, business=business, AGENT_AUTH_MODE="required",
                        AGENT_ACCESS_RECHECK_SECONDS="0.08") as client:
            client.headers.update(auth.headers("alice"))
            first = client.post("/api/runs", json={"input": "good"}).json()
            sid = first["session_id"]
            self.assertEqual(wait_run(client, first["run_id"])["status"], "completed")
            for question, entered in (("hold-model", model_started), ("hold-hook", hook_started)):
                interrupted.clear()
                payload = {"input": question, "session_id": sid, "context": {"device": "A"}}
                rid = client.post("/api/runs", json=payload).json()["run_id"]
                self.assertTrue(entered.wait(5))
                auth.denied.add(("alice", "object"))
                self.assertTrue(interrupted.wait(4))
                result = wait_run(client, rid)
                self.assertEqual(result["status"], "failed")
                self.assertEqual(result["error_code"], "access_revoked")
                self.assertNotIn("never-public", str(result))
                view = client.get("/api/sessions/" + sid).json()
                self.assertEqual(view["context_head_run_id"], first["run_id"])
                self.assertEqual(view["runs"][-1]["error_code"], "access_revoked")
                self.assertIsNone(result["structured_output"])
                auth.denied.clear()
            self.assertEqual(len(calls), 3)
            follow = client.post("/api/runs", json={"input": "continue", "session_id": sid,
                                                     "context": {"device": "B"}}).json()
            self.assertEqual(wait_run(client, follow["run_id"])["base_run_id"], first["run_id"])
            self.assertNotIn(b"hold-", calls[-1])
            self.assertEqual(len(calls), 4)

    def test_same_login_denial_during_stream_opening_blocks_both_replay_modes(self):
        from unittest.mock import patch

        from app.framework.runtime.runs import UserRuns
        from support.runs import replay

        class TwoLogins(TestAccess):
            async def resolve(self, request):
                login = await super().resolve(request)
                if login and request.cookies.get("session") == "web-alice":
                    return replace(login, session_ref="web")
                return login

            async def decide(self, login, target):
                if login.session_ref == "web":
                    from app.extensions import Permit
                    return Permit()
                return await super().decide(login, target)

        auth = TwoLogins()
        business = replace(application, access=auth.policy)
        with with_model(lambda _: model_stream({"content": "history-marker"}, "stop"),
                        business=business, AGENT_AUTH_MODE="required",
                        AGENT_ACCESS_RECHECK_SECONDS="60") as client:
            client.headers.update(auth.headers("alice"))
            ids = client.post("/api/runs", json={"input": "private"}).json()
            wait_run(client, ids["run_id"])
            sid = ids["session_id"]
            original = UserRuns.revision

            async def opening(runs, session):
                auth.denied.add(("alice", kind))
                response = await asyncio.to_thread(client.get, "/api/app")
                self.assertEqual(response.status_code, 403)
                return await original(runs, session)

            async def consume():
                done = asyncio.Event()
                frames = []

                async def receive():
                    await done.wait()
                    return {"type": "http.disconnect"}

                async def send(message):
                    if body := message.get("body"):
                        frames.append(body.decode())
                        done.set()

                async with asyncio.timeout(3):
                    await client.app({"type": "http", "method": "GET", "path": f"/api/sessions/{sid}/events",
                                      "headers": [(b"authorization", b"Bearer delegated-alice")],
                                      "query_string": f"live={live}".encode()}, receive, send)
                return frames

            for kind in ("app", "agent"):
                for live in (0, 1):
                    with self.subTest(kind=kind, live=live), patch.object(UserRuns, "revision", opening):
                        auth.denied.clear()
                        self.assertEqual(client.portal.call(consume), [
                            'event: access.closed\ndata: {"code": "access_denied"}\n\n'])
                self.assertIn("history-marker", str(replay(client, sid, headers={"Cookie": "session=web-alice"})))
