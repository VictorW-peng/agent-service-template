import os
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient
from sqlalchemy import MetaData, Table, Column, Integer, event

from app.main import create_app
from support.runs import model_client, model_stream, replay, wait_run

from app.framework.agentscope.schema import sdk_schema
from app.framework.config.paths import workspace_directory
from app.framework.db.errors import DatabaseStartupError
from app.framework.db.schema import metadata
from app.framework.db.sqlite import sqlite_database


class SQLiteStorageTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        root = self.enterContext(tempfile.TemporaryDirectory(prefix="中文 工作区"))
        self.enterContext(patch.dict(os.environ, AGENT_WORKSPACE_DIR=root))
        self.path = Path(root) / ".storage" / "agent.sqlite3"
        self.sdk = sdk_schema().metadata

    def database(self):
        return sqlite_database(self.sdk, self.path)

    async def test_shared_file_and_connection_settings(self):
        self.assertEqual(workspace_directory(), self.path.parent.parent)
        async with self.database() as (engine, url):
            self.assertEqual(str(engine.url), url)
            async with engine.connect() as first, engine.connect() as second:
                for conn in (first, second):
                    self.assertEqual((await conn.exec_driver_sql("PRAGMA foreign_keys")).scalar(), 1)
                    self.assertEqual((await conn.exec_driver_sql("PRAGMA busy_timeout")).scalar(), 5000)
                    self.assertEqual(Path((await conn.exec_driver_sql("PRAGMA database_list")).first()[2]), self.path)
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone(), (1,))
            tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            self.assertTrue(self.sdk.tables.keys() <= tables)
            self.assertTrue({"t_session", "t_run", "log_session_event"} <= tables)
            for table, expected in (
                ("t_session", ("session_no",)),
                ("t_run", ("session_id",)),
                ("log_session_event", ("session_id", "seq")),
                ("log_session_event", ("session_id", "boot_id", "source_entry_id")),
            ):
                keys = {tuple(c[2] for c in db.execute("SELECT * FROM pragma_index_info(?)", (index[1],)))
                        for index in db.execute(f"PRAGMA index_list({table})") if index[2]}
                self.assertIn(expected, keys)
            active = db.execute("SELECT sql FROM sqlite_master WHERE name='uk_t_run_active'").fetchone()[0]
            self.assertIn("WHERE status IN (1, 2, 3)", active)
        self.assertTrue(all(t.schema == "agent_app" for t in metadata.tables.values()))
        self.path.rename(self.path.with_suffix(".closed"))

    async def test_initialization_is_atomic(self):
        def fail(*args, **kwargs):
            raise RuntimeError("private details")

        event.listen(metadata, "before_create", fail)
        try:
            with self.assertRaisesRegex(DatabaseStartupError, "SQLite") as error:
                async with self.database():
                    self.fail()
            self.assertNotIn("private details", str(error.exception))
        finally:
            event.remove(metadata, "before_create", fail)
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone(), (0,))
            self.assertEqual(db.execute("SELECT name FROM sqlite_master").fetchall(), [])
        self.path.rename(self.path.with_suffix(".closed"))

    async def test_existing_file_is_never_repaired_on_startup(self):
        async with self.database():
            pass
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("CREATE TABLE marker AS SELECT 'keep' AS value")
        original = self.path.read_bytes()
        for alteration in (
            "PRAGMA user_version=0",
            "PRAGMA user_version=99",
            "DROP TABLE messages",
            "ALTER TABLE t_session DROP COLUMN revision",
            "ALTER TABLE t_session ADD COLUMN required TEXT NOT NULL",
            "DROP INDEX uk_t_run_active",
            "DROP INDEX uk_t_run_active; CREATE UNIQUE INDEX uk_t_run_active ON t_run(session_id) WHERE status=1",
            "DROP INDEX idx_t_run_session_id_id; CREATE INDEX idx_t_run_session_id_id ON t_run(id, session_id)",
        ):
            with self.subTest(alteration=alteration):
                self.path.write_bytes(original)
                with closing(sqlite3.connect(self.path)) as db:
                    db.executescript(alteration)
                await self.assert_incompatible()
        self.path.write_bytes(b"corrupt SQLite file with marker")
        await self.assert_incompatible()

    async def test_incompatible_run_schema_is_rejected_without_changes(self):
        async with self.database():
            pass
        with closing(sqlite3.connect(self.path)) as db:
            table, *indexes = [row[0] for row in db.execute(
                "SELECT sql FROM sqlite_master WHERE tbl_name='t_run' AND sql IS NOT NULL ORDER BY type DESC"
            )]
        for changed in (
            table.replace("id INTEGER", "id BIGINT", 1),
            table.replace("CONSTRAINT ck_t_run_status CHECK (status IN (1,2,3,4,5,6,7)),", ""),
            table.replace("status IN (1,2,3,4,5,6,7)", "status IN (1,2,3)"),
        ):
            with self.subTest(ddl=changed):
                with closing(sqlite3.connect(self.path)) as db:
                    db.execute("DROP TABLE t_run")
                    db.execute(changed)
                    for index in indexes:
                        db.execute(index)
                await self.assert_incompatible()

    async def assert_incompatible(self):
        before = self.path.read_bytes()
        with self.assertRaisesRegex(DatabaseStartupError, r"SQLite.*备份.*重新初始化"):
            async with self.database():
                self.fail("opened incompatible database")
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual(list(self.path.parent.iterdir()), [self.path])
        self.path.rename(self.path.with_suffix(".closed")).rename(self.path)

    async def test_unusable_paths_and_locked_database_report_access_error(self):
        self.path.parent.touch()
        with self.assertRaisesRegex(DatabaseStartupError, "SQLite.*路径"):
            async with self.database():
                self.fail()
        self.path.parent.unlink()
        async with self.database():
            pass
        with closing(sqlite3.connect(self.path)) as writer:
            writer.execute("BEGIN IMMEDIATE")
            with self.assertRaisesRegex(DatabaseStartupError, "SQLite.*写入"):
                async with self.database():
                    self.fail()

    async def test_rejects_name_collision_before_creating_file(self):
        sdk = MetaData()
        Table("T_SESSION", sdk, Column("key", Integer))
        with self.assertRaisesRegex(DatabaseStartupError, "SQLite.*重名"):
            async with sqlite_database(sdk, self.path):
                self.fail()
        self.assertFalse(self.path.exists())


class SQLiteRestartTests(unittest.TestCase):
    def test_restart_preserves_history_only_in_original_workspace(self):
        def database():
            return sqlite_database(sdk_schema().metadata, workspace_directory() / ".storage" / "agent.sqlite3")

        def transport(**kwargs):
            return model_client(lambda request: model_stream({"content": "文件终稿"}, "stop"), **kwargs)

        root = self.enterContext(tempfile.TemporaryDirectory(prefix="本地 工作区"))
        self.enterContext(patch.dict(os.environ, AGENT_WORKSPACE_DIR=root, NACOS_MCP_POLICY_DATA_ID="",
                                     OPENAI_MODEL="test-model", OPENAI_API_KEY="test-only",
                                     OPENAI_BASE_URL="http://test.invalid/v1"))
        self.enterContext(patch("app.framework.agentscope.model.DefaultAsyncHttpxClient", transport))
        with TestClient(create_app(database=database)) as client:
            ids = client.post("/api/runs", json={"input": "你好"}).json()
            sid, rid = ids["session_id"], ids["run_id"]
            run = wait_run(client, rid)
            self.assertEqual((run["answer"], run["status"]), ("文件终稿", "completed"))
            events = replay(client, sid)
        with TestClient(create_app(database=database)) as client:
            self.assertEqual(client.get(f"/api/runs/{rid}").json(), run)
            self.assertEqual(client.get(f"/api/sessions/{sid}").json()["runs"], [run])
            self.assertEqual(replay(client, sid), events)
        with patch.dict(os.environ, AGENT_WORKSPACE_DIR=str(Path(root) / "other")):
            with TestClient(create_app(database=database)) as client:
                self.assertEqual(client.get("/api/sessions").json(), [])
                self.assertEqual(client.get(f"/api/runs/{rid}").status_code, 404)
