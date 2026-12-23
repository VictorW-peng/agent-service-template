"""Two authenticated users sharing a backend, an agent and a database."""
import asyncio
import json
import unittest
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from unittest.mock import patch

from pydantic import BaseModel, ConfigDict

from app.bootstrap import application
from app.extensions import ContextPolicy, OutputType, ReadOnly, RunHooks, tool_policy
from support.access import TestAccess
from support.runs import find_response, model_stream, replay, structured_call, wait_run, with_model


class Device(BaseModel):
    model_config = ConfigDict(strict=True, frozen=True, extra="forbid")
    name: str


REPORT = OutputType(name="report", description="Device report", schema=Device)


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

    def test_interleaved_delivery_replay_and_workspace_cleanup(self):
        auth = TestAccess()
        users = ("alice", "bob")
        barrier = asyncio.Barrier(2)
        from app.extensions import AccessPolicy, Permit, current_delegation, current_tool_principal

        hooks, requests = [], {user: [] for user in users}
        delegated = []
        web = {"alice": {"Cookie": "session=web-alice"}, "bob": {"Cookie": "session=web-bob"}}

        async def decide(login, target):
            if target.kind == "tool":
                return Permit(scope_ref="shared-device", delegation="token-" + login.principal.user_id)
            if target.kind == "reuse":
                return Permit(public=target.scope_ref is None)
            return await auth.decide(login, target)

        def bind(run):
            hooks.append((run.principal.user_id, run.session_id, run.run_id))
            return RunHooks()

        @tool_policy(ReadOnly())
        def lookup(label: str) -> str:
            """Read the selected label."""
            delegated.append((label, current_tool_principal().user_id, current_delegation()))
            return "tool-" + label

        async def model(request):
            body = json.loads(request.content)
            if "lookup" not in {t["function"]["name"] for t in body.get("tools", [])}:
                return find_response("lookup")
            messages = str(body["messages"])
            user, = [u for u in users if "title-" + u in messages]
            requests[user].append(messages)
            if len(requests[user]) in (1, 3):
                await asyncio.wait_for(barrier.wait(), 6)
            if len(requests[user]) in (1, 3):
                call = {"index": 0, "id": "same-call", "type": "function",
                        "function": {"name": "lookup", "arguments": json.dumps({"label": user})}}
            elif len(requests[user]) == 2:
                call = structured_call({"name": "final-" + user})
            else:
                return model_stream({"content": "continued-" + user}, "stop")
            text = "body-" + user if len(requests[user]) < 3 else ""
            return model_stream({"role": "assistant", "content": text, "tool_calls": [call]}, "tool_calls")

        async def allow(request, context):
            pass

        policy = AccessPolicy(resolve=auth.resolve, decide=decide)
        app = replace(application, access=policy, output_types=(REPORT,), local_tools=(lookup,), bind=bind,
                      context=ContextPolicy(Device, allow))
        with with_model(model, business=app, AGENT_AUTH_MODE="required") as client:
            service = client.app.state.runs.service
            dirs, ids = {}, {}
            for user in users:
                entry = web[user] if user == "alice" else auth.headers(user)
                ids[user] = client.post("/api/runs", headers=entry,
                                        json={"input": "title-" + user, "output_type": "report",
                                              "context": {"name": "shared-device"}}).json()
            for user, other in (users, users[::-1]):
                sid, rid = ids[user]["session_id"], ids[user]["run_id"]
                client.headers.update(auth.headers(user))
                run = wait_run(client, rid)
                self.assertEqual(run["status"], "completed")
                self.assertIn((user, sid, rid), hooks)
                self.assertIn("body-" + user, run["answer"])
                self.assertEqual(run["structured_output"], {"name": "final-" + user})
                self.assertIn("tool-" + user, str(run["tools"]))
                rows = client.get("/api/sessions").json()
                self.assertEqual([(s["session_id"], s["title"]) for s in rows], [(sid, "title-" + user)])
                for path in ("/api/runs/" + rid, "/api/sessions/" + sid):
                    self.assertEqual(client.get(path, headers=auth.headers(other)).status_code, 404)
                with patch("app.framework.runtime.events.PAGE_SIZE", 1):
                    events = replay(client, sid, headers=auth.headers(user))
                    tail = replay(client, sid, after="bad", last_id=sid + ":1", headers=auth.headers(user))
                self.assertEqual(tail, events[1:])
                self.assertNotIn("final-", str(events))
                self.assertNotIn(other, str(events))
                workspace = client.portal.call(service.workspace.get_workspace, service.user, service.agent_id, sid)
                dirs[user] = Path(workspace.workdir)
                self.assertEqual(dirs[user].parts[-3:], ("sessions", service.agent_id, sid))
            client.headers.pop("Authorization")
            follow = {u: client.post("/api/runs", headers=auth.headers(u) if u == "alice" else web[u],
                                     json={"session_id": ids[u]["session_id"], "input": "continue"}).json()
                      for u in users}
            for user, other in (users, users[::-1]):
                client.headers.update(auth.headers(user))
                run = wait_run(client, follow[user]["run_id"])
                self.assertEqual(run["base_run_id"], ids[user]["run_id"])
                self.assertEqual(run["answer"], "continued-" + user)
                self.assertIn((user, ids[user]["session_id"], run["run_id"]), hooks)
                self.assertNotIn(other, requests[user][-1])
                self.assertNotIn("token-", str(requests[user]))
                self.assertEqual(delegated.count((user, user, "token-" + user)), 2)
            self.assertEqual(client.delete("/api/sessions/" + ids["alice"]["session_id"],
                                           headers=auth.headers("alice")).status_code, 204)
            self.assertFalse(dirs["alice"].exists())
            self.assertTrue(dirs["bob"].is_dir())
            self.assertEqual(client.get("/api/sessions/" + ids["bob"]["session_id"]).status_code, 200)

    def test_retry_reauthorizes_the_original_object_before_creating_an_attempt(self):
        auth, checks, requests = TestAccess(), [], []

        async def authorize(request, context):
            checks.append(context)

        def model(request):
            requests.append(str(json.loads(request.content)["messages"]))
            return model_stream({"role": "assistant", "tool_calls": [structured_call({"name": "A"})]}, "tool_calls")

        app = replace(application, access=auth.policy, output_types=(REPORT,), context=ContextPolicy(Device, authorize))
        with with_model(model, business=app, AGENT_AUTH_MODE="required") as client:
            client.headers["Cookie"] = "session=web-alice"
            ids = client.post("/api/runs", json={"input": "first", "context": {"name": "A"},
                                                  "output_type": "report"}).json()
            sid, rid = ids["session_id"], ids["run_id"]
            self.assertEqual(wait_run(client, rid)["status"], "completed")
            retry = "/api/runs/" + rid + "/retry"
            client.headers.pop("Cookie")
            client.headers.update(auth.headers("bob"))
            self.assertEqual(client.post(retry).status_code, 404)
            self.assertEqual(client.post("/api/runs", json={"input": "bad", "session_id": sid,
                                                           "context": {"name": "B"}}).status_code, 404)
            self.assertEqual(checks, [Device(name="A")])
            client.headers.update(auth.headers("alice"))
            auth.denied.add(("alice", "object"))
            denied = client.post(retry)
            self.assertEqual((denied.status_code, denied.json()["code"]), (403, "object_denied"))
            auth.denied.clear()
            self.assertEqual(len(client.get("/api/sessions/" + sid).json()["runs"]), 1)
            self.assertEqual(len(requests), 1)
            run = wait_run(client, client.post(retry).json()["run_id"])
            self.assertEqual((run["retry_of_run_id"], run["base_run_id"], run["input"], run["output_type"]),
                             (rid, None, "first", "report"))
            self.assertEqual(checks, [Device(name="A")] * 3)
            self.assertEqual(len(requests), 2)
            target = [t for _, t in auth.calls if t.kind == "object"][-1]
            self.assertEqual((target.session_id, target.context), (sid, {"name": "A"}))

    def test_same_user_in_different_apps_and_modes_has_separate_directories(self):
        from app.extensions import AccessPolicy, Login, Principal

        async def resolve(request):
            return Login(principal=Principal(user_id="local"))

        policy = AccessPolicy(resolve=resolve, decide=TestAccess().decide)

        def model(request):
            return model_stream({"content": "ok"}, "stop")

        with TemporaryDirectory() as root:
            paths, ids = [], []
            for app_id, mode in (("first", "development"), ("first", "required"), ("second", "required")):
                with with_model(model, default_storage=True, AGENT_ID=app_id, AGENT_AUTH_MODE=mode,
                                AGENT_WORKSPACE_DIR=root, business=replace(application, access=policy)) as client:
                    self.assertEqual(client.get("/api/sessions").json(), [])
                    for old in ids:
                        self.assertEqual(client.get("/api/sessions/" + old["session_id"]).status_code, 404)
                        self.assertEqual(client.post("/api/runs/" + old["run_id"] + "/retry").status_code, 404)
                    current = client.post("/api/runs", json={"input": app_id}).json()
                    self.assertEqual(wait_run(client, current["run_id"])["answer"], "ok")
                    service = client.app.state.runs.service
                    workspace = client.portal.call(service.workspace.get_workspace, service.user, service.agent_id,
                                                   current["session_id"])
                    paths.append(Path(workspace.workdir))
                    ids.append(current)
            self.assertTrue(all(path.is_dir() for path in paths))
            self.assertEqual(len(set(paths)), 3)
            self.assertEqual(paths[0].parent, paths[1].parent)
            self.assertNotEqual(paths[1].parent, paths[2].parent)

    def test_restore_rejects_a_type_change_even_when_python_equality_holds(self):
        from pydantic import field_validator

        class LegacyRef(BaseModel):
            model_config = ConfigDict(strict=True, frozen=True, extra="forbid")
            key: int | bool

            @field_validator("key")
            @classmethod
            def coerce(cls, value):
                return bool(value)

        async def allow(request, context):
            pass

        with self.assertRaises(ValueError):
            ContextPolicy(LegacyRef, allow).restore({"key": 1})
