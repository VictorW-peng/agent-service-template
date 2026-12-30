import unittest

import sqlalchemy as sa

from app.framework.agentscope.schema import sdk_schema
from app.framework.db.errors import DatabaseStartupError
from app.framework.db.migrations import upgrade_schema


class RunContextMigrationTests(unittest.TestCase):
    def setUp(self):
        engine = sa.create_engine("sqlite://")
        self.addCleanup(engine.dispose)
        self.conn = engine.connect()
        self.addCleanup(self.conn.close)
        with self.conn.begin():
            sql = self.conn.exec_driver_sql
            sql("ATTACH DATABASE ':memory:' AS agent_app")
            sql("CREATE TABLE agent_app.alembic_version(version_num TEXT PRIMARY KEY)")
            sql("INSERT INTO agent_app.alembic_version VALUES ('0002_audit_defaults')")
            sql("CREATE TABLE agent_app.t_session(id INTEGER PRIMARY KEY, is_deleted INTEGER, created_by TEXT, updated_at TEXT)")
            sql("INSERT INTO agent_app.t_session(id, is_deleted) VALUES (1,0), (2,0), (3,1)")
            sql("""CREATE TABLE agent_app.log_session_event(
                session_id INTEGER, seq INTEGER, event_type TEXT, run_id INTEGER, payload JSON
            )""")
            sql("""CREATE TABLE agent_app.t_run(
                id INTEGER PRIMARY KEY, session_id INTEGER, run_no TEXT, input TEXT, retry_of_run_id INTEGER
            )""")
            sql("""INSERT INTO agent_app.t_run VALUES
                (1,1,'a','first',NULL), (2,2,'b','other',NULL),
                (3,1,'c','first',1), (4,2,'d','other',2), (5,1,'e','first',3),
                (6,3,'deleted','removed',99)""")

    def migrate(self):
        with self.conn.begin():
            # Start SQLite DDL in the same transaction as the backfill.
            self.conn.exec_driver_sql("BEGIN")
            upgrade_schema(self.conn, "agent_app", sdk_schema())

    def upgrade_branch(self, revision):
        from alembic import command

        from app.framework.db.migrations import migration_config

        config = migration_config("agent_app", sdk_schema())
        config.attributes["connection"] = self.conn
        command.upgrade(config, revision)

    def test_upgrade_from_merged_head_preserves_old_runs_without_inventing_usage(self):
        sql = self.conn.exec_driver_sql
        with self.conn.begin():
            self.upgrade_branch("0006_context_fragments")
        self.migrate()
        self.assertEqual(sql("SELECT version_num FROM agent_app.alembic_version").scalar_one(),
                         "0011_native_thinking")
        self.assertEqual(sql("SELECT internal_reason FROM agent_app.t_run").all(), [(None,)] * 6)
        for table in ("t_run_observation", "log_run_step", "log_tool_audit"):
            self.assertEqual(sql(f"SELECT count(*) FROM agent_app.{table}").scalar_one(), 0)
        with self.assertRaises(sa.exc.IntegrityError):
            sql("UPDATE agent_app.t_run SET internal_reason='invalid'")

    def test_upgrade_from_fragments_preserves_payload_and_adds_access(self):
        sql = self.conn.exec_driver_sql
        with self.conn.begin():
            self.upgrade_branch("0005_context_fragments")
            sql("""INSERT INTO agent_app.t_context_fragment
                (id, created_by, updated_by, session_id, run_id, ref, part_no, start_at, length, kind, payload)
                VALUES (1, 'app', 'app', 1, 1, 'ref', 0, 0, 4, 'text', 'kept')""")
        self.migrate()
        self.assertEqual(sql("SELECT version_num FROM agent_app.alembic_version").scalar_one(),
                         "0011_native_thinking")
        self.assertEqual(sql("SELECT payload FROM agent_app.t_context_fragment").scalar_one(), "kept")
        self.assertEqual(sql("SELECT owner_kind, owner_id FROM agent_app.t_session WHERE id=1").one(),
                         (None, None))
        self.assertIsNone(sql("SELECT access_manifest FROM agent_app.t_run WHERE id=1").scalar_one())

    def test_upgrade_from_access_preserves_owner_and_adds_fragments(self):
        sql = self.conn.exec_driver_sql
        with self.conn.begin():
            self.upgrade_branch("0005_session_access")
            sql("UPDATE agent_app.t_session SET owner_kind='user', owner_id='alice' WHERE id=1")
        self.migrate()
        self.assertEqual(sql("SELECT version_num FROM agent_app.alembic_version").scalar_one(),
                         "0011_native_thinking")
        self.assertEqual(sql("SELECT owner_kind, owner_id FROM agent_app.t_session WHERE id=1").one(),
                         ("user", "alice"))
        self.assertEqual(sql("SELECT count(*) FROM agent_app.t_context_fragment").scalar_one(), 0)

    def test_upgrade_preserves_questions_and_backfills_visible_chains_only(self):
        self.migrate()
        rows = self.conn.exec_driver_sql("""
            SELECT run_no, input, retry_of_run_id, original_run_id, business_context, output_type, structured_output
            FROM agent_app.t_run ORDER BY id
        """)
        self.assertEqual(rows.all(), [
            ("a", "first", None, None, None, None, None), ("b", "other", None, None, None, None, None),
            ("c", "first", 1, 1, None, None, None), ("d", "other", 2, 2, None, None, None),
            ("e", "first", 3, 1, None, None, None), ("deleted", "removed", 99, None, None, None, None),
        ])
        self.assertEqual(self.conn.exec_driver_sql(
            "SELECT version_num FROM agent_app.alembic_version").scalar_one(), "0011_native_thinking")
        self.assertEqual(self.conn.exec_driver_sql(
            "SELECT owner_kind, owner_id FROM agent_app.t_session").all(), [(None, None)] * 3)
        with self.assertRaises(sa.exc.IntegrityError):
            self.conn.exec_driver_sql("UPDATE agent_app.t_session SET owner_kind='user' WHERE id=1")
        self.conn.exec_driver_sql("DELETE FROM agent_app.t_run WHERE session_id=3")

    def test_invalid_source_rolls_back_columns_and_version(self):
        for source in (99, 2, 5):  # Missing parent, another session, cycle via run 5.
            with self.subTest(source=source):
                with self.conn.begin():
                    self.conn.exec_driver_sql(
                        "UPDATE agent_app.t_run SET retry_of_run_id=? WHERE id=3", (source,)
                    )
                with self.assertRaisesRegex(DatabaseStartupError, "agent_app migration.*retry"):
                    self.migrate()
                with self.conn.begin():
                    self.assertEqual(self.conn.exec_driver_sql(
                        "SELECT version_num FROM agent_app.alembic_version"
                    ).scalar_one(), "0002_audit_defaults")
                    columns = sa.inspect(self.conn).get_columns("t_run", schema="agent_app")
                    self.assertFalse({"original_run_id", "business_context", "output_type", "structured_output"}
                                     & {c["name"] for c in columns})


class RunResultsMigrationTests(unittest.IsolatedAsyncioTestCase):
    def _connect(self, path):
        sync = sa.create_engine(f"sqlite:///{path}")
        self.addCleanup(sync.dispose)
        conn = sync.connect()
        self.addCleanup(conn.close)
        escaped = str(path).replace("'", "''")
        conn.exec_driver_sql(f"ATTACH DATABASE '{escaped}' AS agent_app")
        return conn

    async def test_upgrade_from_0003_keeps_old_text_tools_retries_and_cursor_readable(self):
        import json
        import tempfile
        from pathlib import Path

        from alembic import command
        from sqlalchemy.ext.asyncio import create_async_engine

        from app.framework.db.migrations import migration_config
        from app.framework.db.store import Store
        from app.framework.runtime.sessions import Sessions

        root = self.enterContext(tempfile.TemporaryDirectory())
        path = Path(root) / "agent.sqlite3"
        conn = self._connect(path)
        from support.migrations import history_for

        history_for("agent_app").get_revision("0001_runs").module.metadata.create_all(conn)
        conn.exec_driver_sql("CREATE TABLE agent_app.alembic_version (version_num TEXT PRIMARY KEY)")
        conn.exec_driver_sql("INSERT INTO agent_app.alembic_version VALUES ('0002_audit_defaults')")
        conn.commit()
        config = migration_config("agent_app", sdk_schema())
        config.attributes["connection"] = conn
        command.upgrade(config, "0003_run_context")

        conn.execute(sa.text("""
            INSERT INTO agent_app.t_session
              (id, session_no, context_head_run_id, revision, created_by, updated_by, is_deleted)
            VALUES (1, 'legacy', 2, 8, 'test', 'test', 0)
        """))
        conn.execute(sa.text("""
            INSERT INTO agent_app.t_run
              (id, session_id, run_no, input, input_msg_id, reply_ids, base_run_id, retry_of_run_id,
               original_run_id, business_context, success_state, status, created_by, updated_by, is_deleted)
            VALUES
              (1, 1, 'r1', '旧问题', 'm1', :reply1, NULL, NULL, NULL, NULL, :state1, 4, 'test', 'test', 0),
              (2, 1, 'r2', '旧问题', 'm2', :reply2, NULL, 1, 1, NULL, :state2, 4, 'test', 'test', 0)
        """), {"reply1": json.dumps(["rep1"]), "reply2": json.dumps(["rep2"]),
               "state1": json.dumps({"history": ["ok"]}), "state2": json.dumps({"history": ["ok", "retry"]})})
        events = [
            (1, 1, 1, "run.accepted", {"input": "旧问题"}),
            (2, 1, 2, "answer.delta", {"reply_id": "rep1", "block_index": 0, "text": "旧答案"}),
            (3, 1, 3, "tool.started", {"reply_id": "rep1", "tool_call_id": "call", "name": "lookup",
                                      "source": "local"}),
            (4, 1, 4, "tool.finished", {"reply_id": "rep1", "tool_call_id": "call", "name": "lookup",
                                       "source": "local", "status": "success", "output": "公开结果"}),
            (5, 1, 5, "run.ended", {"status": "completed", "error": None, "error_code": None}),
            (6, 2, 6, "run.accepted", {"input": "旧问题"}),
            (7, 2, 7, "answer.delta", {"reply_id": "rep2", "block_index": 0, "text": "重试旧答案"}),
            (8, 2, 8, "run.ended", {"status": "completed", "error": None, "error_code": None}),
        ]
        for seq, run_id, event_seq, kind, payload in events:
            conn.execute(sa.text("""
                INSERT INTO agent_app.log_session_event
                  (id, session_id, run_id, seq, event_type, payload, created_by, updated_by, is_deleted)
                VALUES (:id, 1, :run_id, :seq, :kind, :payload, 'test', 'test', 0)
            """), {"id": seq, "run_id": run_id, "seq": event_seq, "kind": kind,
                   "payload": json.dumps(payload, ensure_ascii=False)})
        conn.commit()

        command.upgrade(config, "0004_run_results")
        conn.commit()
        self.assertEqual(conn.exec_driver_sql(
            "SELECT version_num FROM agent_app.alembic_version").scalar_one(), "0004_run_results")
        self.assertEqual(tuple(conn.exec_driver_sql(
            "SELECT output_type, structured_output FROM agent_app.t_run WHERE id=1").one()), (None, None))

        conn.commit()
        command.upgrade(config, "head")
        conn.commit()
        self.assertEqual(conn.exec_driver_sql("SELECT owner_kind, owner_id FROM agent_app.t_session").one(),
                         (None, None))
        self.assertEqual(conn.exec_driver_sql("SELECT access_manifest FROM agent_app.t_run").all(),
                         [(None,), (None,)])
        engine = create_async_engine(
            f"sqlite+aiosqlite:///{path.as_posix()}",
            execution_options={"schema_translate_map": {"agent_app": None}},
        )
        self.addAsyncCleanup(engine.dispose)
        from app.framework.runtime.contracts import Owner
        from app.framework.runtime.errors import Missing

        from dataclasses import replace
        from fastapi.testclient import TestClient
        from app.bootstrap import application, create_app
        from support.access import TestAccess
        from support.http_fixture import sqlite_database
        from support.runs import model_environment

        conn.commit()
        auth = TestAccess()
        business = replace(application, access=auth.policy)
        from app.framework.config.settings import service_identity
        app_id = service_identity()[1]
        for table in ("t_session", "t_run", "log_session_event"):
            conn.exec_driver_sql(f"UPDATE agent_app.{table} SET created_by=?, updated_by=?", (app_id, app_id))
        conn.commit()
        app = Store(engine, app_id)
        with model_environment(None, AGENT_AUTH_MODE="required"):
            with TestClient(create_app(database=sqlite_database(path), business=business)) as client:
                self.assertEqual(client.app.state.app_id, app_id)
                for user in ("alice", "bob"):
                    client.headers.update(auth.headers(user))
                    self.assertEqual(client.get("/api/sessions").json(), [])
                    for method, route, data in (
                            ("GET", "/sessions/legacy", None), ("GET", "/runs/r1", None),
                            ("GET", "/sessions/legacy/events?live=1&after=legacy:5", None),
                            ("POST", "/runs", {"session_id": "legacy", "input": "new"}),
                            ("POST", "/runs/r2/retry", None),
                    ):
                        self.assertEqual(client.request(method, "/api" + route, json=data).status_code, 404)

        for user in ("alice", "bob"):
            store = app.for_owner(Owner(app_id=app_id, kind="user", user_id=user))
            self.assertEqual(await store.sessions(), [])
            for call, args in ((store.snapshot, ("legacy",)), (store.run_snapshot, ("r2",)),
                               (store.retry, ("r2",)), (store.events, ("legacy", 0)),
                               (store.accept, ("new", "legacy"))):
                with self.assertRaises(Missing):
                    await call(*args)
        self.assertEqual(conn.exec_driver_sql("SELECT owner_kind, owner_id FROM agent_app.t_session").one(),
                         (None, None))
        # Separately emulate a user-owned session with pre-result text and tool payloads.
        conn.exec_driver_sql("UPDATE agent_app.t_session SET owner_kind='user', owner_id='bob'")
        conn.commit()
        history = Sessions(store)
        first = await history.run("r1")
        self.assertEqual(first["citations"], [])
        self.assertEqual((first["answer"], first["status"], first["output_type"], first["structured_output"]),
                         ("旧答案", "completed", None, None))
        self.assertEqual([(tool["tool_call_id"], tool["name"], tool["output"], tool["status"])
                          for tool in first["tools"]], [("call", "lookup", "公开结果", "success")])
        session = await history.session("legacy")
        self.assertEqual((session["cursor"], session["context_head_run_id"]), (8, "r2"))
        self.assertEqual([run["answer"] for run in session["runs"]], ["旧答案", "重试旧答案"])
        self.assertEqual([(run["retry_of_run_id"], run["original_run_id"]) for run in session["runs"]],
                         [(None, "r1"), ("r1", "r1")])
        self.assertEqual([event["type"] for event in await store.event_page("legacy", 5, 8, 128)],
                         ["run.accepted", "answer.delta", "run.ended"])
        self.assertNotIn("require_tool_start", (await store.events("legacy", 0))[0])

        retry_input = await store.retry_input("r2")
        self.assertEqual((retry_input.context, retry_input.output_type), (None, None))
        retried = await store.retry("r2", output_type=retry_input.output_type)
        execution = await store.execution(retried["run_id"])
        self.assertEqual((execution["retry_of_run_id"], execution["original_run_id"], execution["output_type"]),
                         ("r2", "r1", None))
        self.assertIsNone(execution["base_state"])
        retry_events = await store.events("legacy", 8)
        self.assertIs(retry_events[0]["require_tool_start"], True)
