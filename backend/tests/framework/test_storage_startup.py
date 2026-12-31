import json
import multiprocessing
import os
import sqlite3
import subprocess
import sys
import tempfile
import traceback
import unittest
from contextlib import closing
from dataclasses import replace
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

from fastapi.testclient import TestClient

from app.bootstrap import application
from app.extensions import BusinessSchema
from app.framework.db.errors import DatabaseStartupError
from app.main import app, create_app
from support.approved_database import approved_database
from support.runs import model_client, model_stream, replay, wait_run, with_model


def save_first_turn(marker, record):
    with with_model(lambda _: model_stream({"content": "saved"}, "stop"),
                    default_storage=True, AGENT_WORKSPACE_DIR=str(record.parent)) as client:
        ids = client.post("/api/runs", json={"input": marker}).json()
        run = wait_run(client, ids["run_id"])
        cursors = []
        events = replay(client, ids["session_id"], cursors=cursors)
        record.write_text(json.dumps([run, cursors[1], events[2:]]))


class StorageStartupTests(unittest.TestCase):
    def setUp(self):
        self.workspace = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.path = self.workspace / ".storage" / "agent.sqlite3"
        self.enterContext(patch.dict(os.environ, AGENT_WORKSPACE_DIR=str(self.workspace),
                                    AGENT_AUTH_MODE="development", AGENT_PRINCIPAL_ID="test", AGENT_ID="startup", NACOS_MCP_POLICY_DATA_ID="",
                                    OPENAI_MODEL="test", OPENAI_API_KEY="fixture", OPENAI_BASE_URL="http://test.invalid"))
        os.environ["DATABASE_TYPE"] = "sqlite"

    def stub_model(self):
        def transport(**kwargs):
            return model_client(lambda request: model_stream({"content": "ok"}, "stop"), **kwargs)

        self.enterContext(patch("app.framework.agentscope.model.DefaultAsyncHttpxClient", transport))

    def test_first_question_with_explicit_sqlite(self):
        self.stub_model()
        for _ in range(2):
            with self.assertLogs("uvicorn.error", "INFO") as logs, TestClient(app) as client:
                self.assertIn(repr(str(self.path)), "".join(logs.output))
                response = client.post("/api/runs", json={"input": "hello"})
                self.assertEqual(response.status_code, 202)
                ids = response.json()
                self.assertEqual(wait_run(client, ids["run_id"])["status"], "completed")
                sid = ids["session_id"]
                self.assertEqual(client.get(f"/api/sessions/{sid}").status_code, 200)
                self.assertEqual(replay(client, sid)[0]["run_id"], ids["run_id"])
            self.path.unlink()

    def test_restart_replays_committed_suffix_and_continues_history(self):
        marker = self.workspace.name
        record = self.workspace / "first.json"
        os.environ["PYTHON_DOTENV_DISABLED"] = "1"
        child = multiprocessing.get_context("spawn").Process(target=save_first_turn, args=(marker, record))
        child.start()
        try:
            child.join(45)
            self.assertEqual(child.exitcode, 0)
        finally:
            if child.is_alive():
                child.kill()
                child.join()
            child.close()
        run, cursor, suffix = json.loads(record.read_text())
        sid = run["session_id"]
        self.assertEqual(run["answer"], "saved")
        messages = []

        def respond(request):
            messages.extend(json.loads(request.content)["messages"])
            return model_stream({"content": "continued"}, "stop")

        with with_model(respond, default_storage=True, AGENT_WORKSPACE_DIR=str(self.workspace)) as client:
            self.assertEqual(client.get(f"/api/sessions/{sid}").json()["runs"], [run])
            self.assertEqual(client.get("/api/runs/" + run["run_id"]).json(), run)
            self.assertEqual(replay(client, sid, after=cursor), suffix)
            followup = client.post("/api/runs", json={"session_id": sid, "input": "continue"}).json()
            self.assertEqual(wait_run(client, followup["run_id"])["status"], "completed")
            self.assertIn(marker, str(messages))

    def test_restart_without_model_keeps_history_and_respects_deletion(self):
        with with_model(lambda _: model_stream({"content": "saved"}, "stop"),
                        default_storage=True, AGENT_WORKSPACE_DIR=str(self.workspace)) as client:
            kept, deleted = [
                wait_run(client, client.post("/api/runs", json={"input": question}).json()["run_id"])
                for question in ("keep", "delete")
            ]
            removed = "/api/sessions/" + deleted["session_id"]
            self.assertEqual(client.delete(removed).status_code, 204)
            history = client.get("/api/sessions").json()
            sid = kept["session_id"]
            snapshot = client.get(f"/api/sessions/{sid}").json()

        with patch.dict(os.environ, OPENAI_MODEL="", OPENAI_API_KEY="", OPENAI_BASE_URL=""), TestClient(app) as client:
            for path in (removed, removed + "/events", "/api/runs/" + deleted["run_id"]):
                self.assertEqual(client.get(path).status_code, 404)
            self.assertEqual(client.get("/api/runs/" + kept["run_id"]).json(), kept)
            for response in (client.post("/api/runs", json={"session_id": sid, "input": "continue"}),
                             client.post("/api/runs/" + kept["run_id"] + "/retry")):
                self.assertEqual(response.status_code, 503)
                self.assertEqual(response.json(), {"code": "model_not_configured", "detail": "模型尚未配置，暂时无法发送"})
            self.assertEqual(client.post("/api/runs/" + deleted["run_id"] + "/retry").status_code, 404)
            self.assertEqual(client.post("/api/runs", json={"session_id": deleted["session_id"], "input": "x"}).status_code, 404)
            self.assertEqual(client.get("/api/sessions").json(), history)
            self.assertEqual(client.get(f"/api/sessions/{sid}").json(), snapshot)

    def test_database_requirements(self):
        url = "postgresql+asyncpg://runner:secret@db.invalid/test"
        for runtime, tables in (("", True), (url, False), (url, True)):
            declaration = Mock(spec=BusinessSchema) if tables else None
            if tables:
                declaration.name = "reports"
            business = replace(application, database=declaration)
            reason = "DATABASE_USERNAME" if runtime else "DATABASE_TYPE"
            with self.subTest(postgres=bool(runtime), tables=tables), patch.dict(
                os.environ, DATABASE_TYPE="postgresql" if runtime else "sqlite"
            ), patch("asyncpg.connect", AsyncMock(side_effect=ConnectionError(url))) as connect:
                with self.assertRaisesRegex(DatabaseStartupError, reason), TestClient(create_app(business=business)):
                    self.fail("Unexpected startup")
                connect.assert_not_awaited()  # No project approval, regardless of declared tables.
                self.assertFalse(self.path.parent.exists())

    def test_process_settings_override_local_file(self):
        (self.workspace / ".env.local").write_text("AGENT_SUGGESTIONS=\nDATABASE_TYPE=invalid\n")
        environment = dict(os.environ, DATABASE_TYPE="sqlite")
        environment.pop("PYTHON_DOTENV_DISABLED", None)
        subprocess.run([sys.executable, "-B", "-c", """
from app.framework.config import paths
import sys
from pathlib import Path
paths.ROOT = Path(sys.argv[1])
(paths.ROOT / "startup.json").write_bytes(Path("startup.json").read_bytes())
from app.main import app
from fastapi.testclient import TestClient
with TestClient(app) as client:
    assert client.get("/api/health").status_code == 200
""", str(self.workspace)], check=True, env=environment)
        self.assertTrue(self.path.is_file())

    def assert_startup_fails_safely(self, reason):
        self.path.parent.mkdir(exist_ok=True)
        self.path.write_bytes(b"local marker")
        with self.assertRaisesRegex(DatabaseStartupError, reason) as error, TestClient(app):
            self.fail("Unexpected startup")
        self.assertNotIn("secret", "".join(traceback.format_exception(error.exception)))
        self.assertEqual(self.path.read_bytes(), b"local marker")

    def test_startup_failures_preserve_the_original_file(self):
        url = "postgresql+asyncpg://runner:secret@db.invalid/test"
        logs = self.enterContext(self.assertLogs("uvicorn.error", "INFO"))
        for runtime, reason in (("sqlite", "SQLite.*.storage"), (" ", "DATABASE_TYPE"), ("postgresql", "DATABASE_USERNAME")):
            with self.subTest(reason=reason), patch.dict(
                os.environ, DATABASE_TYPE=runtime
            ), patch("asyncpg.connect", AsyncMock(side_effect=ConnectionError(url))):
                self.assert_startup_fails_safely(reason)
        self.assertNotIn("secret", "".join(logs.output))

    def test_postgres_initialization_failure_does_not_switch_to_sqlite(self):
        url = "postgresql+asyncpg://app:secret@db.invalid/test"
        for mode, reason in (("auto", "migration and runtime validation"), ("validate", "read-only database inspection")):
            with (self.subTest(mode=mode),
                  patch.dict(os.environ, DATABASE_TYPE="postgresql", DATABASE_USERNAME="app", DATABASE_PASSWORD="secret", PROJECT_ID="sample", APP_ENV="local",
                             DATABASE_TARGET_FILE=str(self.workspace / "target.json"), DATABASE_MIGRATION_MODE=mode),
                  patch("app.framework.db.startup.read_target", return_value={"database_id": "approved"}),
                  patch("asyncpg.connect", AsyncMock(side_effect=PermissionError(url))) as connect,
                  patch("alembic.command.upgrade") as upgrade):
                self.assert_startup_fails_safely(reason)
                connect.assert_awaited_once()
                upgrade.assert_not_called()

    def test_external_lookup_and_storage_switch(self):
        from uuid import uuid4
        from fastapi import APIRouter

        router = APIRouter()
        os.environ.update(AGENT_ID="switch-" + uuid4().hex, EQUIPMENT_DB=str(self.workspace / "equipment.db"),
                          DATABASE_TYPE="sqlite")
        with closing(sqlite3.connect(os.environ["EQUIPMENT_DB"])) as db, db:
            db.execute("CREATE TABLE devices (name TEXT)")
            db.execute("INSERT INTO devices VALUES ('pump')")

        @router.get("/device")
        def device():
            with closing(sqlite3.connect(os.environ["EQUIPMENT_DB"])) as db:
                return db.execute("SELECT name FROM devices").fetchone()[0]

        def save(client, marker):
            self.assertEqual(client.get("/api/business/device").json(), "pump")
            ids = client.post("/api/runs", json={"input": marker}).json()
            # Match the restart check's per-run deadline for remote PostgreSQL.
            self.assertEqual(wait_run(client, ids["run_id"], timeout=45)["status"], "completed")
            return "/api/sessions/" + ids["session_id"]

        self.stub_model()
        business = replace(application, router=router)
        with TestClient(create_app(business=business)) as client:
            local = save(client, "A")
        self.assertTrue(self.path.is_file())
        with self.subTest(storage="PostgreSQL"):
            if not (url := os.getenv("STORE_TEST_POSTGRESQL_URL")):
                self.skipTest("requires PostgreSQL")
            with patch.dict(os.environ, approved_database(url)), TestClient(create_app(business=business)) as client:
                self.assertEqual(client.get(local).status_code, 404)
                remote = save(client, "B")
            with TestClient(create_app(business=business)) as client:
                self.assertEqual(client.get(local).status_code, 200)
                self.assertEqual(client.get(remote).status_code, 404)
            with patch.dict(os.environ, approved_database(url)), TestClient(create_app(business=business)) as client:
                self.assertEqual(client.get(remote).status_code, 200)
                self.assertEqual(client.delete(remote).status_code, 204)
