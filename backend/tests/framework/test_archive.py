import asyncio
import json
import time
from dataclasses import replace
from threading import Event
from unittest import TestCase
from unittest.mock import AsyncMock, patch

from sqlalchemy import event, text

from app.bootstrap import application
from app.extensions import ReadOnly, RunHooks, tool_policy
from support.run_tasks import assert_timeout_record
from support.runs import find_response, model_stream, wait_run, with_model, replay


def respond(request):
    return model_stream({"content": "visible"}, "stop")


class ArchiveTests(TestCase):
    def test_lost_confirmation_retries_share_one_write_but_manual_resubmit_is_new(self):
        attempts = []
        writes = {}

        def bind(run):
            async def save(answer):
                attempts.append((run.run_id, run.retry_of_run_id, run.original_run_id))
                writes.setdefault(run.original_run_id, (run.run_id, answer))
                if len(attempts) <= 2:
                    raise TimeoutError("confirmation lost")

            return RunHooks(after_saved=save)

        with with_model(respond, business=replace(application, bind=bind)) as client:
            first = client.post("/api/runs", json={"input": "save"}).json()
            original = first["run_id"]
            self.assertEqual(wait_run(client, original)["status"], "failed")
            retry = client.post(f"/api/runs/{original}/retry").json()["run_id"]
            self.assertEqual(wait_run(client, retry)["status"], "failed")
            final = client.post(f"/api/runs/{retry}/retry").json()["run_id"]
            self.assertEqual(wait_run(client, final)["status"], "completed")
            manual = client.post("/api/runs", json={"session_id": first["session_id"], "input": "save"}).json()["run_id"]
            self.assertEqual(wait_run(client, manual)["status"], "completed")
            self.assertEqual(attempts, [(original, None, original), (retry, original, original),
                                        (final, retry, original), (manual, None, manual)])
            self.assertEqual(writes, {original: (original, "visible"), manual: (manual, "visible")})

    def test_tool_preamble_does_not_count_as_a_final_answer(self):
        archived = []

        @tool_policy(ReadOnly())
        def lookup() -> str:
            """Read device status."""
            return "ok"

        async def archive(answer):
            archived.append(answer)

        call = {"index": 0, "id": "lookup", "type": "function",
                "function": {"name": "lookup", "arguments": "{}"}}
        responses = iter([find_response("lookup"),
                          model_stream({"content": "查询中", "tool_calls": [call]}, "tool_calls"),
                          model_stream({"content": " "}, "stop")])
        app = replace(application, local_tools=(lookup,), bind=lambda run: RunHooks(after_saved=archive))
        with with_model(lambda _: next(responses), business=app) as client:
            rid = client.post("/api/runs", json={"input": "report"}).json()["run_id"]
            run = wait_run(client, rid)
            self.assertEqual(run["tools"][0]["output"], "ok")
            self.assertEqual(run["status"], "failed")
            self.assertEqual(archived, [])

    def test_blank_reply_never_archives_or_advances_history(self):
        archived = []

        async def archive(answer):
            archived.append(answer)

        replies = iter(["valid", "", " \t\n "])
        app = replace(application, bind=lambda run: RunHooks(after_saved=archive))
        with with_model(lambda _: model_stream({"content": next(replies)}, "stop"), business=app) as client:
            first = client.post("/api/runs", json={"input": "first"}).json()
            sid, head = first["session_id"], first["run_id"]
            self.assertEqual(wait_run(client, head)["status"], "completed")
            for _ in range(2):
                ids = client.post("/api/runs", json={"session_id": sid, "input": "report"}).json()
                run = wait_run(client, ids["run_id"])
                self.assertEqual(run["status"], "failed")
                self.assertEqual(client.get(f"/api/sessions/{sid}").json()["context_head_run_id"], head)
            self.assertEqual(archived, ["valid"])

    def test_invalid_failure_constants_cannot_block_retry(self):
        from app.extensions import BusinessFailure
        from app.framework.runtime.errors import failure

        class InvalidCode(BusinessFailure):
            code = "x" * 65
            public_message = "请核对报告"

        self.assertEqual(failure(InvalidCode()), ("business_error", InvalidCode.public_message))

        async def archive(answer):
            raise InvalidCode("private")

        app = replace(application, bind=lambda run: RunHooks(after_saved=archive))
        with with_model(respond, business=app) as client:
            rid = client.post("/api/runs", json={"input": "report"}).json()["run_id"]
            run = wait_run(client, rid)
            self.assertEqual((run["status"], run["error"]), ("failed", InvalidCode.public_message))
            InvalidCode.code = "x" * 64
            InvalidCode.public_message = "invalid\x00message"
            self.assertEqual(failure(InvalidCode()), (InvalidCode.code, BusinessFailure.public_message))
            retry = client.post(f"/api/runs/{rid}/retry")
            self.assertEqual(retry.status_code, 202)
            self.assertEqual(wait_run(client, retry.json()["run_id"])["status"], "failed")

    def test_saved_answer_waits_for_archive_but_survives_optional_notification_failure(self):
        entered, release = Event(), asyncio.Event()
        notify = AsyncMock(side_effect=OSError("optional notification failed"))
        requests = []

        def model(request):
            requests.append(json.loads(request.content)["messages"])
            return respond(request)

        async def archive(answer):
            entered.set()
            await release.wait()
            try:
                await notify(answer)
            except OSError:
                pass

        app = replace(application, bind=lambda run: RunHooks(after_saved=archive))
        with with_model(model, business=app) as client:
            ids = client.post("/api/runs", json={"input": "report"}).json()
            rid, sid = ids["run_id"], ids["session_id"]
            self.assertTrue(entered.wait(5))
            live = client.get(f"/api/runs/{rid}").json()
            self.assertEqual((live["answer"], live["status"]), ("visible", "running"))
            self.assertIsNone(client.get(f"/api/sessions/{sid}").json()["context_head_run_id"])
            client.portal.call(release.set)
            self.assertEqual(wait_run(client, rid)["status"], "completed")
            notify.assert_awaited_once_with("visible")
            self.assertEqual(replay(client, sid)[-1]["status"], "completed")
            self.assertEqual(client.post(f"/api/runs/{rid}/stop").json()["status"], "completed")
            follow = client.post("/api/runs", json={"input": "again", "session_id": sid}).json()
            self.assertEqual(wait_run(client, follow["run_id"])["base_run_id"], rid)
            self.assertIn("visible", str(requests[-1]))

    def test_business_error_uses_only_class_constants(self):
        from app.extensions import BusinessFailure

        class ArchiveUnconfirmed(BusinessFailure):
            code = "archive_unconfirmed"
            public_message = "报告归档未确认，请核对后重试"

        async def archive(answer):
            error = ArchiveUnconfirmed("secret")
            error.public_message = "secret"
            raise error

        app = replace(application, bind=lambda run: RunHooks(after_saved=archive))
        with with_model(respond, business=app) as client:
            ids = client.post("/api/runs", json={"input": "report"}).json()
            run = wait_run(client, ids["run_id"])
            self.assertEqual((run["status"], run["answer"], run["error"]),
                             ("failed", "visible", ArchiveUnconfirmed.public_message))
            end = replay(client, ids["session_id"])[-1]
            self.assertEqual(end["error"], run["error"])

    def test_stop_targets_only_waiting_middleware_or_archive(self):
        from agentscope.middleware import MiddlewareBase

        for stage in ("middleware", "archive"):
            with self.subTest(stage=stage):
                entered, cancelled = Event(), Event()

                async def pause(answer):
                    entered.set()
                    try:
                        await asyncio.Event().wait()
                    finally:
                        cancelled.set()

                class Hold(MiddlewareBase):
                    async def on_reply(self, agent, input_kwargs, next_handler):
                        await pause(None)
                        async for event in next_handler(**input_kwargs):
                            yield event

                def bind(run):
                    if run.input != "pause":
                        return RunHooks()
                    return RunHooks(middlewares=(Hold(),)) if stage == "middleware" else RunHooks(after_saved=pause)

                with with_model(respond, business=replace(application, bind=bind)) as client:
                    rid = client.post("/api/runs", json={"input": "pause"}).json()["run_id"]
                    self.assertTrue(entered.wait(8))
                    other = client.post("/api/runs", json={"input": "other"}).json()["run_id"]
                    self.assertEqual(client.post(f"/api/runs/{rid}/stop").status_code, 202)
                    self.assertTrue(cancelled.wait(3))
                    run = wait_run(client, rid)
                    self.assertEqual(run["status"], "stopped")
                    if stage == "archive":
                        self.assertEqual(run["answer"], "visible")
                    self.assertEqual(wait_run(client, other)["status"], "completed")

    def test_archive_uses_run_deadline_and_requires_confirmed_sdk_state(self):
        entered = Event()

        async def archive(answer):
            entered.set()
            await asyncio.Event().wait()

        app = replace(application, bind=lambda run: RunHooks(after_saved=archive))
        with with_model(respond, business=app, RUN_TIMEOUT_SECONDS="3") as client:
            storage = client.app.state.runs.service.storage
            with patch.object(storage, "update_session_state", side_effect=OSError("private")):
                rid = client.post("/api/runs", json={"input": "save"}).json()["run_id"]
                run = wait_run(client, rid)
                self.assertEqual((run["status"], run["answer"]), ("failed", "visible"))
                self.assertFalse(entered.is_set())
            rid = client.post("/api/runs", json={"input": "timeout"}).json()["run_id"]
            run = wait_run(client, rid)
            self.assertTrue(entered.is_set())
            self.assertEqual((run["status"], run["answer"]), ("failed", "visible"))
            self.assertIn("超时", run["error"])

    def test_cancelled_archive_cannot_start_business_work(self):
        for reason in ("timeout", "stop"):
            with self.subTest(reason=reason):
                entered = Event()
                rejected = []

                def bind(run):
                    async def archive(answer):
                        entered.set()
                        try:
                            await asyncio.Event().wait()
                        except asyncio.CancelledError:
                            try:
                                async with run.transaction():
                                    pass
                            except RuntimeError as exc:
                                rejected.append(str(exc))
                            try:
                                await run.call_mcp("unused", "lookup", {})
                            except RuntimeError as exc:
                                rejected.append(str(exc))

                    return RunHooks(after_saved=archive)

                app = replace(application, bind=bind)
                with with_model(respond, business=app, RUN_TIMEOUT_SECONDS="2") as client:
                    rid = client.post("/api/runs", json={"input": "report"}).json()["run_id"]
                    self.assertTrue(entered.wait(5))
                    if reason == "stop":
                        self.assertEqual(client.post(f"/api/runs/{rid}/stop").status_code, 202)
                    run = wait_run(client, rid)
                    self.assertEqual(rejected, ["Run is no longer active"] * 2)
                    self.assertEqual(run["status"], "stopped" if reason == "stop" else "failed")
                    if reason == "timeout":
                        self.assertIn("超时", run["error"])

    def test_blocking_archive_cannot_start_work_past_deadline_before_cancellation(self):
        entries = []
        rejected = []

        def bind(run):
            async def archive(answer):
                time.sleep(1.25)
                try:
                    await run.call_mcp("unused", "lookup", {})
                except RuntimeError:
                    rejected.append("tool")
                try:
                    async with run.transaction() as conn:
                        entries.append("transaction")
                        await conn.execute(text("SELECT observe_business_entry()"))
                except RuntimeError:
                    rejected.append("sql")

            return RunHooks(after_saved=archive)

        app = replace(application, bind=bind)
        with with_model(respond, business=app, RUN_TIMEOUT_SECONDS="1") as client, \
             patch("app.framework.tools.runtime.RunTools.call") as tool:
            engine = client.app.state.runs.service.engine

            # Include pooled connections without disposing the pool while the
            # startup expiry sweep still owns a SQLite connection.
            @event.listens_for(engine.sync_engine, "checkout")
            def observe(connection, _record, _proxy):
                connection.create_function("observe_business_entry", 0, lambda: entries.append("sql"))

            with self.assertLogs("app.framework.runtime.observation_log", "WARNING") as log:
                ids = client.post("/api/runs", json={"input": "report"}).json()
                run = wait_run(client, ids["run_id"])
            assert_timeout_record(log, ids["run_id"], "run")
            self.assertEqual((run["status"], run["error"], run["answer"]), ("failed", "本次请求超时。", "visible"))
            self.assertIsNone(client.get(f"/api/sessions/{ids['session_id']}").json()["context_head_run_id"])
            self.assertEqual(entries, [])
            tool.assert_not_awaited()
            self.assertEqual(rejected, ["tool", "sql"])

    def test_archive_returning_after_run_deadline_cannot_advance_context(self):
        messages = []
        cancelled = Event()

        def model(request):
            messages.append(json.loads(request.content)["messages"])
            return model_stream({"content": f"answer-{len(messages)}"}, "stop")

        async def archive(answer):
            if answer == "answer-2":
                try:
                    await asyncio.Event().wait()
                except asyncio.CancelledError:
                    cancelled.set()

        app = replace(application, bind=lambda run: RunHooks(after_saved=archive))
        with with_model(model, business=app, RUN_TIMEOUT_SECONDS="1.5") as client:
            first = client.post("/api/runs", json={"input": "first"}).json()
            sid = first["session_id"]
            self.assertEqual(wait_run(client, first["run_id"])["status"], "completed")
            run = client.post("/api/runs", json={"input": "report", "session_id": sid}).json()
            result = wait_run(client, run["run_id"])
            self.assertTrue(cancelled.is_set())
            self.assertEqual((result["status"], result["error"], result["answer"]),
                             ("failed", "本次请求超时。", "answer-2"))
            follow = client.post("/api/runs", json={"input": "next", "session_id": sid}).json()
            self.assertEqual(wait_run(client, follow["run_id"])["base_run_id"], first["run_id"])
            self.assertIn("answer-1", str(messages[-1]))
            self.assertNotIn("answer-2", str(messages[-1]))

    def test_retry_restores_a_and_only_confirmed_archive_replaces_c(self):
        messages = []
        waiting = Event()

        def model(request):
            messages.append(str(json.loads(request.content)["messages"]))
            return model_stream({"content": f"answer-{len(messages)}"}, "stop")

        async def archive(answer):
            if answer == "answer-4":
                raise ValueError("private")
            if answer == "answer-5":
                waiting.set()
                await asyncio.Event().wait()

        app = replace(application, bind=lambda run: RunHooks(after_saved=archive))
        with with_model(model, business=app) as client:
            sid = None

            def submit(question):
                body = {"input": question}
                if sid:
                    body["session_id"] = sid
                ids = client.post("/api/runs", json=body).json()
                return wait_run(client, ids["run_id"])

            a = submit("A")
            sid = a["session_id"]
            b, c = submit("B"), submit("C")
            for expected in ("failed", "stopped", "completed"):
                rid = client.post(f"/api/runs/{b['run_id']}/retry").json()["run_id"]
                if expected == "stopped":
                    self.assertTrue(waiting.wait(8))
                    client.post(f"/api/runs/{rid}/stop")
                retry = wait_run(client, rid)
                self.assertEqual(retry["status"], expected)
                self.assertIn("answer-1", messages[-1])
                self.assertNotIn("answer-2", messages[-1])
                self.assertNotIn("answer-3", messages[-1])
                head = client.get(f"/api/sessions/{sid}").json()["context_head_run_id"]
                self.assertEqual(head, rid if expected == "completed" else c["run_id"])
            self.assertEqual(submit("continue")["base_run_id"], rid)
            self.assertIn("answer-6", messages[-1])
            self.assertNotIn("answer-3", messages[-1])

    def test_stop_accepts_a_future_returned_by_the_archive(self):
        waiting = Event()

        def archive(answer):
            pending = asyncio.get_running_loop().create_future()
            waiting.set()
            return pending

        app = replace(application, bind=lambda run: RunHooks(after_saved=archive))
        with with_model(respond, business=app) as client:
            rid = client.post("/api/runs", json={"input": "report"}).json()["run_id"]
            self.assertTrue(waiting.wait(8))
            self.assertEqual(client.post(f"/api/runs/{rid}/stop").status_code, 202)
            self.assertEqual(wait_run(client, rid)["status"], "stopped")

    def test_after_saved_returning_no_awaitable_is_a_configuration_error(self):
        from app.framework.runtime.errors import HookConfigurationError

        def archive(answer):
            return None

        app = replace(application, bind=lambda run: RunHooks(after_saved=archive))
        with with_model(respond, business=app) as client:
            rid = client.post("/api/runs", json={"input": "report"}).json()["run_id"]
            run = wait_run(client, rid)
            self.assertEqual((run["status"], run["error"]),
                             ("failed", HookConfigurationError.public_message))
