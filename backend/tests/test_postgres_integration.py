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

    def test_scoped_application_role_and_cleanup(self):
        import secrets
        from urllib.parse import quote, urlsplit, urlunsplit
        from unittest.mock import patch

        import psycopg
        from psycopg import sql

        admin_dsn = os.environ["AI_TWIN_TEST_POSTGRES_DSN"]
        password = secrets.token_urlsafe(24)
        # This database and these roles are created only in the isolated CI
        # service. Test real login roles, not SET ROLE from a superuser.
        with psycopg.connect(admin_dsn, autocommit=True) as bootstrap:
            bootstrap.execute(sql.SQL("CREATE ROLE ai_twin_ci_service LOGIN NOSUPERUSER BYPASSRLS PASSWORD {}").format(sql.Literal(password)))
            bootstrap.execute("CREATE ROLE ai_twin_ci_tenant NOLOGIN NOSUPERUSER NOBYPASSRLS")
            bootstrap.execute("GRANT ai_twin_ci_tenant TO ai_twin_ci_service")
            bootstrap.execute("CREATE DATABASE ai_twin_scoped_ci OWNER ai_twin_ci_service")
        parsed = urlsplit(admin_dsn)
        host = parsed.hostname
        if parsed.port:
            host = f"{host}:{parsed.port}"
        admin_db = urlunsplit((parsed.scheme, parsed.netloc, "/ai_twin_scoped_ci", parsed.query, ""))
        service_dsn = urlunsplit((parsed.scheme, f"ai_twin_ci_service:{quote(password, safe='')}@{host}", "/ai_twin_scoped_ci", parsed.query, ""))
        with psycopg.connect(admin_db, autocommit=True) as bootstrap:
            bootstrap.execute("GRANT USAGE ON SCHEMA public TO ai_twin_ci_tenant")
            bootstrap.execute("ALTER DEFAULT PRIVILEGES FOR ROLE ai_twin_ci_service IN SCHEMA public GRANT SELECT,INSERT,UPDATE,DELETE ON TABLES TO ai_twin_ci_tenant")
        with patch.dict(os.environ, {"AI_TWIN_REQUIRE_POSTGRES": "1", "AI_TWIN_PG_TENANT_ROLE": "ai_twin_ci_tenant"}):
            svc = SaaSService(db_path=service_dsn, expose_otp_for_tests=True)
            self.addCleanup(svc.db.close)
            def login(email):
                _, otp = svc.request_otp(email)
                _, auth = svc.verify_otp(email, otp["_test_code"])
                token = auth["token"]
                return token, svc.list_workspaces(token)[1]["workspaces"][0]["id"]
            token, wid = login("tenant-a@example.test")
            _, other = login("tenant-b@example.test")
            self.assertEqual(svc.handle("GET", ["workspaces", wid, "usage"], {}, token)[0], 200)
            self.assertEqual(svc.handle("GET", ["workspaces", other, "usage"], {}, token)[0], 403)
            with svc.lock:
                # Seed both tenants using the explicitly privileged service role.
                direct = ("orders", "invites", "api_events", "error_events",
                          "support_tickets", "analytics_events")
                for workspace in (wid, other):
                    for table in direct:
                        svc.db.execute(f"INSERT INTO {table}(id,workspace_id) VALUES(?,?)",
                                       (workspace, workspace))
                    svc.db.execute("INSERT INTO checkout_orders(provider_ref,workspace_id) VALUES(?,?)",
                                   (workspace, workspace))
                    svc.db.execute("INSERT INTO checkout_refund_ledger(checkout_ref,idempotency_key) VALUES(?,?)",
                                   (workspace, workspace))
                    svc.db.execute("INSERT INTO ticket_messages(id,ticket_id) VALUES(?,?)",
                                   (workspace, workspace))
                svc.db.commit()
                protected = [(table, "id") for table in direct] + [
                    ("checkout_refund_ledger", "checkout_ref"), ("ticket_messages", "ticket_id")]
                with svc.db.tenant_scope("ai_twin_ci_tenant", ""):
                    for table, key in protected:
                        self.assertEqual(list(svc.db.execute(f"SELECT {key} FROM {table}")), [])
                with svc.db.tenant_scope("ai_twin_ci_tenant", wid):
                    self.assertEqual([r[0] for r in svc.db.execute("SELECT id FROM workspaces")], [wid])
                    svc.db.commit()
                    self.assertEqual([r[0] for r in svc.db.execute("SELECT id FROM workspaces")], [wid])
                    for table, key in protected:
                        with self.subTest(table=table):
                            self.assertEqual([r[0] for r in svc.db.execute(f"SELECT {key} FROM {table}")], [wid])
                            self.assertEqual(svc.db.execute(f"UPDATE {table} SET {key}={key} WHERE {key}=?", (other,)).rowcount, 0)
                            with self.assertRaises(psycopg.errors.InsufficientPrivilege):
                                if table == "checkout_refund_ledger":
                                    svc.db.execute("INSERT INTO checkout_refund_ledger(checkout_ref,idempotency_key) VALUES(?,?)", (other, "blocked"))
                                elif table == "ticket_messages":
                                    svc.db.execute("INSERT INTO ticket_messages(id,ticket_id) VALUES(?,?)", ("blocked", other))
                                else:
                                    svc.db.execute(f"INSERT INTO {table}(id,workspace_id) VALUES(?,?)", ("blocked", other))
                            svc.db.rollback()
                self.assertEqual(svc.db.execute("SELECT current_user").fetchone()[0], "ai_twin_ci_service")
                self.assertEqual(svc.db.execute("SELECT COUNT(*) FROM workspaces").fetchone()[0], 2)
