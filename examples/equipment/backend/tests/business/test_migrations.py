from unittest import TestCase

from alembic import command
from sqlalchemy import create_engine, inspect

from app.business import application
from app.db.migrations import migration_config


class EquipmentMigrations(TestCase):
    def test_upgrade_and_downgrade_keep_orders_and_receipts(self):
        engine = create_engine("sqlite://")
        self.addCleanup(engine.dispose)
        with engine.begin() as conn:
            conn.exec_driver_sql("ATTACH DATABASE ':memory:' AS equipment")
            conn.exec_driver_sql("PRAGMA foreign_keys=ON")
            self.check_migrations(conn)

    def check_migrations(self, conn):
        config = migration_config("equipment", application.database)
        config.attributes["connection"] = conn
        command.upgrade(config, "0001_orders")
        sql = conn.exec_driver_sql
        sql("INSERT INTO equipment.work_orders VALUES ('o1', 'r1', 'W01', 'A08', 'repair')")
        sql("INSERT INTO equipment.order_attempts VALUES ('r1', 'o1'), ('r2', 'o1')")
        for migrate, revision in (
            (command.upgrade, "0002_reports"),
            (command.downgrade, "0001_orders"),
            (command.upgrade, "0002_reports"),
        ):
            with self.subTest(revision=revision):
                migrate(config, revision)
                self.assertEqual(sql("SELECT version_num FROM equipment.alembic_version").scalar_one(), revision)
                self.assertEqual(sql("SELECT * FROM equipment.work_orders").all(),
                                 [("o1", "r1", "W01", "A08", "repair")])
                self.assertEqual(sql("SELECT * FROM equipment.order_attempts ORDER BY run_id").all(),
                                 [("r1", "o1"), ("r2", "o1")])
                self.assertEqual(inspect(conn).has_table("reports", schema="equipment"), revision == "0002_reports")
                if revision == "0002_reports":
                    sql("INSERT INTO equipment.reports VALUES ('r2','r1','s1','W01','A08','ok','o1')")
