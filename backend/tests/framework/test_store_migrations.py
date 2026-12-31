import os
import traceback
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from sqlalchemy import create_mock_engine
from sqlalchemy.exc import ProgrammingError

from app.framework.agentscope.schema import sdk_schema
from app.framework.db.connection import create_engine
from app.framework.db.migrations import verify
from app.framework.db.schema import metadata
from app.bootstrap import migrate, postgres_database
from support.migrations import capture_ddl, history_for


def test_approved_thinking_upgrade_paths():
    import json
    from pathlib import Path

    from app.business.light import schema
    from app.framework.db.inspection import plans

    head = "0011_native_thinking"
    for business in (None, schema):
        selected = {p.schema: p for p in plans(sdk_schema(), business)}
        assert ("light_app" in selected) == (business is not None)
        framework = selected["agent_app"]
        assert framework.head == head
        for name in ("t_thinking_segment", "t_thinking_part"):
            assert ("table", "", name) in framework.structure
            assert ("sequence", "", name + "_id_seq") in framework.structure
    manifest = json.loads((Path(__file__).resolve().parents[2] / "startup.json").read_text("utf-8"))
    assert {(item["from"], item["to"]) for item in manifest["database"]["revisions"]
            if item["domain"] == "agent_app"} == {
        ("empty", head), ("0009_tool_confirmation", head), ("0010_embedded_mcp_service", head),
    }


def test_unapproved_framework_head_still_fails(monkeypatch):
    import pytest
    from app.framework.db import inspection
    from app.framework.db.errors import DatabaseStartupError

    monkeypatch.setattr(inspection, "histories", lambda *_: [("agent_app", "0012_unreviewed")])
    with pytest.raises(DatabaseStartupError, match="Unapproved migration head"):
        list(inspection.plans(sdk_schema(), None))


class StartupTests(unittest.IsolatedAsyncioTestCase):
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

    async def test_runtime_verification_rejects_missing_table_privilege(self):
        engine = MagicMock()
        conn = engine.connect.return_value.__aenter__.return_value
        settings = MagicMock()
        settings.one.return_value = SimpleNamespace(version=150000, encoding="UTF8")
        conn.execute.return_value = settings

        async def scalars(statement, parameters=None):
            rows = MagicMock()
            if "alembic_version" in str(statement):
                head = "0005_voice_profiles" if "agentscope" in str(statement) else "0011_native_thinking"
                rows.all.return_value = [head]
            else:
                denied = parameters.get("table") == table and privilege in parameters["privileges"]
                rows.all.return_value = [privilege] if denied else []
            return rows

        conn.scalars.side_effect = scalars
        for table, privilege in [
            ("agent_app.t_run", "INSERT"), ("agentscope.messages", "INSERT"),
            ("agentscope.agents", "UPDATE"), ("agentscope.credentials", "SELECT"),
            ("agentscope.sessions", "DELETE"), ("agent_app.t_context_fragment", "DELETE"),
            ("agent_app.t_run_observation", "DELETE"), ("agent_app.log_run_step", "DELETE"),
            ("agent_app.log_tool_audit", "UPDATE"),
            ("agent_app.t_mcp_confirmation_jti", "SELECT"),
            ("agent_app.t_mcp_confirmation_jti", "INSERT"),
            ("agent_app.t_mcp_confirmation_jti", "DELETE"),
        ]:
            with self.subTest(table=table, privilege=privilege), self.assertRaisesRegex(
                RuntimeError, rf"runtime verification.*{table}.*{privilege}"
            ):
                await verify(engine, sdk_schema())

        for table in ("agent_app.t_run_observation", "agent_app.log_run_step", "agent_app.log_tool_audit"):
            privilege = "DELETE" if table.endswith("audit") else None
            conn.scalar.side_effect = lambda sql, params: params.get("table") != table
            with self.subTest(sequence=table), self.assertRaisesRegex(RuntimeError, rf"{table}.id sequence"):
                await verify(engine, sdk_schema())

    async def test_lock_denied_aborts_before_either_schema_can_change(self):
        from app.framework.db.locks import database_lock

        connection = MagicMock()
        connection.invalidated = False

        async def reject_lock(statement, *args):
            if "pg_advisory_lock(" in str(statement):
                raise PermissionError("lock denied")
            if "SET LOCAL lock_timeout" not in str(statement):
                self.fail("Only the timeout may be set before acquiring the database lock")

        connection.execute = AsyncMock(side_effect=reject_lock)
        with self.assertRaisesRegex(PermissionError, "lock denied"):
            async with database_lock(connection, SimpleNamespace(pid=1)):
                self.fail("A failed database lock must not admit any migration")

    async def test_startup_reports_failed_connection_stage_without_driver_secrets(self):
        url = "postgresql+asyncpg://runner:runtime-secret@db.example/production"
        with patch.dict(os.environ, DATABASE_TYPE="postgresql", DATABASE_USERNAME="runner", DATABASE_PASSWORD="runtime-secret", PROJECT_ID="demo", DATABASE_TARGET_FILE=".startup/test.json", DATABASE_MIGRATION_MODE="validate"), \
             patch("asyncpg.connect", AsyncMock(side_effect=RuntimeError(url))) as connect:
            with self.assertRaisesRegex(RuntimeError, "read-only database inspection") as error:
                async with postgres_database():
                    self.fail("started after failed database connection")
            self.assertEqual(connect.await_args.kwargs["user"], "runner")
            self.assertNotIn("secret", "".join(traceback.format_exception(error.exception)))

    async def test_validate_only_uses_read_only_inspection_before_yield(self):
        url = "postgresql+asyncpg://app@db.example/test"
        engine = MagicMock()
        engine.dispose = AsyncMock()
        conn = engine.connect.return_value.__aenter__.return_value
        conn.begin = MagicMock()
        bound = dict(database_id="test-id")
        result = SimpleNamespace(database_id="test-id", state="validated")
        with (patch.dict(os.environ, DATABASE_TYPE="postgresql", DATABASE_USERNAME="runner", DATABASE_PASSWORD="runtime-secret", PROJECT_ID="demo",
                         DATABASE_TARGET_FILE=".startup/test.json", DATABASE_MIGRATION_MODE="validate"),
              patch("app.framework.db.startup.create_engine", return_value=engine) as create,
              patch("app.framework.db.startup.read_target", return_value=bound),
              patch("app.framework.db.startup.inspect_database", return_value=result) as inspect,
              patch("alembic.command.upgrade") as upgrade_db):
            async with postgres_database() as (runtime, connection_url):
                self.assertEqual(create.call_args.args[0].username, "runner")
                inspect.assert_awaited_once()
                self.assertIs(inspect.await_args.args[0], conn)
                self.assertIn("READ ONLY", str(conn.execute.await_args.args[0]))
                upgrade_db.assert_not_called()
                self.assertIs(engine, runtime)
                self.assertNotIn("runtime-secret", str(connection_url))
                engine.dispose.assert_not_awaited()
            engine.dispose.assert_awaited_once()

    async def test_validate_mode_only_recovers_verified_targets_during_preparation(self):
        from app.framework.config.startup import Blocked
        from app.framework.db.startup import managed_database

        engine = MagicMock()
        engine.dispose = AsyncMock()
        conn = engine.connect.return_value.__aenter__.return_value
        conn.begin = MagicMock()
        target = {"dedicated": True}
        bound = dict(target, database_id="verified-id")
        result = SimpleNamespace(database_id=None, state="empty")
        with (patch.dict(os.environ, DATABASE_TYPE="postgresql", DATABASE_USERNAME="runner",
                         DATABASE_PASSWORD="fixture", PROJECT_ID="demo", DATABASE_MIGRATION_MODE="validate"),
              patch("app.framework.db.startup.create_engine", return_value=engine),
              patch("app.framework.db.startup.read_target", return_value=target) as read,
              patch("app.framework.db.startup.inspect_database", return_value=result),
              patch("app.framework.db.startup.prepare_binding", return_value=target) as prepare,
              patch("app.framework.db.startup.save_binding") as save,
              patch("alembic.command.upgrade") as migrate):
            for state in ("empty", "upgrade_required", "validated"):
                result.state = state
                result.database_id = None if state == "empty" else "verified-id"
                for action in ("db-validate", "db-prepare", "prepare"):
                    if state == "validated" and action != "db-validate":
                        continue
                    with self.assertRaises(Blocked) as failure:
                        async with managed_database(sdk_schema(), None, action):
                            self.fail("unbound target admitted")
                    self.assertEqual(failure.exception.code, "target" if state == "validated" else "history")
                    if state != "validated":
                        self.assertIn("db-migrate", failure.exception.item["remedy"])
            save.assert_not_called()
            prepare.assert_not_called()
            for action in ("db-prepare", "prepare"):
                read.side_effect = [target, bound]
                async with managed_database(sdk_schema(), None, action) as (_, status):
                    self.assertEqual(status.state, "validated")
                save.assert_called_once_with(target, "verified-id")
                save.reset_mock()
            self.assertTrue(all("READ ONLY" in str(call.args[0]) for call in conn.execute.await_args_list))
            migrate.assert_not_called()

    async def test_standalone_migration_requires_postgres(self):
        with patch.dict(os.environ, DATABASE_TYPE="sqlite"), \
             self.assertRaisesRegex(RuntimeError, "DATABASE_TYPE"):
            await migrate()


class MigrationTests(unittest.TestCase):
    def test_public_error_code_limit_matches_storage(self):
        from app.framework.db.schema import runs
        from app.framework.runtime.errors import ERROR_CODE_LIMIT

        self.assertEqual(ERROR_CODE_LIMIT, 64)
        self.assertEqual(runs.c.error_code.type.length, ERROR_CODE_LIMIT)

    def test_sdk_history_uses_the_supplied_revision_directory(self):
        from app.framework.db.migrations import histories

        sdk = SimpleNamespace(versions=history_for("agent_app").dir + "/versions")
        self.assertEqual(dict(histories(sdk))["agentscope"], "0011_native_thinking")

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
            history_for("agent_app").get_current_head(), "0011_native_thinking"
        )
        revision = history_for("agent_app").get_revision("0011_native_thinking")
        with capture_ddl() as output:
            revision.module.upgrade()
        for name in ("t_thinking_segment", "t_thinking_part", "idx_session_projection", "idx_thinking_expiry"):
            self.assertIn(name, output.getvalue())
        revision = history_for("agent_app").get_revision("0010_embedded_mcp_service")
        self.assertEqual(revision.down_revision, "0009_tool_confirmation")
        with capture_ddl() as output:
            revision.module.upgrade()
        for fragment in ("CREATE TABLE agent_app.t_mcp_confirmation_jti",
                         "PRIMARY KEY (created_by, issuer, audience, jti)",
                         "idx_t_mcp_confirmation_jti_expires",
                         "owner_kind IN ('user','development','service')"):
            self.assertIn(fragment, output.getvalue())
        revision = history_for("agent_app").get_revision("0009_tool_confirmation")
        self.assertEqual(revision.down_revision, "0008_knowledge_delivery")
        with capture_ddl() as output:
            revision.module.upgrade()
        for fragment in ("WHERE resolution = 'pending'", "dispatch_reserved_at", "log_tool_confirmation",
                         "UNIQUE (created_by, session_id, original_run_id, key_digest)"):
            self.assertIn(fragment, output.getvalue())
        revision = history_for("agent_app").get_revision("0008_knowledge_delivery")
        self.assertEqual(revision.down_revision, "0007_run_observation")
        with capture_ddl() as output:
            revision.module.upgrade()
        self.assertIn("knowledge_delivery JSONB", output.getvalue())
        revision = history_for("agent_app").get_revision("0007_run_observation")
        self.assertEqual(revision.down_revision, "0006_context_fragments")
        self.assertCountEqual(history_for("agent_app").get_revision("0006_context_fragments").down_revision,
                              ("0005_session_access", "0005_context_fragments"))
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
        self.assertEqual(sql.count("CREATE TABLE agent_app."), 13)
        with capture_ddl() as output:
            revision.module.upgrade()
        for fragment in ("internal_reason VARCHAR(64)", "CONSTRAINT ck_t_run_internal_reason CHECK",
                         "resources JSONB", "UNIQUE (run_id)", "UNIQUE (run_id, step_id)",
                         "UNIQUE (created_by, invocation_id)", "agent_app.log_run_step (run_id, seq)",
                         "agent_app.log_tool_audit (created_by, run_no, id)"):
            self.assertIn(fragment, sql)
            self.assertIn(fragment, output.getvalue())
        self.assertIn("WHERE status IN (1, 2, 3)", sql)
        self.assertIn("UNIQUE (session_id, seq)", sql)
        self.assertIn("UNIQUE (session_id, boot_id, source_entry_id)", sql)
        self.assertIn("success_state JSONB", sql)
        revision = history_for("agent_app").get_revision("0005_session_access")
        self.assertEqual(revision.down_revision, "0004_run_results")
        with capture_ddl() as output:
            revision.module.upgrade()
        for fragment in ("owner_kind VARCHAR(16)", "owner_id VARCHAR(255)", "access_manifest JSONB",
                         "CONSTRAINT ck_t_session_owner CHECK",
                         "INDEX idx_t_session_owner_updated ON agent_app.t_session "
                         "(created_by, owner_kind, owner_id, is_deleted, updated_at, id)"):
            self.assertIn(fragment, sql)
            self.assertIn(fragment, output.getvalue())
        self.assertNotIn("UPDATE ", output.getvalue())
        self.assertIn("output_type TEXT", sql)
        self.assertIn("structured_output JSONB", sql)
        self.assertEqual(sql.count("DEFAULT CURRENT_TIMESTAMP"), 25)
        self.assertIn("UNIQUE (session_id, run_id, ref, part_no)", sql)

    def test_run_results_revision_adds_only_nullable_columns(self):
        history = history_for("agent_app")
        revision = history.get_revision("0004_run_results")
        self.assertEqual(revision.down_revision, "0003_run_context")
        with capture_ddl() as output:
            revision.module.upgrade()
        ddl = output.getvalue()
        self.assertEqual(ddl.count("ALTER TABLE agent_app.t_run ADD COLUMN"), 2)
        self.assertIn("output_type TEXT", ddl)
        self.assertIn("structured_output JSONB", ddl)
        self.assertNotIn("NOT NULL", ddl)
        with capture_ddl() as output:
            revision.module.downgrade()
        ddl = output.getvalue()
        self.assertIn("DROP COLUMN IF EXISTS structured_output", ddl)
        self.assertIn("DROP COLUMN IF EXISTS output_type", ddl)

    def test_run_result_columns_match_metadata_without_new_indexes(self):
        from app.framework.db.schema import runs
        for name, sql_type in (("output_type", "TEXT"), ("structured_output", "JSON")):
            column = runs.c[name]
            self.assertTrue(column.nullable)
            self.assertIn(sql_type, str(column.type).upper())
        names = {index.name for index in runs.indexes}
        self.assertEqual(names, {"idx_t_run_session_id_id", "uk_t_run_active"})

    def test_ssl_mode_is_configurable(self):
        from certifi import where
        self.enterContext(patch.dict(os.environ, DATABASE_SSL_ROOT_CERT=where()))
        for mode in ("disable", "prefer", "require", "verify-full", "verify-ca"):
            create_engine(f"postgresql+asyncpg://example/db?ssl={mode}")
        with self.assertRaises(ValueError):
            create_engine("postgresql+asyncpg://example/db?ssl=invalid")
