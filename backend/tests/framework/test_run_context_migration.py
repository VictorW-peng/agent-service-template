import unittest

import sqlalchemy as sa

from app.framework.agentscope.schema import sdk_schema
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
            sql("CREATE TABLE agent_app.t_session(id INTEGER PRIMARY KEY, is_deleted INTEGER)")
            sql("INSERT INTO agent_app.t_session VALUES (1,0), (2,0), (3,1)")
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

    def test_upgrade_preserves_questions_and_backfills_visible_chains_only(self):
        self.migrate()
        rows = self.conn.exec_driver_sql("""
            SELECT run_no, input, retry_of_run_id, original_run_id, business_context
            FROM agent_app.t_run ORDER BY id
        """)
        self.assertEqual(rows.all(), [
            ("a", "first", None, None, None), ("b", "other", None, None, None),
            ("c", "first", 1, 1, None), ("d", "other", 2, 2, None),
            ("e", "first", 3, 1, None), ("deleted", "removed", 99, None, None),
        ])
        self.conn.exec_driver_sql("DELETE FROM agent_app.t_run WHERE session_id=3")

    def test_invalid_source_rolls_back_columns_and_version(self):
        for source in (99, 2, 5):  # Missing parent, another session, cycle via run 5.
            with self.subTest(source=source):
                with self.conn.begin():
                    self.conn.exec_driver_sql(
                        "UPDATE agent_app.t_run SET retry_of_run_id=? WHERE id=3", (source,)
                    )
                with self.assertRaisesRegex(RuntimeError, "agent_app migration.*retry"):
                    self.migrate()
                with self.conn.begin():
                    self.assertEqual(self.conn.exec_driver_sql(
                        "SELECT version_num FROM agent_app.alembic_version"
                    ).scalar_one(), "0002_audit_defaults")
                    columns = sa.inspect(self.conn).get_columns("t_run", schema="agent_app")
                    self.assertFalse({"original_run_id", "business_context"} & {c["name"] for c in columns})
