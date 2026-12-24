import asyncio
import json
from dataclasses import dataclass, field, replace
from unittest import TestCase

import httpx

from app.bootstrap import application
from app.extensions import (
    DirectCallError, OperationKey, ReadOnly, RunHooks, WriteEvidence, WriteOperation, current_tool_call,
    direct_tool, read_request_extensions, write_request_extensions,
)
from support.tool_audit import audit_rows, tool_logs
from support.runs import find_first, model_stream, replay, wait_confirmation, wait_run, with_model


def finish(request):
    return model_stream({"content": "done"}, "stop")


def execute(client):
    rid = client.post("/api/runs", json={"input": "test"}).json()["run_id"]
    return wait_run(client, rid)


class Receipt:
    def classify(self, context, result):
        return WriteEvidence("completed", "return", business_reference=result["id"])


write = WriteOperation(identify=lambda ctx: OperationKey("reserve", ctx.arguments["number"]),
                       confirmation="direct", low_risk=True, receipt=Receipt())


class DirectTests(TestCase):
    """The SDK doubles only report invocations and return synthetic receipts, including write_record."""

    def test_http_markers_require_a_live_tool_call(self):
        for marker in (read_request_extensions, write_request_extensions):
            with self.assertRaises(RuntimeError):
                marker()

    def test_skipped_direct_operation_returns_only_the_safe_reason_to_the_model(self):
        from app.extensions import Unnecessary

        sent, messages = [], []

        @direct_tool(operation=replace(write, recheck=lambda ctx, preview: Unnecessary()), public_result=str)
        async def reserve(number: str):
            """Reserve equipment."""
            sent.append(number)

        @find_first("reserve")
        def respond(request):
            messages.append(json.loads(request.content)["messages"])
            if len(messages) > 1:
                return finish(request)
            call = {"index": 0, "id": "1", "type": "function",
                    "function": {"name": "reserve", "arguments": '{"number":"A08"}'}}
            return model_stream({"role": "assistant", "tool_calls": [call]}, "tool_calls")

        with with_model(respond, business=replace(application, local_tools=(reserve,))) as client:
            run = execute(client)
            events = replay(client, run["session_id"])
        self.assertFalse(sent)
        self.assertIn("目标已达成，无需再执行。", str(messages[-1]))
        self.assertNotIn("OperationNotExecuted", str(messages[-1]))
        self.assertEqual(run["status"], "completed", run)
        self.assertNotIn("tool.output", [event["type"] for event in events])
        tool, = run["tools"]
        self.assertIsNone(tool["output"])
        self.assertIsNone(tool["output_status"])

    def test_only_one_marked_write_can_follow_preflight_on_a_reused_client(self):
        sent, blocked, stale = [], [], []

        def factory():
            async def transport(request):
                sent.append(request.url.path)
                if request.url.path == "/write":
                    return httpx.Response(307, headers={"location": "/replay"})
                return httpx.Response(200)
            return httpx.AsyncClient(base_url="https://service.test", transport=httpx.MockTransport(transport),
                                     follow_redirects=True)

        @direct_tool(operation=write, http=factory)
        async def reserve(client, /, number: str):
            if not stale:
                stale.append(write_request_extensions())
            else:
                with self.assertRaises(DirectCallError):
                    await client.post("/stale", extensions=stale[0])
                blocked.append("stale")
            with self.assertRaises(DirectCallError):
                await client.post("/unmarked")
            await client.post("/check", extensions=read_request_extensions())
            with self.assertRaises(DirectCallError):
                await client.post("/write", extensions=write_request_extensions())
            with self.assertRaises(DirectCallError):
                await client.post("/again", extensions=write_request_extensions())
            blocked.extend(("unmarked", "replay", "again"))
            return {"id": number}

        def bind(run):
            async def saved(answer):
                await run.call_direct(reserve, number="first")
                await run.call_direct(reserve, number="second")
            return RunHooks(after_saved=saved)

        with with_model(finish, business=replace(application, bind=bind)) as client:
            run = execute(client)
        self.assertEqual(sent, ["/check", "/write"] * 2)
        self.assertEqual(blocked, ["unmarked", "replay", "again", "stale", "unmarked", "replay", "again"])
        self.assertEqual(run["status"], "completed", run)

    def test_preflight_only_cannot_return_a_successful_write_receipt(self):
        sent, reasons = [], []

        def factory():
            async def transport(request):
                sent.append(request.url.path)
                return httpx.Response(200, json={"id": "preflight"})
            return httpx.AsyncClient(base_url="https://service.test", transport=httpx.MockTransport(transport))

        @direct_tool(operation=write, http=factory)
        async def reserve(client, /, number: str):
            return (await client.get("/check", extensions=read_request_extensions())).json()

        def bind(run):
            async def saved(answer):
                try:
                    await run.call_direct(reserve, number="first")
                except DirectCallError as exc:
                    reasons.append(exc.kind)
            return RunHooks(after_saved=saved)

        with with_model(finish, business=replace(application, bind=bind)) as client:
            run = execute(client)
            row, = audit_rows(client)
        self.assertEqual(sent, ["/check"])
        self.assertEqual(reasons, ["failed"])
        self.assertEqual((row["dispatch"], row["outcome"]), ("not_sent", "not_executed"))
        self.assertIsNone(row["upstream_state"])
        self.assertEqual(run["status"], "completed")

    def test_stop_after_approved_preflight_blocks_the_write_even_during_cleanup(self):
        from threading import Event
        from app.extensions import Preview

        ready, attempted = Event(), Event()
        sent, clients = [], []

        def factory():
            async def transport(request):
                sent.append(request.url.path)
                return httpx.Response(200)
            client = httpx.AsyncClient(base_url="https://service.test", transport=httpx.MockTransport(transport))
            clients.append(client)
            return client

        def describe(ctx):
            return Preview("预约", ctx.arguments["number"], {}, "锁定设备")

        @direct_tool(operation=replace(write, confirmation="confirm", describe=describe), http=factory)
        async def reserve(client, /, number: str):
            await client.get("/check", extensions=read_request_extensions())
            marker = write_request_extensions()
            ready.set()
            try:
                await asyncio.Event().wait()
            finally:
                attempted.set()
                await client.post("/write", extensions=marker)

        def bind(run):
            async def saved(answer):
                await run.call_direct(reserve, number="A08")
            return RunHooks(after_saved=saved)

        with with_model(finish, business=replace(application, bind=bind)) as client:
            rid = client.post("/api/runs", json={"input": "test"}).json()["run_id"]
            cid = wait_confirmation(client, rid)["confirmation_id"]
            self.assertFalse(clients)
            client.post(f"/api/runs/{rid}/confirmations/{cid}", json={"decision": "approve"}).raise_for_status()
            self.assertTrue(ready.wait(4))
            client.post(f"/api/runs/{rid}/stop").raise_for_status()
            run = wait_run(client, rid)
            row, = audit_rows(client)
        self.assertTrue(attempted.is_set())
        self.assertEqual(sent, ["/check"])
        self.assertEqual(run["status"], "stopped")
        self.assertEqual(run["confirmations"][0]["execution"], "not_sent")
        self.assertEqual((row["dispatch"], row["outcome"]), ("not_sent", "not_executed"))

    def test_sdk_writes_get_distinct_operation_ids_and_return_unfiltered_receipts(self):
        sent, results = [], []

        @direct_tool(operation=write)
        def reserve(number: str):
            sent.append(current_tool_call().operation_id)
            return {"id": number, "private": "internal"}

        @direct_tool(operation=write)
        async def reserve_async(number: str):
            return reserve(number)

        def bind(run):
            async def saved(answer):
                results.append(await run.call_direct(reserve, number="first"))
                results.append(await run.call_direct(reserve_async, number="second"))
            return RunHooks(after_saved=saved)

        with with_model(finish, business=replace(application, bind=bind)) as client:
            run = execute(client)
            rows = audit_rows(client)
        self.assertEqual(run["status"], "completed", run)
        self.assertEqual(results, [{"id": "first", "private": "internal"}, {"id": "second", "private": "internal"}])
        self.assertTrue(all(sent))
        self.assertEqual(len(set(sent)), 2)
        self.assertEqual([row["upstream_state"] for row in rows], ["completed", "completed"])
        self.assertEqual(run["tools"], [])

    def test_concurrent_callbacks_match_receipts_and_never_overwrite_prepared_fields(self):
        from app.extensions import AuditFields, current_tool_call

        refs, finished = {}, []

        @direct_tool(operation=ReadOnly())
        async def write_record(number: int):
            refs[number] = current_tool_call()
            if number == 1:
                await ready.wait()
            return {"receipt": number, "secret": "private-result"}

        ready = asyncio.Event()

        def bind(run):
            async def saved(answer):
                await asyncio.gather(*(run.call_direct(write_record, number=n) for n in (1, 2, 3, 4)))

            def fields(view):
                if view.phase == "prepare":
                    return AuditFields(action="create", object_type="ticket", object_id="approved")
                number = view.receipt["receipt"]
                finished.append((number, view.invocation_id))
                if number == 2:
                    ready.set()
                if number == 3:
                    return AuditFields(object_id="conflict", business_no="ignored")
                if number == 4:
                    raise ValueError("private-exception")
                return AuditFields(business_no=f"no-{number}")

            return RunHooks(after_saved=saved, audit_fields=fields)

        business = replace(application, bind=bind, local_tool_versions={write_record: "3.0"})
        with self.assertLogs("app.framework.runtime.observation_log") as logs, with_model(
                finish, business=business) as client:
            run = execute(client)
            rows = {r["invocation_id"]: r for r in audit_rows(client)}
            self.assertEqual(run["status"], "completed", run)
            self.assertEqual(len(rows), 4)
            self.assertNotIn("write_record", str(client.get("/api/app").json()))
            self.assertLess(finished.index((2, refs[2].invocation_id)), finished.index((1, refs[1].invocation_id)))
            for number, ref in refs.items():
                row = rows[ref.invocation_id]
                self.assertEqual((row["action"], row["object_type"], row["object_id"], row["tool_version"]),
                                 ("create", "ticket", "approved", "3.0"))
                self.assertEqual(row["business_no"], f"no-{number}" if number < 3 else None)
            self.assertEqual(len(tool_logs(logs, "audit.fields_rejected")), 2)
            self.assertNotIn("private-", str((logs.output, rows, run)))

    def test_missing_audit_confirmation_never_dispatches_or_replays(self):
        from unittest.mock import patch
        from app.extensions import BusinessFailure
        from app.framework.db.store import _OwnerStore

        sent, results = [], []

        @direct_tool(operation=ReadOnly())
        async def write_record():
            sent.append(phase)
            return "ok"

        prepare = _OwnerStore.prepare_audit
        settle = _OwnerStore.finish_audit

        async def prewrite(store, record):
            if phase != "unavailable":
                await prepare(store, record)
            if phase != "finish_error":
                raise RuntimeError("secret-prepare")

        async def finish_audit(store, record):
            if phase == "finish_error":
                raise RuntimeError("secret-finish")
            await settle(store, record)

        def bind(run):
            async def saved(answer):
                nonlocal phase
                for phase in ("unavailable", "lost", "finish_error"):
                    try:
                        results.append(await run.call_direct(write_record))
                    except BusinessFailure:
                        results.append("blocked")
            return RunHooks(after_saved=saved)

        phase = None
        with (patch.object(_OwnerStore, "prepare_audit", prewrite),
              patch.object(_OwnerStore, "finish_audit", finish_audit),
              self.assertLogs("app.framework.runtime.observation_log") as logs,
              with_model(finish, business=replace(application, bind=bind)) as client):
            run = execute(client)
            rows = audit_rows(client)
            self.assertEqual(run["status"], "completed")
            self.assertEqual(sent, ["finish_error"])
            self.assertEqual(results, ["blocked", "blocked", "ok"])
            self.assertEqual([(row["dispatch"], row["outcome"]) for row in rows],
                             [("not_sent", "not_executed")] * 2 + [("uncertain", "pending")])
            self.assertNotIn("secret-", str((rows, logs.output, run)))

    def test_business_only_after_saved(self):
        received, requests, calls = [], [], []

        @direct_tool(operation=ReadOnly(), public_result=lambda r: {"safe": r["id"]})
        async def lookup(number: int):
            """Lookup records."""
            calls.append(number)
            return {"id": number, "secret": "internal-only"}

        def respond(request):
            requests.append(json.loads(request.content))
            if len(requests) == 1:
                call = {"index": 0, "id": "1", "type": "function",
                        "function": {"name": "lookup", "arguments": '{"number":2}'}}
                return model_stream({"role": "assistant", "tool_calls": [call]}, "tool_calls")
            return finish(request)

        def bind(run):
            async def saved(answer):
                received.append(await run.call_direct(lookup, number=1))
            return RunHooks(after_saved=saved)

        with with_model(respond, business=replace(application, bind=bind)) as client:
            self.assertNotIn("lookup", str(client.get("/api/app").json()))
            run = execute(client)
            self.assertEqual(run["status"], "completed")
            self.assertNotIn("internal-only", str(run))
        self.assertEqual(calls, [1])
        self.assertFalse(requests[0].get("tools"))
        self.assertEqual(received, [{"id": 1, "secret": "internal-only"}])

    def test_business_errors_and_summaries(self):
        calls, outcomes = [], []

        @direct_tool(operation=ReadOnly(), timeout=0.05)
        async def lookup(number: int):
            """Lookup records."""
            calls.append(number)
            if number == 1:
                raise RuntimeError("internal-only")
            if number == 2:
                await asyncio.sleep(5)
            return {"id": number, "secret": "internal-only"}

        def bind(run):
            async def saved(answer):
                for fn, args in [(finish, {}), (lookup, {"number": "1"}), (lookup, {"extra": 1, "number": 1}),
                                 (lookup, {"number": 1}), (lookup, {"number": 2})]:
                    try:
                        await run.call_direct(fn, **args)
                    except DirectCallError as error:
                        outcomes.append(error.kind)
                for summary in (lambda r: "", lambda r: r["missing"], lambda r: {"safe": r["id"]}):
                    outcomes.append((await run.call_direct(lookup, number=3, summarize=summary))["secret"])
            return RunHooks(after_saved=saved)

        with self.assertLogs("app.framework.runtime.observation_log") as logs:
            with with_model(finish, business=replace(application, bind=bind)) as client:
                run = execute(client)
                events = replay(client, run["session_id"])
        self.assertEqual(outcomes, ["denied", "invalid_arguments", "invalid_arguments", "failed", "timeout"]
                         + ["internal-only"] * 3)
        self.assertEqual(calls, [1, 2, 3, 3, 3])
        self.assertNotIn("internal-only", str((logs.output, run, events)))
        self.assertIn("'safe': 3", str(events))
        self.assertEqual(str(events).count("tool.finished"), 1)
        self.assertIn("'source': 'local'", str(events))
        self.assertEqual(len(tool_logs(logs)), 8)
        self.assertTrue(any(r["status"] == "unknown" for r in tool_logs(logs)))

    def test_model_requires_projection_and_finite_timeout(self):
        for value in (0, -1, True, float("inf"), float("nan")):
            with self.assertRaises(ValueError):
                direct_tool(timeout=value)

        @direct_tool(operation=ReadOnly())
        def private():
            """Business only."""
        with self.assertRaisesRegex(ValueError, "private.*public_result"):
            with with_model(finish, business=replace(application, local_tools=(private,))):
                self.fail("accepted private tool")

    def test_model_sees_only_projected_results(self):
        calls, projections, requests = [], [], []
        opened = asyncio.Event()

        def public(record):
            projections.append(record)
            if record["id"] == 2:
                raise RuntimeError("internal-only")
            if record["id"] == 3:
                return {}
            return {"safe": record["id"]}

        @direct_tool(operation=ReadOnly(), public_result=public)
        async def lookup(number: int):
            """Lookup records."""
            calls.append(number)
            if number == 4:
                raise RuntimeError("internal-only")
            return {"id": number, "secret": "internal-only"}

        inputs = ['{"number":1}', '{"number":"1"}', '{}', '{"number":1,"extra":1}', '{bad',
                  '{"number":2}', '{"number":3}', '{"number":4}']

        @find_first("lookup")
        async def respond(request):
            await asyncio.wait_for(opened.wait(), 4)
            requests.append(json.loads(request.content))
            i = len(requests) - 1
            if i == len(inputs):
                return finish(request)
            call = {"index": 0, "id": str(i), "type": "function",
                    "function": {"name": "lookup", "arguments": inputs[i]}}
            return model_stream({"role": "assistant", "tool_calls": [call]}, "tool_calls")

        with self.assertLogs("app.framework.runtime.observation_log") as logs:
            with with_model(respond, business=replace(application, local_tools=(lookup,))) as client:
                ids = client.post("/api/runs", json={"input": "test"}).json()
                sid = ids["session_id"]
                live = replay(client, sid, opened=opened)
                run = wait_run(client, ids["run_id"])
                history = client.get(f"/api/sessions/{sid}").json()
                events = replay(client, sid)
                rows = audit_rows(client)
        self.assertEqual([r["outcome"] for r in rows],
                         ["success"] + ["not_executed"] * 4 + ["success", "success", "failed"])
        self.assertEqual(calls, [1, 2, 3, 4])
        self.assertEqual(len(projections), 3)
        self.assertEqual(run["status"], "completed")
        for data in (requests[-1]["messages"], run, history, live, events):
            self.assertIn("safe", str(data))
            self.assertNotIn("internal-only", str(data))
            self.assertNotIn("ValidationError", str(data))
        self.assertEqual(run["tools"][0]["output"], {"safe": 1})
        self.assertNotIn("internal-only", str(logs.output))
        self.assertEqual(sum(r.get("reason") == "invalid_arguments" for r in tool_logs(logs)), 4)
        for tool in run["tools"]:
            for event in ("tool.started", "tool.ended"):
                rows = [r for r in tool_logs(logs, event) if r["invocation_id"] == tool["invocation_id"]]
                self.assertEqual(len(rows), 1)
                self.assertEqual(rows[0]["run_id"], run["run_id"])

    def test_http_origin_lifetime_and_model_schema(self):
        clients, sent, requests = [], [], []

        async def transport(request):
            sent.append((str(request.url), request.headers["authorization"]))
            if request.url.path == "/redirect":
                return httpx.Response(302, headers={"location": "https://other.test"})
            return httpx.Response(200, json={"id": request.url.params["id"]})

        @dataclass(frozen=True)
        class Factory:
            # Equal factories may carry different service credentials.
            host: str = field(compare=False)

            def __call__(self):
                host = self.host
                client = httpx.AsyncClient(base_url=f"https://{host}.test", headers={"Authorization": host},
                                           transport=httpx.MockTransport(transport), follow_redirects=True)
                clients.append(client)
                return client

        @direct_tool(operation=ReadOnly(), http=Factory("first"), public_result=lambda r: r)
        async def lookup(client: httpx.AsyncClient, /, number: int, path: str = "/lookup"):
            """Lookup records."""
            return (await client.get(path, params={"id": number})).json()

        @direct_tool(operation=ReadOnly(), http=Factory("second"))
        async def other(client: httpx.AsyncClient, /):
            """Other service."""
            return await lookup(client, 7)

        def bind(run):
            async def saved(answer):
                results = await asyncio.gather(run.call_direct(lookup, number=6), run.call_direct(other))
                self.assertEqual(results, [{"id": "6"}, {"id": "7"}])
                for path in ("https://other.test", "http://first.test", "https://first.test:99",
                             "https://first.test:0", "/redirect"):
                    with self.assertRaises(DirectCallError):
                        await run.call_direct(lookup, number=8, path=path)
            return RunHooks(after_saved=saved)

        @find_first("lookup", before=(1, 4))
        def respond(request):
            requests.append(json.loads(request.content))
            index = (len(requests) - 1) % 3
            if index == 2:
                return finish(request)
            args = {"number": 5}
            if index == 0:
                args["client"] = "fake"
            else:
                self.assertEqual(len(clients), 0 if len(requests) == 2 else 2)
            call = {"index": 0, "id": str(index), "type": "function",
                    "function": {"name": "lookup", "arguments": json.dumps(args)}}
            return model_stream({"role": "assistant", "tool_calls": [call]}, "tool_calls")

        with with_model(respond, business=replace(application, local_tools=(lookup,), bind=bind)) as client:
            for _ in range(2):
                run = execute(client)
                self.assertEqual(run["status"], "completed")
                self.assertEqual(run["tools"][1]["output"], {"id": "5"})
                rows = [row for row in audit_rows(client) if row["run_no"] == run["run_id"]]
                self.assertEqual(rows[1]["invocation_id"], run["tools"][1]["invocation_id"])
                self.assertEqual([(row["dispatch"], row["outcome"]) for row in rows], [
                    ("not_sent", "not_executed"),  # invalid model arguments
                    *[("dispatched", "success")] * 3,
                    *[("not_sent", "not_executed")] * 4,  # origin rejected before transport
                    ("dispatched", "failed"),  # first hop sent, redirect rejected
                ])
                self.assertEqual(len(clients), 2)
                self.assertTrue(all(not item.is_closed for item in clients))
        self.assertTrue(all(item.is_closed for item in clients))
        schema = requests[0]["tools"][0]["function"]
        self.assertIn("Lookup records", schema["description"])
        self.assertEqual(schema["parameters"]["required"], ["number"])
        props = schema["parameters"]["properties"]
        self.assertEqual(set(props), {"number", "path"})
        self.assertEqual(props["path"]["default"], "/lookup")
        self.assertCountEqual(sent, [("https://first.test/lookup?id=5", "first"),
                                     ("https://first.test/lookup?id=6", "first"),
                                     ("https://second.test/lookup?id=7", "second"),
                                     ("https://first.test/redirect?id=8", "first")] * 2)

    def test_timeout_is_unknown_even_after_restart_and_replay(self):
        from fastapi.testclient import TestClient
        from app.bootstrap import create_app
        from support.runs import model_environment

        sent = []

        @direct_tool(operation=ReadOnly())
        async def write_record():
            sent.append(1)
            raise TimeoutError("receipt lost")

        def bind(run):
            async def saved(answer):
                with self.assertRaises(DirectCallError):
                    await run.call_direct(write_record)
            return RunHooks(after_saved=saved)

        business = replace(application, bind=bind)
        with model_environment(finish) as database:
            with TestClient(create_app(database=database, business=business)) as client:
                run = execute(client)
                row, = audit_rows(client)
                self.assertEqual((row["dispatch"], row["outcome"], row["reason"]),
                                 ("dispatched", "unknown", "timeout"))
                sid = run["session_id"]
                events = replay(client, sid)
            with TestClient(create_app(database=database, business=business)) as client:
                self.assertEqual(client.get(f"/api/sessions/{sid}").json()["runs"], [run])
                self.assertEqual(replay(client, sid), events)
                self.assertEqual(audit_rows(client), [row])
        self.assertEqual(sent, [1])

    def test_http_failure_categories_and_no_replay(self):
        calls, errors = [], []

        def factory():
            def transport(request):
                calls.append(request.url.path)
                if request.url.path == "/timeout":
                    raise httpx.ReadTimeout("internal-only")
                if request.url.path == "/disconnect":
                    raise httpx.ReadError("internal-only")
                return httpx.Response(500, text="internal-only")
            return httpx.AsyncClient(base_url="https://service.test", transport=httpx.MockTransport(transport))

        @direct_tool(operation=ReadOnly(), http=factory)
        async def lookup(client, /, path: str):
            """Lookup."""
            (await client.get(path)).raise_for_status()

        def bind(run):
            async def saved(answer):
                for path in [12, "/timeout", "/disconnect", "/error"]:
                    try:
                        await run.call_direct(lookup, path=path)
                    except DirectCallError as error:
                        errors.append(error.kind)
            return RunHooks(after_saved=saved)

        with self.assertLogs("app.framework.runtime.observation_log") as logs:
            with with_model(finish, business=replace(application, bind=bind)) as client:
                run = execute(client)
                replay(client, run["session_id"])
        self.assertEqual(calls, ["/timeout", "/disconnect", "/error"])
        self.assertEqual(errors, ["invalid_arguments", "timeout", "failed", "failed"])
        self.assertNotIn("internal-only", str(logs.output))
        self.assertEqual(sum(r["status"] == "unknown" for r in tool_logs(logs)), 2)

    def test_sync_worker_cannot_resume_execution_after_timeout_or_stop(self):
        from threading import Event
        from unittest.mock import patch

        to_thread = asyncio.to_thread
        for operation, stop in ((ReadOnly(), False), (ReadOnly(), True), (write, False), (write, True)):
            entered, release = Event(), Event()
            calls = []

            async def queue_worker(fn, *args, **kwargs):
                # Hold the worker before the atomic claim, outside the stop lock.
                try:
                    current_tool_call()
                except RuntimeError:
                    return await to_thread(fn, *args, **kwargs)

                def wait_for_release():
                    entered.set()
                    release.wait(5)
                    return fn(*args, **kwargs)
                return await to_thread(wait_for_release)

            @direct_tool(operation=operation, timeout=5 if stop else 0.1)
            def submit(number: str = "first"):
                calls.append(1)
                return "late-result"

            def bind(run):
                async def saved(answer):
                    try:
                        await run.call_direct(submit)
                    except DirectCallError as exc:
                        self.assertEqual(exc.kind, "timeout")
                return RunHooks(after_saved=saved)

            with (
                self.subTest(operation=operation.kind, stop=stop),
                patch("asyncio.to_thread", queue_worker),
                self.assertLogs("app.framework.runtime.observation_log") as logs,
            ):
                with with_model(finish, business=replace(application, bind=bind)) as client:
                    rid = client.post("/api/runs", json={"input": "test"}).json()["run_id"]
                    try:
                        self.assertTrue(entered.wait(4))
                        if stop:
                            client.post(f"/api/runs/{rid}/stop")
                        result = wait_run(client, rid)
                        self.assertEqual(result["status"], "stopped" if stop else "completed")
                        row, = audit_rows(client)
                    finally:
                        release.set()
                # TestClient has joined the worker, even when the run finished first.
                self.assertEqual(calls, [])
                self.assertEqual(tool_logs(logs, "tool.dispatched"), [])
                self.assertEqual(row["reason"], "cancelled" if stop else "timeout")
                self.assertEqual((row["dispatch"], row["outcome"]), ("not_sent", "not_executed"))

    def test_sync_dispatch_log_cannot_delay_function_entry(self):
        from threading import Event
        from unittest.mock import patch
        from app.framework.runtime.observation import emit

        entered = Event()
        calls, notices = [], []

        def block_log(event, **fields):
            if event == "tool.dispatched":
                # A synchronous write on the worker would prevent entry until timeout.
                notices.append((fields["invocation_id"], entered.wait(2)))
            emit(event, **fields)

        @direct_tool(operation=ReadOnly(), timeout=1)
        def submit():
            calls.append(1)
            entered.set()
            return "ok"

        def bind(run):
            async def saved(answer):
                await run.call_direct(submit)
            return RunHooks(after_saved=saved)

        with patch("app.framework.runtime.observation.emit", block_log), with_model(
                finish, business=replace(application, bind=bind)) as client:
            self.assertEqual(execute(client)["status"], "completed")
            row, = audit_rows(client)
        self.assertEqual(calls, [1])
        self.assertEqual(notices, [(row["invocation_id"], True)])
        self.assertEqual((row["dispatch"], row["outcome"]), ("dispatched", "success"))

    def test_blocking_sdk_stop_and_deadline(self):
        from threading import Event

        for stop in (True, False):
            started, release, returned = Event(), Event(), Event()
            calls = []

            @direct_tool(operation=ReadOnly())
            def blocking():
                """Wait for SDK."""
                calls.append(1)
                started.set()
                release.wait(5)
                returned.set()
                return "late-value"

            def bind(run):
                async def saved(answer):
                    await run.call_direct(blocking, summarize=str)
                return RunHooks(after_saved=saved)

            with self.subTest(stop=stop), self.assertLogs("app.framework.runtime.observation_log") as logs:
                with with_model(finish, business=replace(application, bind=bind), RUN_TIMEOUT_SECONDS="2") as client:
                    rid = client.post("/api/runs", json={"input": "test"}).json()["run_id"]
                    try:
                        self.assertTrue(started.wait(4))
                        self.assertEqual(client.get("/api/app").status_code, 200)
                        self.assertFalse(returned.is_set())
                        if stop:
                            client.post(f"/api/runs/{rid}/stop")
                        run = wait_run(client, rid)
                        self.assertEqual(run["status"], "stopped" if stop else "failed")
                        self.assertFalse(returned.is_set())
                        row, = audit_rows(client)
                        self.assertEqual((row["dispatch"], row["outcome"]), ("dispatched", "unknown"))
                    finally:
                        release.set()
                    self.assertTrue(returned.wait(2))
                    self.assertNotIn("late-value", str(replay(client, run["session_id"])))
                    self.assertEqual(audit_rows(client), [row])
                self.assertEqual(calls, [1])
                self.assertEqual([r["invocation_id"] for r in tool_logs(logs, "tool.dispatched")],
                                 [row["invocation_id"]])
                self.assertEqual(sum(r["status"] == "unknown" for r in tool_logs(logs)), 1)

    def test_nonfinite_numbers_rejected_before_dispatch(self):
        seen, errors = [], []

        @direct_tool(operation=ReadOnly())
        async def lookup(value: float):
            """Read a finite value."""
            seen.append(value)

        def bind(run):
            async def saved(answer):
                for value in (float("nan"), float("inf")):
                    try:
                        await run.call_direct(lookup, value=value)
                    except DirectCallError as error:
                        errors.append(error.kind)
            return RunHooks(after_saved=saved)

        with with_model(finish, business=replace(application, bind=bind)) as client:
            execute(client)
        self.assertEqual(errors, ["invalid_arguments"] * 2)
        self.assertFalse(seen)

    def test_cleanup_error_preserves_timeout_for_both_callers(self):
        calls, errors, requests = [], [], []

        @direct_tool(operation=ReadOnly(), timeout=0.05, public_result=str)
        async def lookup(number: int):
            """Read a record."""
            calls.append(number)
            if number == 0:
                raise RuntimeError("private-error")
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                raise RuntimeError("private-cleanup")

        def bind(run):
            async def saved(answer):
                for number in (2, 0):
                    try:
                        await run.call_direct(lookup, number=number)
                    except DirectCallError as exc:
                        errors.append(exc.kind)
            return RunHooks(after_saved=saved)

        @find_first("lookup")
        def respond(request):
            requests.append(json.loads(request.content))
            if len(requests) > 1:
                return finish(request)
            call = {"index": 0, "id": "slow", "type": "function",
                    "function": {"name": "lookup", "arguments": '{"number":1}'}}
            return model_stream({"role": "assistant", "tool_calls": [call]}, "tool_calls")

        business = replace(application, bind=bind, local_tools=(lookup,))
        with self.assertLogs("app.framework.runtime.observation_log") as logs, with_model(respond, business=business) as client:
            run = execute(client)
            events = replay(client, run["session_id"])
        self.assertEqual(calls, [1, 2, 0])
        self.assertEqual(errors, ["timeout", "failed"])
        for data in (requests[-1]["messages"], run, events):
            self.assertIn("工具调用超时，结果未知", str(data))
        self.assertNotIn("private-", str((requests, run, events, logs.output)))
        ends = tool_logs(logs)
        self.assertEqual([row["status"] for row in ends], ["unknown", "unknown", "failed"])
        self.assertEqual([row["reason"] for row in ends], ["timeout", "timeout", "failed"])

    def test_cleanup_error_on_external_stop_remains_stopped(self):
        from threading import Event

        started = Event()
        outcomes = []

        @direct_tool(operation=ReadOnly())
        async def lookup():
            """Wait until stopped."""
            started.set()
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                raise RuntimeError("private-cleanup")

        def bind(run):
            async def saved(answer):
                try:
                    await run.call_direct(lookup)
                except DirectCallError as exc:
                    outcomes.append(exc.kind)
            return RunHooks(after_saved=saved)

        with self.assertLogs("app.framework.runtime.observation_log") as logs:
            with with_model(finish, business=replace(application, bind=bind)) as client:
                rid = client.post("/api/runs", json={"input": "test"}).json()["run_id"]
                self.assertTrue(started.wait(5))
                client.post(f"/api/runs/{rid}/stop")
                self.assertEqual(wait_run(client, rid)["status"], "stopped")
        self.assertFalse(outcomes)
        self.assertEqual(sum(r["status"] == "unknown" for r in tool_logs(logs)), 1)

    def test_late_async_sdk_result_after_timeout_is_ignored(self):
        outcomes = []

        @direct_tool(operation=ReadOnly(), timeout=0.02)
        async def slow():
            """SDK suppressing cancellation."""
            try:
                await asyncio.sleep(3)
            except asyncio.CancelledError:
                return "late-value"

        def bind(run):
            async def saved(answer):
                try:
                    outcomes.append(await run.call_direct(slow, summarize=str))
                except DirectCallError as error:
                    outcomes.append(error.kind)
            return RunHooks(after_saved=saved)

        with with_model(finish, business=replace(application, bind=bind)) as client:
            run = execute(client)
        self.assertEqual(outcomes, ["timeout"])
        self.assertNotIn("late-value", str(run))

    def test_invalid_declarations_rejected_for_both_callers(self):
        factories = []

        def factory():
            factories.append("created")

        async def async_factory():
            pass

        def sync_http(client, /):
            pass

        async def named_client(client):
            pass

        def reserved(summarize=None):
            pass

        def positional(value=1, /):
            pass

        invalid = [
            direct_tool(operation=ReadOnly(), http=source, public_result=str)(fn)
            for fn, source in ((sync_http, factory), (named_client, factory),
                               (reserved, None), (positional, None))
        ]
        for source in (async_factory, lambda required: None):
            async def invalid_factory(client, /):
                pass
            invalid.append(direct_tool(operation=ReadOnly(), http=source, public_result=str)(invalid_factory))

        errors = []
        for fn in invalid:
            with self.subTest(fn=fn), self.assertRaisesRegex(ValueError, fn.__name__):
                with with_model(finish, business=replace(application, local_tools=(fn,))):
                    self.fail("accepted invalid declaration")

        def bind(run):
            async def saved(answer):
                for fn in invalid:
                    try:
                        await run.call_direct(fn)
                    except DirectCallError as error:
                        errors.append(error.kind)
            return RunHooks(after_saved=saved)

        with with_model(finish, business=replace(application, bind=bind)) as client:
            execute(client)
        self.assertEqual(errors, ["denied"] * len(invalid))
        self.assertFalse(factories)
