import json
from dataclasses import replace
from unittest import TestCase

from app.bootstrap import application
from app.extensions import AccessPolicy, BusinessFailure, Permit, RunHooks
from support.access import TestAccess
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
            return wait_run(client, response.json()["run_id"])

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
        self.assertEqual(observed, [("alice", ("lookup",), "business",
                                     {"equipment": "B09", "user": "bob"}, None), "access_denied"])
        self.assertEqual(result["status"], "completed")

    def test_registered_local_tools_check_both_initiators_and_final_arguments(self):
        from app.extensions import DirectCallError, current_delegation, current_tool_principal

        sent, decisions, results = [], [], []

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

        def hidden():
            """Excluded from this model request."""
            sent.append("unoffered")
            return "unexpected"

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

        @direct_tool(http=factory, timeout=0.08, public_result=str)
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

    def test_direct_rejects_rotated_or_missing_delegation_before_http_send(self):
        import httpx
        from app.extensions import current_delegation, direct_tool

        sent, prepared = [], set()

        def factory():
            async def transport(request):
                sent.append(request.headers["X-Delegate"])
                return httpx.Response(200)

            return httpx.AsyncClient(base_url="https://equipment.test", transport=httpx.MockTransport(transport))

        @direct_tool(http=factory, public_result=str)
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

        @direct_tool(http=factory, public_result=str)
        async def lookup(client, /, field: str = "private"):
            """Lookup equipment."""
            grant = current_delegation()
            await client.get(f"/{field}", headers={"X-Delegate": grant} if grant else {})
            return "ok"

        @direct_tool(public_result=str)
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
        with self.assertLogs("uvicorn.error.mcp_audit", "INFO") as logs:
            result = self.execute(decide, local_tools=(GenerateStructuredOutput,), bind=bind)
        self.assertEqual(sent, [])
        self.assertEqual(outcomes, ["denied"])
        self.assertEqual(result["tools"][0]["status"], "denied")
        self.assertNotIn("private_untrusted_name", str(logs.output))

    def test_revoked_inflight_result_never_reaches_selectors_or_followup(self):
        from app.extensions import ToolResultRule

        sent, projected = [], []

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
        result = self.execute(decide, local_tools=(lookup,), tool_results={lookup: rule})
        self.assertEqual(result["error_code"], "access_revoked")
        self.assertEqual(sent, [1])
        self.assertEqual(projected, [])
        self.assertEqual(len(self.requests), 1)
        self.assertNotIn("never-visible", str(result))

    def test_concurrent_users_and_late_sdk_return_cannot_retain_delegation(self):
        import asyncio
        from threading import Event
        from app.extensions import current_delegation, current_tool_principal, direct_tool

        entered, release, late = Event(), Event(), Event()
        received, summaries = [], []

        @direct_tool()
        def blocking():
            """Wait for revocation."""
            received.append((current_tool_principal().user_id, current_delegation()))
            entered.set()
            release.wait(10)
            try:
                current_delegation()
            except RuntimeError:
                late.set()
            return "never-visible"

        async def stream():
            """Read an async stream."""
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
        with with_model(self.respond, business=business, AGENT_AUTH_MODE="required",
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
        self.assertEqual(received, [("alice", "grant-alice"), ("bob", "grant-bob"), ("bob", "grant-bob")])
        self.assertEqual(summaries, [])
        self.assertNotIn("grant-", str((self.requests, result)))

    def test_unfiltered_local_preflight_never_exposes_bad_input_or_exception_details(self):
        def lookup(number: int):
            """Query equipment."""
            raise RuntimeError("private-raw")

        self.calls = [("lookup", {"number": "private-input"}), ("lookup", {"number": 1})]
        result = self.execute(self.access.decide, local_tools=(lookup,))
        self.assertEqual(result["status"], "completed")
        self.assertNotIn("private-", str(result))
        self.assertNotIn("private-", str(self.requests[1]["messages"][-1]))
        self.assertNotIn("private-raw", str(self.requests[-1]))

    def test_changing_business_arguments_while_policy_waits_cannot_expand_access(self):
        from app.extensions import direct_tool

        fields = ["safe"]
        sent, observed = [], []

        @direct_tool()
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

        def readings(device: str, *values, unit: str = "C"):
            """Read device measurements."""
            sent.append((device, values, unit))
            return "ok"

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
