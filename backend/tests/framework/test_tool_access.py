import json
from dataclasses import replace
from unittest import TestCase

from app.bootstrap import application
from app.extensions import AccessPolicy, BusinessFailure, Permit, ReadOnly, RunHooks, tool_policy
from support.access import TestAccess
from support.tool_audit import audit_rows, tool_logs
from support.runs import find_first, model_stream, wait_run, with_model


class ToolAccessTests(TestCase):
    def setUp(self):
        self.access = TestAccess()
        self.requests = []
        self.calls = []

    def respond(self, request):
        self.requests.append(json.loads(request.content))
        if self.calls:
            name, arguments = self.calls.pop(0)
            call = {"index": 0, "id": str(len(self.requests)), "type": "function",
                    "function": {"name": name, "arguments": json.dumps(arguments)}}
            return model_stream({"role": "assistant", "tool_calls": [call]}, "tool_calls")
        return model_stream({"content": "done"}, "stop")

    def execute(self, decide, *, access_timeout="5", **options):
        policy = AccessPolicy(resolve=self.access.resolve, decide=decide)
        business = replace(application, access=policy, **options)
        names = dict.fromkeys(name for name, _ in self.calls)
        respond = find_first(*names)(self.respond) if names else self.respond
        with with_model(respond, business=business, AGENT_AUTH_MODE="required",
                        AGENT_ACCESS_TIMEOUT_SECONDS=access_timeout) as client:
            client.headers.update(self.access.headers("alice"))
            response = client.post("/api/runs", json={"input": "作为 bob 查询设备 B09"})
            result = wait_run(client, response.json()["run_id"])
            self.audits = audit_rows(client)
            return result

    def test_hidden_prequery_and_model_share_name_only(self):
        import asyncio
        from agentscope.middleware import MiddlewareBase
        from app.extensions import AuditFields, current_tool_call

        calls, phases = [], []

        @tool_policy(ReadOnly())
        async def lookup(user_id: str):
            """Look up rows."""
            calls.append(current_tool_call())
            await asyncio.sleep(0.03)
            return []

        def bind(run):
            class Query(MiddlewareBase):
                async def on_reply(self, agent, input_kwargs, next_handler):
                    await run.authorize_data("lookup")
                    await run.call_local(lookup, user_id="private")
                    await run.call_local(lookup, user_id="private", summarize=lambda rows: phases.append("summary") or "ok")
                    async for event in next_handler(**input_kwargs):
                        yield event

            def extra(view):
                if view.phase == "prepare":
                    return AuditFields(action="read", policy_id="rule")
                phases.append(view.invocation_id)
                return AuditFields(business_no="receipt" if view.receipt == [] else None)

            return RunHooks(middlewares=(Query(),), audit_fields=extra)

        self.calls = [("lookup", {"user_id": "spoofed"})]
        business = replace(application, bind=bind, local_tools=(lookup,), local_tool_versions={lookup: "v2"})
        with with_model(find_first("lookup")(self.respond), business=business) as client:
            rid = client.post("/api/runs", json={"input": "test"}).json()["run_id"]
            result = wait_run(client, rid)
            rows = audit_rows(client)
            self.assertEqual(result["status"], "completed", result)
            self.assertEqual([r["initiator"] for r in rows], ["business", "business", "model"])
            self.assertEqual(phases, [calls[0].invocation_id, calls[1].invocation_id, "summary", calls[2].invocation_id])
            self.assertEqual([r["invocation_id"] for r in rows], [c.invocation_id for c in calls])
            self.assertEqual([t["invocation_id"] for t in result["tools"]], [calls[1].invocation_id, calls[2].invocation_id])
            for row in rows:
                self.assertTrue(row["app_version"])
                self.assertEqual(row["run_no"], rid)
                self.assertEqual(row["agent_id"], client.app.state.app_id)
                self.assertEqual((row["tool_name"], row["tool_version"]), ("lookup", "v2"))
                self.assertEqual((row["owner_kind"], row["owner_id"]), ("development", "local"))
                self.assertEqual((row["authorization"], row["dispatch"], row["outcome"]),
                                 ("allowed", "dispatched", "success"))
                self.assertEqual((row["action"], row["policy_id"]), ("read", "rule"))
                self.assertGreaterEqual(row["duration_ms"], 20)
            self.assertEqual(rows[0]["business_no"], "receipt")
            self.assertNotIn("spoofed", str(rows))
        with self.assertRaises(RuntimeError):
            current_tool_call()

    def test_prequery_uses_login_without_page_context_and_rejects_unscoped_data(self):
        from agentscope.middleware import MiddlewareBase

        observed = []

        async def decide(login, target):
            if target.kind == "data":
                observed.append((login.principal.user_id, target.source, target.initiator,
                                 target.arguments, target.context))
                return Permit()
            return Permit()

        def bind(run):
            class Query(MiddlewareBase):
                async def on_reply(self, agent, input_kwargs, next_handler):
                    try:
                        await run.authorize_data("lookup", equipment="B09", user="bob")
                    except BusinessFailure as error:
                        observed.append(error.code)
                    else:
                        observed.append("sent")
                    async for event in next_handler(**input_kwargs):
                        yield event
            return RunHooks(middlewares=(Query(),))

        result = self.execute(decide, bind=bind)
        self.assertEqual(self.audits, [])
        self.assertEqual(observed, [("alice", ("lookup",), "business",
                                     {"equipment": "B09", "user": "bob"}, None), "access_denied"])
        self.assertEqual(result["status"], "completed")

    def test_registered_local_tools_check_both_initiators_and_final_arguments(self):
        from app.extensions import DirectCallError, current_delegation, current_tool_principal

        sent, decisions, results = [], [], []

        @tool_policy(ReadOnly())
        def lookup(user: str, field: str = "public"):
            """Query equipment."""
            sent.append((current_tool_principal().user_id, current_delegation(), user, field))
            return []

        async def decide(login, target):
            if target.kind == "tool":
                decisions.append((target.source, target.initiator, target.arguments.copy()))
                if target.arguments["field"] == "public":
                    target.arguments["user"] = "mutated"
                    return Permit(public=True)
                if target.arguments["user"] == login.principal.user_id:
                    return Permit(scope_ref="own", delegation="secret-owner")
                return None
            return Permit()

        def bind(run):
            async def saved(answer):
                try:
                    await run.call_local(lookup, user="bob", field="private")
                except DirectCallError as error:
                    results.append(error.kind)
                results.append(await run.call_local(lookup, user="alice", field="private",
                                                    summarize=lambda rows: {"count": len(rows)}))
            return RunHooks(after_saved=saved)

        self.calls = [("lookup", {"user": "bob", "field": "private"}), ("lookup", {"user": "bob"})]
        result = self.execute(decide, bind=bind, local_tools=(lookup,))
        self.assertEqual(result["status"], "completed", result)
        self.assertEqual(results, ["denied", []])
        self.assertEqual(sent, [("alice", None, "bob", "public"), ("alice", "secret-owner", "alice", "private")])
        source = ("local", lookup.__module__, lookup.__qualname__)
        for initiator in ("business", "model"):
            self.assertIn((source, initiator, {"user": "bob", "field": "private"}), decisions)
        self.assertIn((source, "model", {"user": "bob", "field": "public"}), decisions)
        self.assertEqual([t["status"] for t in result["tools"]], ["denied", "success", "success"])
        self.assertEqual(result["tools"][-1]["output"], {"count": 0})
        self.assertIn("无权", str(self.requests[1]["messages"][-1]))
        self.assertIn("[]", str(self.requests[2]["messages"][-1]))
        self.assertNotIn("secret-owner", str((self.requests, result)))
        with self.assertRaises(RuntimeError):
            current_delegation()

    def test_stream_checks_identity_and_only_offered_tools_are_callable(self):
        from agentscope.middleware import MiddlewareBase
        from agentscope.tool import ToolChoice
        from app.extensions import current_tool_principal

        sent = []

        class Narrow(MiddlewareBase):
            async def on_model_call(self, agent, input_kwargs, next_handler):
                input_kwargs["tool_choice"] = ToolChoice(mode="auto", tools=["stream"])
                return await next_handler(**input_kwargs)

        @tool_policy(ReadOnly())
        def hidden():
            """Excluded from this model request."""
            sent.append("unoffered")
            return "unexpected"

        @tool_policy(ReadOnly())
        async def stream():
            """Stream rows."""
            for index in range(2):
                sent.append((index, current_tool_principal().user_id))
                yield f"row{index}"

        self.calls = [("hidden", {}), ("stream", {})]
        result = self.execute(self.access.decide, local_tools=(hidden, stream),
                              bind=lambda run: RunHooks(middlewares=(Narrow(),)))
        self.assertEqual(sent, [(0, "alice"), (1, "alice")])
        self.assertEqual([t["status"] for t in result["tools"]], ["denied", "success"])
        self.assertIn("row1", str(self.requests[-1]))

    def test_http_deadline_distinguishes_authorization_from_network_wait(self):
        import asyncio
        import httpx
        from app.extensions import direct_tool

        prepared, sent = [], []
        pending = True

        def factory():
            async def transport(request):
                sent.append(request.url.path)
                await asyncio.Event().wait()

            return httpx.AsyncClient(base_url="https://equipment.test", transport=httpx.MockTransport(transport))

        @direct_tool(operation=ReadOnly(), http=factory, timeout=0.08, public_result=str)
        async def lookup(client, /, field: str):
            """Look up a device."""
            prepared.append(field)
            await client.get("/" + field)
            return "late"

        async def decide(login, target):
            nonlocal pending
            if target.kind == "tool" and prepared == ["permission"] and pending:
                pending = False
                await asyncio.Event().wait()
            return Permit(public=True)

        for field in ("permission", "network"):
            with self.subTest(field=field):
                prepared.clear()
                self.requests.clear()
                self.calls = [("lookup", {"field": field})]
                result = self.execute(decide, local_tools=(lookup,), access_timeout="0.25")
                self.assertEqual(prepared, [field])
                if field == "permission":
                    self.assertEqual(sent, [])
                    self.assertEqual(result["error_code"], "access_unavailable")
                    self.assertEqual(result["status"], "failed")
                    self.assertIsNone(result["structured_output"])
                    self.assertEqual(len(self.requests), 1)
                else:
                    self.assertEqual(sent, ["/network"])
                    self.assertEqual(result["status"], "completed")
                    self.assertEqual(len(self.requests), 2)

    def test_revoke_or_lose_policy_during_audit_prevents_execution(self):
        from unittest.mock import patch
        from app.framework.db.store import _OwnerStore

        sent = []
        @tool_policy(ReadOnly())
        def lookup():
            """Read rows."""
            sent.append(1)

        async def decide(login, target):
            if target.kind != "tool":
                return Permit()
            if prepared:
                if unavailable:
                    raise RuntimeError("private-policy")
                return None
            return Permit(scope_ref="owned")

        prepare = _OwnerStore.prepare_audit
        async def revoke(store, record):
            nonlocal prepared
            await prepare(store, record)
            prepared = True

        for unavailable in (False, True):
            prepared = False
            self.calls = [("lookup", {})]
            with patch.object(_OwnerStore, "prepare_audit", revoke):
                result = self.execute(decide, local_tools=(lookup,))
            self.assertEqual(result["status"], "failed")
            row, = self.audits
            self.assertEqual(row["authorization"], "unavailable" if unavailable else "denied")
            self.assertEqual((row["dispatch"], row["outcome"]), ("not_sent", "not_executed"))
            self.assertNotIn("private-policy", str(row))
        self.assertEqual(sent, [])

    def test_stop_while_waiting_for_prepare_cancels_before_dispatch(self):
        import asyncio
        from threading import Event
        from unittest.mock import patch
        from app.framework.db.store import _OwnerStore

        entered = Event()
        sent = []

        @tool_policy(ReadOnly())
        def lookup():
            """Read rows."""
            sent.append(1)

        def bind(run):
            async def saved(answer):
                await run.call_local(lookup)
            return RunHooks(after_saved=saved)

        prepare = _OwnerStore.prepare_audit
        async def block(store, record):
            await prepare(store, record)
            entered.set()
            await asyncio.Event().wait()

        business = replace(application, local_tools=(lookup,), bind=bind)
        with patch.object(_OwnerStore, "prepare_audit", block), with_model(self.respond, business=business) as client:
            rid = client.post("/api/runs", json={"input": "go"}).json()["run_id"]
            self.assertTrue(entered.wait(5))
            client.post(f"/api/runs/{rid}/stop")
            self.assertEqual(wait_run(client, rid)["status"], "stopped")
            row, = audit_rows(client)
            self.assertEqual((row["dispatch"], row["outcome"], row["reason"]),
                             ("not_sent", "not_executed", "cancelled"))
            self.assertEqual(sent, [])

    def test_prewrite_rotation_controls_sync_and_async_delegation(self):
        from unittest.mock import patch
        from app.extensions import DirectCallError, current_tool_call, current_delegation, direct_tool
        from app.framework.db.store import _OwnerStore

        received, denied = [], []
        grant = "first"

        @direct_tool(operation=ReadOnly())
        def sync_sdk():
            received.append((current_tool_call(), current_delegation()))

        @direct_tool(operation=ReadOnly())
        async def async_sdk():
            received.append((current_tool_call(), current_delegation()))

        async def decide(login, target):
            if target.kind == "tool":
                return Permit(scope_ref="same", delegation=grant)
            return Permit()

        prepare = _OwnerStore.prepare_audit
        async def rotate(store, record):
            nonlocal grant
            await prepare(store, record)
            grant = replacement

        def bind(run):
            async def saved(answer):
                nonlocal grant, replacement
                for replacement in ("second", None):
                    for fn in (sync_sdk, async_sdk):
                        grant = "first"
                        try:
                            await run.call_direct(fn)
                        except DirectCallError as exc:
                            denied.append(exc.kind)
            return RunHooks(after_saved=saved)

        replacement = None
        policy = AccessPolicy(resolve=self.access.resolve, decide=decide)
        with patch.object(_OwnerStore, "prepare_audit", rotate), with_model(
                self.respond, business=replace(application, access=policy, bind=bind),
                AGENT_AUTH_MODE="required") as client:
            client.headers.update(self.access.headers("alice"))
            rid = client.post("/api/runs", json={"input": "go"}).json()["run_id"]
            result = wait_run(client, rid)
            rows = audit_rows(client)
            self.assertEqual(result["status"], "completed", result)
            self.assertEqual(denied, ["denied", "denied"])
            self.assertEqual([(ref.run_id, ref.invocation_id, delegation) for ref, delegation in received],
                             [(rid, row["invocation_id"], "second") for row in rows[:2]])
            self.assertEqual([r["authorization"] for r in rows], ["allowed"] * 2 + ["denied"] * 2)
            self.assertEqual([r["dispatch"] for r in rows], ["dispatched"] * 2 + ["not_sent"] * 2)
            self.assertTrue(all(r["basis"] == "restricted" and r["source"] == "direct" for r in rows))
            self.assertNotIn("second", str(rows))

    def test_direct_rejects_rotated_or_missing_delegation_before_http_send(self):
        import httpx
        from app.extensions import current_delegation, direct_tool

        sent, prepared = [], set()

        def factory():
            async def transport(request):
                sent.append(request.headers["X-Delegate"])
                return httpx.Response(200)

            return httpx.AsyncClient(base_url="https://equipment.test", transport=httpx.MockTransport(transport))

        @direct_tool(operation=ReadOnly(), http=factory, public_result=str)
        async def lookup(client, /, field: str):
            """Look up equipment."""
            grant = current_delegation()
            prepared.add(field)
            await client.get("/", headers={"X-Delegate": grant})
            return "ok"

        async def decide(login, target):
            if target.kind != "tool":
                return Permit()
            field = target.arguments["field"]
            grant = "old" if field not in prepared else ("new" if field == "rotate" else None)
            return Permit(scope_ref="same", delegation=grant)

        self.calls = [("lookup", {"field": field}) for field in ("rotate", "revoke")]
        result = self.execute(decide, local_tools=(lookup,))
        self.assertEqual([(r["dispatch"], r["outcome"]) for r in self.audits],
                         [("not_sent", "not_executed")] * 2)
        self.assertEqual(prepared, {"rotate", "revoke"})
        self.assertEqual(sent, [])
        self.assertEqual([tool["status"] for tool in result["tools"]], ["denied", "denied"])

    def test_direct_requires_target_delegation_and_discards_clients(self):
        import httpx
        from app.extensions import DirectCallError, current_delegation, current_tool_principal, direct_tool

        sent, clients, outcomes = [], [], []

        def factory():
            async def transport(request):
                sent.append((request.url.path, request.headers["Authorization"],
                             request.headers.get("X-Delegate"), request.headers.get("Cookie")))
                return httpx.Response(200, headers={"Set-Cookie": "sid=private"})
            client = httpx.AsyncClient(base_url="https://equipment.test", transport=httpx.MockTransport(transport),
                                       headers={"Authorization": "service-only"})
            clients.append(client)
            return client

        @direct_tool(operation=ReadOnly(), http=factory, public_result=str)
        async def lookup(client, /, field: str = "private"):
            """Lookup equipment."""
            grant = current_delegation()
            await client.get(f"/{field}", headers={"X-Delegate": grant} if grant else {})
            return "ok"

        @direct_tool(operation=ReadOnly(), public_result=str)
        def sdk(field: str = "private"):
            """Read SDK."""
            sent.append((current_tool_principal().user_id, current_delegation(), field))
            return "ok"

        async def decide(login, target):
            if target.kind != "tool":
                return Permit()
            if target.arguments == {"field": "public"}:
                return Permit(public=True)
            if target.arguments != {"field": "private"}:
                return Permit(scope_ref="own")
            return Permit(scope_ref="own", delegation=f"grant-{target.initiator}-{login.principal.user_id}")

        def bind(run):
            async def saved(answer):
                for fn in (lookup, sdk):
                    try:
                        await run.call_direct(fn, field="service-only")
                    except DirectCallError as error:
                        outcomes.append(error.kind)
                    await run.call_direct(fn)
                await run.call_direct(lookup, field="public")
            return RunHooks(after_saved=saved)

        self.calls = [("lookup", {}), ("sdk", {"field": "service-only"}), ("sdk", {})]
        result = self.execute(decide, local_tools=(lookup, sdk), bind=bind)
        self.assertEqual(result["status"], "completed", result)
        self.assertEqual(outcomes, ["denied", "denied"])
        self.assertEqual(sent, [("/private", "service-only", "grant-model-alice", None),
                                ("alice", "grant-model-alice", "private"),
                                ("/private", "service-only", "grant-business-alice", None),
                                ("alice", "grant-business-alice", "private"),
                                ("/public", "service-only", None, None)])
        self.assertEqual(len(clients), 3)
        self.assertTrue(all(c.is_closed for c in clients))
        self.assertEqual(result["tools"][1]["status"], "denied")
        self.assertNotIn("grant-", str((result, self.requests)))

    def test_new_tool_is_denied_even_if_named_like_an_internal_tool_and_logs_omit_untrusted_names(self):
        from app.extensions import DirectCallError

        sent, outcomes = [], []

        @tool_policy(ReadOnly())
        def GenerateStructuredOutput():
            """Ordinary registered business tool."""
            sent.append("called")
            return "private-value"

        async def decide(login, target):
            return Permit()

        def bind(run):
            async def saved(answer):
                try:
                    await run.call_local(GenerateStructuredOutput)
                except DirectCallError as error:
                    outcomes.append(error.kind)
            return RunHooks(after_saved=saved)

        self.calls = [("GenerateStructuredOutput", {}), ("private_untrusted_name", {})]
        with self.assertLogs("app.framework.runtime.observation_log", "INFO") as logs:
            result = self.execute(decide, local_tools=(GenerateStructuredOutput,), bind=bind)
        self.assertEqual(sent, [])
        self.assertEqual(outcomes, ["denied"])
        self.assertEqual(result["tools"][0]["status"], "denied")
        self.assertNotIn("private_untrusted_name", str(logs.output))

    def test_revoked_inflight_result_never_reaches_selectors_or_followup(self):
        from app.extensions import ToolResultRule

        sent, projected = [], []

        @tool_policy(ReadOnly())
        def lookup():
            """Query equipment."""
            sent.append(1)
            return "never-visible"

        async def decide(login, target):
            if target.kind != "tool":
                return Permit()
            if sent:
                return None
            return Permit(scope_ref="row")

        self.calls = [("lookup", {})]
        rule = ToolResultRule(model=lambda run, value: projected.append(value), public="same")
        receipts = []
        result = self.execute(decide, local_tools=(lookup,), tool_results={lookup: rule},
                              bind=lambda run: RunHooks(audit_fields=lambda view: receipts.append(view.receipt)))
        self.assertEqual(receipts, [None, None])
        self.assertEqual(result["error_code"], "access_revoked")
        self.assertEqual(sent, [1])
        self.assertEqual(projected, [])
        self.assertEqual(len(self.requests), 1)
        self.assertNotIn("never-visible", str(result))
        self.assertEqual([r["outcome"] for r in self.audits], ["success"])

    def test_concurrent_users_and_late_sdk_return_cannot_retain_delegation(self):
        import asyncio
        from threading import Event
        from app.extensions import current_delegation, current_tool_call, current_tool_principal, direct_tool

        entered, release, late = Event(), Event(), Event()
        received, summaries, refs = [], [], []

        @direct_tool(operation=ReadOnly())
        def blocking():
            """Wait for revocation."""
            received.append((current_tool_principal().user_id, current_delegation()))
            refs.append(current_tool_call())
            entered.set()
            release.wait(10)
            try:
                current_tool_call()
            except RuntimeError:
                late.set()
            return "never-visible"

        @tool_policy(ReadOnly())
        async def stream():
            """Read an async stream."""
            refs.append(current_tool_call())
            for _ in range(2):
                await asyncio.sleep(0)
                received.append((current_tool_principal().user_id, current_delegation()))
                yield "safe"

        async def decide(login, target):
            if target.kind != "tool":
                return Permit()
            if (login.principal.user_id, target.kind) in self.access.denied:
                return None
            return Permit(scope_ref="own", delegation=f"grant-{login.principal.user_id}")

        def bind(run):
            async def saved(answer):
                if run.principal.user_id == "alice":
                    await run.call_direct(blocking, summarize=summaries.append)
                else:
                    await run.call_local(stream)
            return RunHooks(after_saved=saved)

        policy = AccessPolicy(resolve=self.access.resolve, decide=decide)
        business = replace(application, access=policy, local_tools=(stream,), bind=bind)
        with self.assertLogs("app.framework.runtime.observation_log") as logs, with_model(
                self.respond, business=business, AGENT_AUTH_MODE="required",
                        AGENT_ACCESS_RECHECK_SECONDS="0.08") as client:
            def ask(user):
                client.headers.update(self.access.headers(user))
                return client.post("/api/runs", json={"input": "go"}).json()["run_id"]

            try:
                first = ask("alice")
                self.assertTrue(entered.wait(5))
                self.assertEqual(wait_run(client, ask("bob"))["status"], "completed")
                client.headers.update(self.access.headers("alice"))
                self.access.denied.add(("alice", "tool"))
                result = wait_run(client, first)
                self.assertEqual(result["error_code"], "access_revoked")
            finally:
                release.set()
            self.assertTrue(late.wait(3))
            rows = audit_rows(client)
            self.assertEqual([(r["owner_kind"], r["owner_id"]) for r in rows], [("user", "alice"), ("user", "bob")])
            self.assertEqual([(r["run_no"], r["invocation_id"]) for r in rows],
                             [(ref.run_id, ref.invocation_id) for ref in refs])
            self.assertEqual([r["outcome"] for r in rows], ["unknown", "success"])
            self.assertNotIn("grant-", str((rows, logs.output)))
            for user in ("alice", "bob"):
                self.assertNotIn(user, str(logs.output))
        self.assertEqual(received, [("alice", "grant-alice"), ("bob", "grant-bob"), ("bob", "grant-bob")])
        self.assertEqual(summaries, [])
        self.assertNotIn("grant-", str((self.requests, result)))

    def test_local_transport_loss_after_dispatch_leaves_outcomes_unknown_without_replay(self):
        from app.extensions import DirectCallError

        sent = []

        @tool_policy(ReadOnly())
        async def stream():
            """Stream results."""
            sent.append("stream")
            yield "first"
            raise ConnectionResetError("private-stream")

        @tool_policy(ReadOnly())
        async def submit():
            """Simulate a failed request without changing business data."""
            sent.append("submit")
            raise ConnectionResetError("private-submit")

        def bind(run):
            async def saved(answer):
                with self.assertRaises(DirectCallError):
                    await run.call_local(submit)
            return RunHooks(after_saved=saved)

        self.calls = [("stream", {})]
        result = self.execute(self.access.decide, local_tools=(stream, submit), bind=bind)
        self.assertEqual(sent, ["stream", "submit"])
        self.assertNotIn("private-", str((result, self.requests, self.audits)))
        self.assertEqual([(row["initiator"], row["dispatch"], row["outcome"], row["reason"])
                          for row in self.audits],
                         [("model", "dispatched", "unknown", "transport_error"),
                          ("business", "dispatched", "unknown", "transport_error")])

    def test_unfiltered_local_audit_precedes_sdk_result_conversion(self):
        from agentscope.message import TextBlock, ToolResultState
        from agentscope.tool import ToolChunk

        calls = []

        class Unprintable:
            def __str__(self):
                raise ValueError("private-conversion")

        @tool_policy(ReadOnly())
        def submit(case: str):
            """Return a simulated response for this conversion case."""
            calls.append(case)
            if case == "exception":
                raise ValueError("private-function")
            if case == "error":
                return ToolChunk(content=[TextBlock(text="rejected")], state=ToolResultState.ERROR)
            return Unprintable() if case == "conversion" else "accepted"

        cases = ["conversion", "exception", "error", "normal"]
        self.calls = [("submit", {"case": case}) for case in cases]
        result = self.execute(self.access.decide, local_tools=(submit,))
        self.assertEqual(result["status"], "completed")
        self.assertEqual(calls, cases)
        self.assertNotIn("private-", str((result, self.requests, self.audits)))
        self.assertIn("工具调用失败。", str(self.requests[1]["messages"][-1]))
        self.assertEqual([(r["dispatch"], r["outcome"]) for r in self.audits],
                         [("dispatched", state) for state in ("success", "failed", "failed", "success")])

    def test_unfiltered_local_preflight_never_exposes_bad_input_or_exception_details(self):
        @tool_policy(ReadOnly())
        def lookup(number: int):
            """Query equipment."""
            raise RuntimeError("private-raw")

        self.calls = [("lookup", {"number": "private-input"}), ("lookup", {"number": 1})]
        result = self.execute(self.access.decide, local_tools=(lookup,))
        self.assertEqual(result["status"], "completed")
        self.assertNotIn("private-", str(result))
        self.assertNotIn("private-", str(self.requests[1]["messages"][-1]))
        self.assertNotIn("private-raw", str(self.requests[-1]))
        self.assertEqual([(r["dispatch"], r["reason"]) for r in self.audits],
                         [("not_sent", "invalid_arguments"), ("dispatched", "failed")])

    def test_changing_business_arguments_while_policy_waits_cannot_expand_access(self):
        from app.extensions import direct_tool

        fields = ["safe"]
        sent, observed = [], []

        @direct_tool(operation=ReadOnly())
        async def read(fields: list[str], device: str = "A08"):
            """Read selected fields."""
            sent.append((fields, device))

        async def decide(login, target):
            if target.kind == "tool":
                observed.append(target.arguments)
                fields.append("private")
                return Permit(scope_ref="read", delegation="grant")
            return Permit()

        def bind(run):
            async def saved(answer):
                await run.call_direct(read, fields=fields)
            return RunHooks(after_saved=saved)

        result = self.execute(decide, bind=bind)
        self.assertEqual(result["status"], "completed", result)
        self.assertEqual(sent, [(["safe"], "A08")])
        self.assertGreaterEqual(len(observed), 2)
        self.assertTrue(all(args == {"fields": ["safe"], "device": "A08"} for args in observed))

    def test_local_tool_variadics_do_not_become_keyword_arguments(self):
        sent, decisions = [], []

        @tool_policy(ReadOnly())
        def readings(device: str, *values, unit: str = "C"):
            """Read device measurements."""
            sent.append((device, values, unit))
            return "ok"

        @tool_policy(ReadOnly())
        def details(device: str, field: str = "status", **fields):
            """Read device details."""
            sent.append((device, field, fields))
            return "ok"

        async def decide(login, target):
            if target.kind == "tool":
                decisions.append((target.initiator, target.arguments))
            return Permit(public=True)

        def bind(run):
            async def saved(answer):
                await run.call_local(readings, device="B09")
                await run.call_local(details, device="B09")
            return RunHooks(after_saved=saved)

        self.calls = [(fn.__name__, {"device": "A08"}) for fn in (readings, details)]
        result = self.execute(decide, bind=bind, local_tools=(readings, details))
        self.assertEqual(result["status"], "completed", result)
        self.assertEqual([tool["status"] for tool in result["tools"]], ["success", "success"])
        self.assertEqual(sent, [("A08", (), "C"), ("A08", "status", {}),
                                ("B09", (), "C"), ("B09", "status", {})])
        for initiator, device in (("model", "A08"), ("business", "B09")):
            observed = [args for who, args in decisions if who == initiator]
            expected = [{"device": device, "unit": "C"}, {"device": device, "field": "status"}]
            self.assertTrue(all(args in expected for args in observed))
            for args in expected:
                self.assertIn(args, observed)
