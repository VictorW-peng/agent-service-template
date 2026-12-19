import asyncio
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from threading import Event

from fastapi.testclient import TestClient
from sqlalchemy import event

from app.framework.agentscope.schema import sdk_schema
from app.main import create_app
from support.http_fixture import sqlite_database
from support.runs import model_environment, model_stream, wait_run, with_model


class SQLiteFixtureTests(unittest.IsolatedAsyncioTestCase):
    async def test_failed_setup_rolls_back_both_schemas_and_releases_the_file(self):
        path = Path(self.enterContext(tempfile.TemporaryDirectory()), "test.db")
        sdk = sdk_schema().metadata

        def fail(*args, **kwargs):
            raise RuntimeError("setup interrupted")

        event.listen(sdk, "after_create", fail)
        try:
            with self.assertRaisesRegex(RuntimeError, "setup interrupted"):
                async with sqlite_database(path)():
                    self.fail("opened partial database")
        finally:
            event.remove(sdk, "after_create", fail)
        with closing(sqlite3.connect(path)) as db:
            self.assertEqual(db.execute("SELECT name FROM sqlite_master").fetchall(), [])
        path.rename(path.with_suffix(".closed"))


class HTTPFixtureTests(unittest.TestCase):
    def test_wait_timeout_does_not_cancel_the_run(self):
        started, release = Event(), asyncio.Event()

        async def respond(request):
            started.set()
            await release.wait()
            return model_stream({"content": "resumed"}, "stop")

        with with_model(respond) as client:
            rid = client.post("/api/runs", json={"input": "pause"}).json()["run_id"]
            try:
                self.assertTrue(started.wait(5))
                with self.assertRaisesRegex(AssertionError, rid):
                    wait_run(client, rid, timeout=0.05)
                self.assertEqual(client.get(f"/api/runs/{rid}").json()["status"], "running")
            finally:
                client.portal.call(release.set)
            run = wait_run(client, rid)
            self.assertEqual((run["status"], run["answer"]), ("completed", "resumed"))

    def test_only_the_original_database_reopens_a_finished_run(self):
        with model_environment(lambda _: model_stream({"content": "saved"}, "stop")) as database:
            with TestClient(create_app(database=database)) as client:
                ids = client.post("/api/runs", json={"input": "marker"}).json()
                rid = ids["run_id"]
                run = wait_run(client, rid)
                self.assertEqual((run["status"], run["answer"]), ("completed", "saved"))
            with with_model(None) as separate:
                self.assertEqual(separate.get("/api/sessions").json(), [])
                self.assertEqual(separate.get(f"/api/runs/{rid}").status_code, 404)
            with TestClient(create_app(database=database)) as reopened:
                self.assertEqual(wait_run(reopened, rid), run)
                self.assertEqual(reopened.get("/api/sessions/" + ids["session_id"]).json()["runs"], [run])
