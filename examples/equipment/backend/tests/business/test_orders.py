from dataclasses import replace
from unittest import TestCase

from app.business import application
from app.business.orders import ensure_order, metadata
from app.extensions import RunHooks
from test_runs import model_stream, wait_run, with_model


A = {"workshop_id": "W01", "device_id": "A08"}


def submit(client, path="/api/runs", **kwargs):
    response = client.post(path, **kwargs)
    response.raise_for_status()
    return wait_run(client, response.json()["run_id"])


def start(bind):
    business = replace(application, bind=bind, local_tools=(), database=None)
    return with_model(lambda _: model_stream({"content": "报告"}, "stop"), business=business)


def prepare(client):
    engine = client.app.state.runs.store.engine
    engine.update_execution_options(schema_translate_map={"agent_app": None, "equipment": None})

    async def migrate():
        async with engine.begin() as conn:
            await conn.run_sync(metadata.create_all)

    client.portal.call(migrate)


class OrderTests(TestCase):
    def test_two_archive_failures_then_success_and_new_question(self):
        receipts = {}

        def bind(run):
            async def archive(answer):
                receipts[run.run_id] = await ensure_order(run)
                if len(receipts) <= 2:
                    raise TimeoutError

            return RunHooks(after_saved=archive)

        with start(bind) as client:
            prepare(client)
            question = {"input": "请报修", "context": A}
            runs = [submit(client, json=question)]
            for _ in range(2):
                runs.append(submit(client, f"/api/runs/{runs[-1]['run_id']}/retry"))
            runs.append(submit(client, json={**question, "session_id": runs[0]["session_id"]}))
            a, b, c, d = [r["run_id"] for r in runs]
            self.assertEqual([r["status"] for r in runs], ["failed", "failed", "completed", "completed"])
            self.assertEqual([r["retry_of_run_id"] for r in runs], [None, a, b, None])
            self.assertEqual([r["original_run_id"] for r in runs], [a, a, a, d])
            self.assertEqual(list(receipts), [a, b, c, d])
            self.assertEqual(len({receipts[a], receipts[b], receipts[c]}), 1)
            self.assertNotEqual(receipts[d], receipts[a])

    def test_lost_confirmation_then_switch_and_revoke(self):
        from contextlib import asynccontextmanager
        from unittest.mock import patch
        from sqlalchemy import event
        from app.business.devices import DeviceRef, fleet

        class LostConfirmation:
            def __init__(self, run):
                self.run = run

            def __getattr__(self, name):
                return getattr(self.run, name)

            @asynccontextmanager
            async def transaction(self):
                async with self.run.transaction() as conn:
                    yield conn
                raise TimeoutError("private")

        def bind(run):
            async def archive(answer):
                await ensure_order(LostConfirmation(run) if run.input == "报修" and not run.retry_of_run_id else run)

            return RunHooks(after_saved=archive)

        with start(bind) as client:
            prepare(client)
            operations = []

            @event.listens_for(client.app.state.runs.store.engine.sync_engine, "before_cursor_execute")
            def observe(conn, cursor, statement, params, context, many):
                if "work_orders" in statement:
                    operations.append((statement.split()[0], params))

            first = submit(client, json={"input": "报修", "context": A})
            self.assertEqual(first["status"], "failed")
            self.assertEqual(first["error"], "维修工单未确认，请核对后重试")
            submit(client, json={"input": "报修 B", "session_id": first["session_id"],
                                 "context": {**A, "device_id": "B09"}})
            operations.clear()
            retry = submit(client, f"/api/runs/{first['run_id']}/retry")
            self.assertEqual(retry["status"], "completed")
            self.assertEqual(operations, [("SELECT", (first["run_id"], "W01", "A08", "repair"))])
            operations.clear()
            with patch.dict(fleet):
                del fleet[DeviceRef(**A)]
                self.assertEqual(client.post(f"/api/runs/{retry['run_id']}/retry").status_code, 403)
            self.assertFalse(operations)
