import os
import traceback
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from sqlalchemy import create_mock_engine
from sqlalchemy.dialects import postgresql
from sqlalchemy.exc import ProgrammingError
from sqlalchemy.ext.asyncio import AsyncEngine

from app.framework.agentscope.schema import sdk_schema
from app.framework.db.connection import create_engine
from app.framework.db.migrations import upgrade, verify
from app.framework.db.schema import metadata
from app.bootstrap import postgres_database
from support.migrations import capture_ddl, history_for


class StartupTests(unittest.IsolatedAsyncioTestCase):
    async def test_new_sdk_tables_get_only_required_grants(self):
        from app.framework.db.permissions import apply_runtime_grants
        conn = AsyncMock()
        conn.dialect = postgresql.dialect()
        conn.scalars.return_value = MagicMock()
        conn.scalars.return_value.all.return_value = []

        def lookup(_, params):
            if "name" in params:
                return 2 if params["name"] in {"agentscope.agents", "agentscope.credentials"} else 1
            return None  # No new application sequences.

        conn.scalar.side_effect = lookup
        existing = {1}
        await apply_runtime_grants(conn, "runner", existing, sdk_schema().metadata)
        self.assertEqual([call.args[0] for call in conn.exec_driver_sql.await_args_list], [
            'GRANT SELECT, INSERT, UPDATE ON TABLE agentscope.agents TO "runner"',
            'GRANT SELECT, INSERT, UPDATE ON TABLE agentscope.credentials TO "runner"',
        ])

    async def test_unreadable_version_table_reports_schema_and_safe_sqlstate(self):
        engine = MagicMock()
        conn = engine.connect.return_value.__aenter__.return_value
        conn.execute.return_value = MagicMock()
        conn.execute.return_value.one.return_value = SimpleNamespace(version=150000, encoding="UTF8")
        driver_error = PermissionError("driver-secret")
        driver_error.sqlstate = "42501"
        conn.scalars.side_effect = ProgrammingError("sql-secret", (), driver_error)
        with self.assertRaisesRegex(RuntimeError, r"agentscope\.alembic_version.*42501") as error:
            await verify(engine, sdk_schema())
        self.assertNotIn("secret", "".join(traceback.format_exception(error.exception)))

    async def test_inherited_version_write_access_blocks_startup_after_targeted_revoke(self):
        engine = MagicMock()
        conn = engine.begin.return_value.__aenter__.return_value
        conn.dialect = postgresql.dialect()
        conn.scalar.side_effect = lambda statement, *args: "migrator" if "current_user" in str(statement) else 1
        conn.execute.return_value = MagicMock()
        conn.execute.return_value.one.return_value = SimpleNamespace(version=150000, encoding="UTF8")
        # The runtime role still has this grant through a group after the direct grant is revoked.
        denied = MagicMock()
        denied.all.return_value = ["UPDATE"]
        conn.scalars.return_value = denied
        with patch("app.framework.db.migrations.existing_relation_oids", return_value={1}), \
             self.assertRaisesRegex(RuntimeError, r"agentscope\.alembic_version.*UPDATE.*administrator"):
            await upgrade(engine, sdk_schema(), runtime_role='ops "Blue"')
        conn.exec_driver_sql.assert_awaited_once_with(
            'REVOKE UPDATE ON TABLE agentscope.alembic_version FROM "ops ""Blue"""'
        )

    async def test_runtime_verification_rejects_missing_table_privilege(self):
        engine = MagicMock()
        conn = engine.connect.return_value.__aenter__.return_value
        settings = MagicMock()
        settings.one.return_value = SimpleNamespace(version=150000, encoding="UTF8")
        conn.execute.return_value = settings

        async def scalars(statement, parameters=None):
            rows = MagicMock()
            if "alembic_version" in str(statement):
                head = "0005_voice_profiles" if "agentscope" in str(statement) else "0003_run_context"
                rows.all.return_value = [head]
            else:
                denied = parameters.get("table") == table and privilege in parameters["privileges"]
                rows.all.return_value = [privilege] if denied else []
            return rows

        conn.scalars.side_effect = scalars
        for table, privilege in [
            ("agent_app.t_run", "INSERT"), ("agentscope.messages", "INSERT"),
            ("agentscope.agents", "UPDATE"), ("agentscope.credentials", "SELECT"),
            ("agentscope.sessions", "DELETE")
        ]:
            with self.subTest(table=table, privilege=privilege), self.assertRaisesRegex(
                RuntimeError, rf"runtime verification.*{table}.*{privilege}"
            ):
                await verify(engine, sdk_schema())

    async def test_lock_denied_aborts_before_either_schema_can_change(self):
        engine = MagicMock()
        connection = engine.begin.return_value.__aenter__.return_value

        async def reject_lock(statement, *args):
            if "pg_advisory_xact_lock(" in str(statement):
                raise PermissionError("lock denied")
            self.fail(f"SQL executed before the migration lock: {statement}")

        connection.execute.side_effect = reject_lock
        with self.assertRaisesRegex(RuntimeError, "migration lock"):
            await upgrade(engine, sdk_schema())

    async def test_startup_reports_failed_connection_stage_without_driver_secrets(self):
        runtime = "postgresql+asyncpg://runner:runtime-secret@db.example/production"
        migration = "postgresql+asyncpg://migrator:migration-secret@db.example:5432/production"
        for migration_url, stage in [("", "migration"), (migration, "runtime role identity")]:
            with self.subTest(stage=stage), patch.dict(os.environ, {
                "POSTGRESQL_DATABASE_URL": runtime, "POSTGRESQL_MIGRATION_URL": migration_url,
            }), patch("asyncpg.connect", new=AsyncMock(side_effect=RuntimeError(runtime))) as connect:
                with self.assertRaisesRegex(RuntimeError, stage) as error:
                    async with postgres_database():
                        self.fail("started after failed database connection")
                self.assertEqual(connect.await_args.kwargs["user"], "runner")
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
    def test_public_error_code_limit_matches_storage(self):
        from app.framework.db.schema import runs
        from app.framework.runtime.errors import ERROR_CODE_LIMIT

        self.assertEqual(ERROR_CODE_LIMIT, 64)
        self.assertEqual(runs.c.error_code.type.length, ERROR_CODE_LIMIT)

    def test_sdk_history_uses_the_supplied_revision_directory(self):
        from app.framework.db.migrations import histories

        sdk = SimpleNamespace(versions=history_for("agent_app").dir + "/versions")
        self.assertEqual(dict(histories(sdk))["agentscope"], "0003_run_context")

    def test_published_run_context_revision_uses_current_startup_error(self):
        from app.framework.db.errors import DatabaseStartupError

        revision = history_for("agent_app").get_revision("0003_run_context")
        self.assertIs(revision.module.DatabaseStartupError, DatabaseStartupError)

    def test_audit_default_upgrade_preserves_the_original_revision(self):
        history = history_for("agent_app")
        with capture_ddl() as output:
            history.get_revision("0001_runs").module.upgrade()
            self.assertEqual(output.getvalue().count("DEFAULT now()"), 6)
            history.get_revision("0002_audit_defaults").module.upgrade()
        self.assertEqual(output.getvalue().count("SET DEFAULT CURRENT_TIMESTAMP"), 6)

    def test_downgrade_to_base_tolerates_missing_application_tables(self):
        history = history_for("agent_app")
        with capture_ddl() as output:
            for revision in history.iterate_revisions("head", "base"):
                revision.module.downgrade()
        ddl = output.getvalue()
        for table in ("t_session", "t_run", "log_session_event"):
            self.assertIn(f"ALTER TABLE IF EXISTS agent_app.{table}", ddl)
            self.assertIn(f"DROP TABLE IF EXISTS agent_app.{table}", ddl)

    def test_locked_heads_and_postgres_constraints(self):
        self.assertEqual(
            history_for("agent_app").get_current_head(), "0003_run_context"
        )
        self.assertEqual(
            history_for("agentscope").get_current_head(),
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
