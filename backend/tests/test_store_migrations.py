import os
import traceback
import unittest
from io import StringIO
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from alembic.migration import MigrationContext
from alembic.operations import Operations
from alembic.script import ScriptDirectory
from sqlalchemy import create_mock_engine
from sqlalchemy.ext.asyncio import AsyncEngine

from app.db.connection import create_engine
from app.db.migrations import migration_config, upgrade, verify
from app.db.schema import metadata
from app.main import postgres_database


class StartupTests(unittest.IsolatedAsyncioTestCase):
    async def test_runtime_verification_rejects_missing_table_privilege(self):
        engine = MagicMock()
        conn = engine.connect.return_value.__aenter__.return_value
        settings = MagicMock()
        settings.one.return_value = SimpleNamespace(version=150000, encoding="UTF8")
        conn.execute.return_value = settings

        async def scalars(statement, parameters=None):
            rows = MagicMock()
            if "alembic_version" in str(statement):
                head = "0005_voice_profiles" if "agentscope" in str(statement) else "0002_audit_defaults"
                rows.all.return_value = [head]
            else:
                rows.all.return_value = ["INSERT"] if parameters["table"] == "agent_app.t_run" else []
            return rows

        conn.scalars.side_effect = scalars
        with self.assertRaisesRegex(RuntimeError, r"runtime verification.*agent_app\.t_run.*INSERT"):
            await verify(engine)

    async def test_lock_denied_aborts_before_either_schema_can_change(self):
        engine = MagicMock()
        connection = engine.begin.return_value.__aenter__.return_value

        async def reject_lock(statement, *args):
            if "pg_advisory_xact_lock(" in str(statement):
                raise PermissionError("lock denied")
            self.fail(f"SQL executed before the migration lock: {statement}")

        connection.execute.side_effect = reject_lock
        with self.assertRaisesRegex(RuntimeError, "migration lock"):
            await upgrade(engine)

    async def test_startup_reports_failed_migration_stage_without_driver_secrets(self):
        runtime = "postgresql+asyncpg://runner:runtime-secret@db.example/production"
        migration = "postgresql+asyncpg://migrator:migration-secret@db.example:5432/production"
        with patch.dict(os.environ, {
            "POSTGRESQL_DATABASE_URL": runtime, "POSTGRESQL_MIGRATION_URL": migration,
        }), patch("asyncpg.connect", new=AsyncMock(side_effect=RuntimeError(migration))) as connect:
            with self.assertRaisesRegex(RuntimeError, "migration") as error:
                async with postgres_database():
                    self.fail("started after failed migration")
            self.assertEqual(connect.await_args.kwargs["user"], "migrator")
            self.assertNotIn("secret", "".join(traceback.format_exception(error.exception)))

    async def test_different_migration_target_fails_before_connecting(self):
        runtime = "postgresql+asyncpg://runtime:runtime-secret@db.example/production"
        for migration in (
            "postgresql+asyncpg://migrator:ddl-secret@db.example/staging",
            "postgresql+asyncpg://migrator:ddl-secret@other.example/production",
            "postgresql+asyncpg://migrator:ddl-secret@db.example:5433/production",
            "postgresql+asyncpg://migrator:ddl-secret@db.example/production?database=staging",
        ):
            with self.subTest(migration=migration.rsplit("@", 1)[1]), patch.dict(os.environ, {
                "POSTGRESQL_DATABASE_URL": runtime, "POSTGRESQL_MIGRATION_URL": migration,
            }), patch.object(AsyncEngine, "connect", side_effect=AssertionError("unexpected connection")):
                with self.assertRaisesRegex(RuntimeError, "same PostgreSQL database") as error:
                    async with postgres_database():
                        self.fail("started with mismatched databases")
                self.assertNotIn("secret", str(error.exception))


class MigrationTests(unittest.TestCase):
    def test_audit_default_upgrade_preserves_the_original_revision(self):
        history = ScriptDirectory.from_config(migration_config("agent_app"))
        output = StringIO()
        context = MigrationContext.configure(
            dialect_name="postgresql", opts={"as_sql": True, "output_buffer": output}
        )
        with Operations.context(context):
            history.get_revision("0001_runs").module.upgrade()
            self.assertEqual(output.getvalue().count("DEFAULT now()"), 6)
            history.get_revision("head").module.upgrade()
        self.assertEqual(output.getvalue().count("SET DEFAULT CURRENT_TIMESTAMP"), 6)

    def test_downgrade_to_base_tolerates_missing_application_tables(self):
        history = ScriptDirectory.from_config(migration_config("agent_app"))
        output = StringIO()
        context = MigrationContext.configure(
            dialect_name="postgresql", opts={"as_sql": True, "output_buffer": output}
        )
        with Operations.context(context):
            for revision in history.iterate_revisions("head", "base"):
                revision.module.downgrade()
        ddl = output.getvalue()
        for table in ("t_session", "t_run", "log_session_event"):
            self.assertIn(f"ALTER TABLE IF EXISTS agent_app.{table}", ddl)
            self.assertIn(f"DROP TABLE IF EXISTS agent_app.{table}", ddl)

    def test_locked_heads_and_postgres_constraints(self):
        self.assertEqual(
            ScriptDirectory.from_config(migration_config("agent_app")).get_current_head(), "0002_audit_defaults"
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
        self.assertEqual(sql.count("DEFAULT CURRENT_TIMESTAMP"), 6)

    def test_ssl_mode_is_configurable(self):
        for mode in ("disable", "prefer", "require", "verify-full"):
            create_engine(f"postgresql+asyncpg://example/db?ssl={mode}")
        with self.assertRaises(ValueError):
            create_engine("postgresql+asyncpg://example/db?ssl=invalid")
