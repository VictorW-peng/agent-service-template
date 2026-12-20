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
