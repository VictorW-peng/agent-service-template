"""Two authenticated users sharing a backend, an agent and a database."""
import asyncio
import json
import unittest
from dataclasses import replace
from threading import Event

from app.bootstrap import application
from app.extensions import RunHooks
from support.access import TestAccess
from support.runs import model_stream, replay, wait_run, with_model


class SessionAccessTests(unittest.TestCase):
    def test_active_and_finished_runs_are_private_across_entry_points(self):
        auth = TestAccess()
        calls, hooks = [], []
        entered, release = Event(), Event()

        def bind(run):
            hooks.append((run.principal.user_id, run.session_id, run.run_id))
            return RunHooks()

        async def model(request):
            messages = json.loads(request.content)["messages"]
            calls.append(str(messages))
            if len(calls) == 1:
                entered.set()
                await asyncio.to_thread(release.wait, 8)
            return model_stream({"content": "private-answer"}, "stop")

        alice, bob = auth.headers("alice"), auth.headers("bob")
        business = replace(application, access=auth.policy, bind=bind)
        with with_model(model, business=business, AGENT_AUTH_MODE="required") as client:
            client.headers.update(alice)
            ids = client.post("/api/runs", json={"input": "alice-only"}).json()
            sid, rid = ids["session_id"], ids["run_id"]
            session, run = f"/api/sessions/{sid}", f"/api/runs/{rid}"
            for active in (True, False):
                try:
                    if active:
                        self.assertTrue(entered.wait(4))
                        self.assertEqual(client.delete(session).json()["active_run_id"], rid)
                    before = client.get(session).json()
                    self.assertEqual(client.get("/api/sessions", headers=bob).json(), [])
                    for method, path, options in (
                        ("GET", session, {}), ("GET", run, {}),
                        ("GET", f"{session}/events?after={sid}:1", {}),
                        ("GET", f"{session}/events?live=1", {"headers": {**bob, "Last-Event-ID": f"{sid}:1"}}),
                        ("POST", "/api/runs", {"json": {"input": "bad", "session_id": sid}}),
                        ("POST", run + "/retry", {}), ("POST", run + "/stop", {}), ("DELETE", session, {}),
                    ):
                        options.setdefault("headers", bob)
                        result = client.request(method, path, **options)
                        self.assertEqual(result.status_code, 404, path)
                        self.assertEqual(result.json(), {"detail": "会话或运行不存在。"})
                    self.assertEqual(client.get(session).json(), before)
                    self.assertEqual(len(calls), 1)
                finally:
                    release.set()
                self.assertEqual(wait_run(client, rid)["answer"], "private-answer")
            self.assertEqual(hooks, [("alice", sid, rid)])
            client.headers.pop("Authorization")
            client.headers["Cookie"] = "session=web-alice"
            follow = client.post("/api/runs", json={"input": "next", "session_id": sid}).json()
            self.assertEqual(wait_run(client, follow["run_id"])["base_run_id"], rid)
            self.assertIn("alice-only", calls[-1])
            self.assertEqual(hooks[-1], ("alice", sid, follow["run_id"]))
