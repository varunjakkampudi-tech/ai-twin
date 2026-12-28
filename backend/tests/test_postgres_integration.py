"""Real PostgreSQL adapter and RLS policy smoke, only on an isolated CI DB."""
import os
import unittest

from backend.saas import SaaSService, POSTGRES_RLS_DDL


@unittest.skipUnless(os.environ.get("AI_TWIN_TEST_POSTGRES_DSN"), "isolated PostgreSQL CI service required")
class PostgresIntegrationTests(unittest.TestCase):
    def test_migration_restart_upsert_row_index_and_rls(self):
        dsn = os.environ["AI_TWIN_TEST_POSTGRES_DSN"]
        service = SaaSService(db_path=dsn, expose_otp_for_tests=True)
        self.assertEqual(service.database_engine, "postgres")
        _, first = service.request_otp("first@example.test")
        _, auth = service.verify_otp("first@example.test", first["_test_code"])
        token = auth["token"]
        wid = service.list_workspaces(token)[1]["workspaces"][0]["id"]
        _, second = service.request_otp("second@example.test")
        _, other = service.verify_otp("second@example.test", second["_test_code"])
        other_wid = service.list_workspaces(other["token"])[1]["workspaces"][0]["id"]
        with service.lock:
            service.db.execute("INSERT OR REPLACE INTO subscriptions VALUES(?,?,'active',?,?,?)",
                               (wid, "starter", "razorpay", "p1", 123.0))
            service.db.execute("INSERT OR REPLACE INTO subscriptions VALUES(?,?,'active',?,?,?)",
                               (wid, "pro", "razorpay", "p2", 456.0))
            service.db.commit()
            self.assertEqual(service.db.execute("SELECT plan FROM subscriptions WHERE workspace_id=?", (wid,)).fetchone()[0], "pro")
        service.db.close()
        service = SaaSService(db_path=dsn, expose_otp_for_tests=True)
        self.assertEqual(service._one("SELECT plan FROM subscriptions WHERE workspace_id=?", (wid,))["plan"], "pro")
        # Apply and verify RLS in a disposable database, not a production
        # connection. The application still needs scoped request wiring.
        db = service.db
        try:
            db.executescript(POSTGRES_RLS_DDL)
            db.execute("CREATE ROLE ai_twin_test_scoped NOLOGIN NOSUPERUSER NOBYPASSRLS")
            db.execute("GRANT USAGE ON SCHEMA public TO ai_twin_test_scoped")
            db.execute("GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO ai_twin_test_scoped")
            db.commit()
            db.execute("SET ROLE ai_twin_test_scoped")
            self.assertEqual(db.execute("SELECT COUNT(*) FROM workspaces").fetchone()[0], 0)
            db.execute("SELECT set_config('app.workspace_id', ?, true)", (wid,))
            self.assertEqual([r[0] for r in db.execute("SELECT id FROM workspaces")], [wid])
            self.assertEqual(db.execute("UPDATE workspaces SET name='cross tenant' WHERE id=?", (other_wid,)).rowcount, 0)
            with self.assertRaises(Exception):
                db.execute("INSERT INTO workspaces(id,name) VALUES(?,?)", ("foreign", "blocked"))
            db.rollback()
        finally:
            db.close()
