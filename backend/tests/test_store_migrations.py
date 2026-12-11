import unittest

from sqlalchemy import create_mock_engine

from app.migrate import create_engine, migration_config
from app.schema_v1 import metadata
from alembic.script import ScriptDirectory


class MigrationTests(unittest.TestCase):
    def test_locked_heads_and_postgres_constraints(self):
        self.assertEqual(
            ScriptDirectory.from_config(migration_config("agent_app")).get_current_head(), "0001_runs"
        )
        self.assertEqual(
            ScriptDirectory.from_config(migration_config("agentscope")).get_current_head(),
            "0005_voice_profiles",
        )
        ddl = []

        def collect(sql, *args, **kwargs):
            ddl.append(str(sql.compile(dialect=engine.dialect)))

        engine = create_mock_engine("postgresql://", collect)
        metadata.create_all(engine)
        sql = "\n".join(ddl)
        self.assertEqual(sql.count("CREATE TABLE agent_app."), 3)
        self.assertIn("WHERE status IN (1, 2, 3)", sql)
        self.assertIn("UNIQUE (session_id, seq)", sql)
        self.assertIn("UNIQUE (session_id, boot_id, source_entry_id)", sql)
        self.assertIn("success_state JSONB", sql)

    def test_ssl_mode_is_configurable(self):
        for mode in ("disable", "prefer", "require", "verify-full"):
            create_engine(f"postgresql+asyncpg://example/db?ssl={mode}")
        with self.assertRaises(ValueError):
            create_engine("postgresql+asyncpg://example/db?ssl=invalid")
