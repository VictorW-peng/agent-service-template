import os
import subprocess
import sys
import tempfile
import traceback
import unittest
from dataclasses import replace
from itertools import product
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

from fastapi.testclient import TestClient

from app.bootstrap import application
from app.extensions import BusinessSchema
from app.framework.db.errors import DatabaseStartupError
from app.main import app, create_app
from support.runs import model_client, model_stream, replay, wait_run


class StorageStartupTests(unittest.TestCase):
    def setUp(self):
        self.workspace = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.path = self.workspace / ".storage" / "agent.sqlite3"
        self.enterContext(patch.dict(os.environ, AGENT_WORKSPACE_DIR=str(self.workspace),
                                    AGENT_PRINCIPAL_ID="test", AGENT_ID="startup", NACOS_MCP_POLICY_DATA_ID="",
                                    OPENAI_MODEL="test", OPENAI_API_KEY="fixture", OPENAI_BASE_URL="http://test.invalid"))
        os.environ.pop("POSTGRESQL_DATABASE_URL", None)
        os.environ.pop("POSTGRESQL_MIGRATION_URL", None)

    def stub_model(self):
        def transport(**kwargs):
            return model_client(lambda request: model_stream({"content": "ok"}, "stop"), **kwargs)

        self.enterContext(patch("app.framework.agentscope.model.DefaultAsyncHttpxClient", transport))

    def test_first_question_without_database_settings(self):
        self.stub_model()
        for empty in (False, True):
            if empty:
                os.environ.update(POSTGRESQL_DATABASE_URL="", POSTGRESQL_MIGRATION_URL="")
            with self.subTest(empty=empty), self.assertLogs("uvicorn.error", "INFO") as logs, TestClient(app) as client:
                self.assertIn(repr(str(self.path)), "".join(logs.output))
                response = client.post("/api/runs", json={"input": "hello"})
                self.assertEqual(response.status_code, 202)
                ids = response.json()
                self.assertEqual(wait_run(client, ids["run_id"])["status"], "completed")
                sid = ids["session_id"]
                self.assertEqual(client.get(f"/api/sessions/{sid}").status_code, 200)
                self.assertEqual(replay(client, sid)[0]["run_id"], ids["run_id"])
            self.path.unlink()

    def test_database_requirements(self):
        url = "postgresql+asyncpg://runner:secret@db.invalid/test"
        for runtime, migration, tables in product(("", url), ("", url), (False, True)):
            if not (runtime or migration or tables):
                continue  # Covered by the first question.
            declaration = Mock(spec=BusinessSchema) if tables else None
            business = replace(application, database=declaration)
            if runtime:
                reason = "runtime role identity" if migration else "migration"
            else:
                reason = "POSTGRESQL_DATABASE_URL" if migration else "BusinessApp.database"
            with self.subTest(runtime=bool(runtime), migration=bool(migration), tables=tables), patch.dict(
                os.environ, POSTGRESQL_DATABASE_URL=runtime, POSTGRESQL_MIGRATION_URL=migration
            ), patch("asyncpg.connect", AsyncMock(side_effect=ConnectionError(url))) as connect:
                with self.assertRaisesRegex(DatabaseStartupError, reason), TestClient(create_app(business=business)):
                    self.fail("Unexpected startup")
                self.assertEqual(connect.called, bool(runtime))
                self.assertFalse(self.path.parent.exists())

    def test_process_settings_override_local_file(self):
        env_file = self.workspace / ".env"
        env_file.write_text("POSTGRESQL_DATABASE_URL=invalid\nPOSTGRESQL_MIGRATION_URL=invalid\n")
        environment = dict(os.environ, POSTGRESQL_DATABASE_URL="", POSTGRESQL_MIGRATION_URL="")
        environment.pop("PYTHON_DOTENV_DISABLED", None)
        subprocess.run([sys.executable, "-B", "-c", """
from app.framework.config import paths
import sys
paths.ENV_FILE = sys.argv[1]
from app.main import app
from fastapi.testclient import TestClient
with TestClient(app) as client:
    assert client.get("/api/health").status_code == 200
""", str(env_file)], check=True, env=environment)
        self.assertTrue(self.path.is_file())

    def test_startup_failures_preserve_the_original_file(self):
        self.path.parent.mkdir()
        self.path.write_bytes(b"local marker")
        url = "postgresql+asyncpg://runner:secret@db.invalid/test"
        logs = self.enterContext(self.assertLogs("uvicorn.error", "INFO"))
        for runtime, migration, reason in (
            ("", "", "SQLite.*.storage"),
            ("", url, "POSTGRESQL_DATABASE_URL"),
            (" ", "", "runtime URL"),
            (url, "invalid-secret", "migration URL"),
            (url, url + "other", "same PostgreSQL database"),
            (url, "", "migration"),
        ):
            with self.subTest(reason=reason), patch.dict(
                os.environ, POSTGRESQL_DATABASE_URL=runtime, POSTGRESQL_MIGRATION_URL=migration
            ), patch("asyncpg.connect", AsyncMock(side_effect=ConnectionError(url))):
                with self.assertRaisesRegex(DatabaseStartupError, reason) as error, TestClient(app):
                    self.fail("Unexpected startup")
                self.assertNotIn("secret", "".join(traceback.format_exception(error.exception)))
                self.assertEqual(self.path.read_bytes(), b"local marker")
        self.assertNotIn("secret", "".join(logs.output))

    def test_external_lookup_and_storage_switch(self):
        import sqlite3
        from contextlib import closing
        from uuid import uuid4
        from fastapi import APIRouter

        router = APIRouter()
        os.environ.update(AGENT_ID="switch-" + uuid4().hex, EQUIPMENT_DB=str(self.workspace / "equipment.db"),
                          POSTGRESQL_DATABASE_URL="", POSTGRESQL_MIGRATION_URL="")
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
            self.assertEqual(wait_run(client, ids["run_id"])["status"], "completed")
            return "/api/sessions/" + ids["session_id"]

        self.stub_model()
        business = replace(application, router=router)
        with TestClient(create_app(business=business)) as client:
            local = save(client, "A")
        self.assertTrue(self.path.is_file())
        with self.subTest(storage="PostgreSQL"):
            if not (url := os.getenv("STORE_TEST_POSTGRESQL_URL")):
                self.skipTest("requires PostgreSQL")
            with patch.dict(os.environ, POSTGRESQL_DATABASE_URL=url), TestClient(create_app(business=business)) as client:
                self.assertEqual(client.get(local).status_code, 404)
                remote = save(client, "B")
            with TestClient(create_app(business=business)) as client:
                self.assertEqual(client.get(local).status_code, 200)
                self.assertEqual(client.get(remote).status_code, 404)
            with patch.dict(os.environ, POSTGRESQL_DATABASE_URL=url), TestClient(create_app(business=business)) as client:
                self.assertEqual(client.get(remote).status_code, 200)
                self.assertEqual(client.delete(remote).status_code, 204)
