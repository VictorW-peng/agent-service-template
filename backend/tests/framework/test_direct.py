import asyncio
import json
from dataclasses import dataclass, field, replace
from unittest import TestCase

import httpx

from app.bootstrap import application
from app.extensions import DirectCallError, RunHooks, direct_tool
from support.runs import find_first, model_stream, replay, wait_run, with_model


def finish(request):
    return model_stream({"content": "done"}, "stop")


def execute(client):
    rid = client.post("/api/runs", json={"input": "test"}).json()["run_id"]
    return wait_run(client, rid)


class DirectTests(TestCase):
    def test_business_only_after_saved(self):
        received, requests, calls = [], [], []

        @direct_tool(public_result=lambda r: {"safe": r["id"]})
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

        @direct_tool(timeout=0.05)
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

        with self.assertLogs("uvicorn.error.mcp_audit") as logs:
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
        self.assertEqual(sum("phase=finished" in line for line in logs.output), 8)
        self.assertTrue(any("status=unknown" in line and "phase=finished" in line for line in logs.output))

    def test_model_requires_projection_and_finite_timeout(self):
        for value in (0, -1, True, float("inf"), float("nan")):
            with self.assertRaises(ValueError):
                direct_tool(timeout=value)

        @direct_tool()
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

        @direct_tool(public_result=public)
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

        with self.assertLogs("uvicorn.error.mcp_audit") as logs:
            with with_model(respond, business=replace(application, local_tools=(lookup,))) as client:
                ids = client.post("/api/runs", json={"input": "test"}).json()
                sid = ids["session_id"]
                live = replay(client, sid, opened=opened)
                run = wait_run(client, ids["run_id"])
                history = client.get(f"/api/sessions/{sid}").json()
                events = replay(client, sid)
        self.assertEqual(calls, [1, 2, 3, 4])
        self.assertEqual(len(projections), 3)
        self.assertEqual(run["status"], "completed")
        for data in (requests[-1]["messages"], run, history, live, events):
            self.assertIn("safe", str(data))
            self.assertNotIn("internal-only", str(data))
            self.assertNotIn("ValidationError", str(data))
        self.assertEqual(run["tools"][0]["output"], {"safe": 1})
        self.assertNotIn("internal-only", str(logs.output))
        self.assertEqual(sum("status=invalid_arguments" in line for line in logs.output), 4)
        for tool in run["tools"]:
            lines = [line for line in logs.output if tool["invocation_id"] in line]
            self.assertEqual(len(lines), 2)
            self.assertTrue(all(f"run={run['run_id']} initiator=model source=local" in line for line in lines))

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

        @direct_tool(http=Factory("first"), public_result=lambda r: r)
        async def lookup(client: httpx.AsyncClient, /, number: int, path: str = "/lookup"):
            """Lookup records."""
            return (await client.get(path, params={"id": number})).json()

        @direct_tool(http=Factory("second"))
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

        @direct_tool(http=factory)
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

        with self.assertLogs("uvicorn.error.mcp_audit") as logs:
            with with_model(finish, business=replace(application, bind=bind)) as client:
                run = execute(client)
                replay(client, run["session_id"])
        self.assertEqual(calls, ["/timeout", "/disconnect", "/error"])
        self.assertEqual(errors, ["invalid_arguments", "timeout", "failed", "failed"])
        self.assertNotIn("internal-only", str(logs.output))
        self.assertEqual(sum("status=unknown" in line and "phase=finished" in line for line in logs.output), 2)

    def test_blocking_sdk_stop_and_deadline(self):
        from threading import Event

        for stop in (True, False):
            started, release, returned = Event(), Event(), Event()
            calls = []

            @direct_tool()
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

            with self.subTest(stop=stop), self.assertLogs("uvicorn.error.mcp_audit") as logs:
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
                    finally:
                        release.set()
                    self.assertTrue(returned.wait(2))
                    self.assertNotIn("late-value", str(replay(client, run["session_id"])))
                self.assertEqual(calls, [1])
                self.assertEqual(sum("phase=finished" in line and "status=unknown" in line for line in logs.output), 1)

    def test_nonfinite_numbers_rejected_before_dispatch(self):
        seen, errors = [], []

        @direct_tool()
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

        @direct_tool(timeout=0.05, public_result=str)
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
        with self.assertLogs("uvicorn.error.mcp_audit") as logs, with_model(respond, business=business) as client:
            run = execute(client)
            events = replay(client, run["session_id"])
        self.assertEqual(calls, [1, 2, 0])
        self.assertEqual(errors, ["timeout", "failed"])
        for data in (requests[-1]["messages"], run, events):
            self.assertIn("工具调用超时，结果未知", str(data))
        self.assertNotIn("private-", str((requests, run, events, logs.output)))
        ends = [line for line in logs.output if "phase=finished" in line]
        self.assertEqual([line.split("status=")[1].split()[0] for line in ends], ["unknown", "unknown", "failed"])

    def test_cleanup_error_on_external_stop_remains_stopped(self):
        from threading import Event

        started = Event()
        outcomes = []

        @direct_tool()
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

        with self.assertLogs("uvicorn.error.mcp_audit") as logs:
            with with_model(finish, business=replace(application, bind=bind)) as client:
                rid = client.post("/api/runs", json={"input": "test"}).json()["run_id"]
                self.assertTrue(started.wait(5))
                client.post(f"/api/runs/{rid}/stop")
                self.assertEqual(wait_run(client, rid)["status"], "stopped")
        self.assertFalse(outcomes)
        self.assertEqual(sum("phase=finished" in line and "status=unknown" in line for line in logs.output), 1)

    def test_late_async_sdk_result_after_timeout_is_ignored(self):
        outcomes = []

        @direct_tool(timeout=0.02)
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
            direct_tool(http=source, public_result=str)(fn)
            for fn, source in ((sync_http, factory), (named_client, factory),
                               (reserved, None), (positional, None))
        ]
        for source in (async_factory, lambda required: None):
            async def invalid_factory(client, /):
                pass
            invalid.append(direct_tool(http=source, public_result=str)(invalid_factory))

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
