"""Audit 16: Postgres translate/RLS, rollback backup args, coverage gates."""
import importlib.util
import os
import pathlib
import subprocess
import sys
import tempfile
import types
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from backend.postgres import (PostgresConnection, _Cursor, _Row,
                              split_script, translate)


def _load_coverage_check():
    spec = importlib.util.spec_from_file_location(
        "coverage_check", ROOT / "qa" / "coverage-check.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class TranslateReplaceTests(unittest.TestCase):
    def test_replace_upserts_known_tables(self):
        cases = {
            "INSERT OR REPLACE INTO memberships VALUES(?,?,?)":
                "ON CONFLICT (workspace_id, user_id) DO UPDATE SET role=EXCLUDED.role",
            "INSERT OR REPLACE INTO tenant_config VALUES(?,?)":
                "ON CONFLICT (workspace_id) DO UPDATE SET config_json=EXCLUDED.config_json",
            "INSERT OR REPLACE INTO checkout_orders VALUES(?,?,?,?,?,'pending',?,?,NULL)":
                "ON CONFLICT (provider_ref) DO UPDATE SET workspace_id=EXCLUDED.workspace_id",
            "INSERT OR REPLACE INTO subscriptions VALUES(?,?,'active',?,?,?)":
                "ON CONFLICT (workspace_id) DO UPDATE SET plan=EXCLUDED.plan",
            "INSERT OR REPLACE INTO privacy_settings VALUES(?,?)":
                "ON CONFLICT (user_id) DO UPDATE SET settings_json=EXCLUDED.settings_json",
        }
        for sql, expected in cases.items():
            out = translate(sql)
            self.assertIn(expected, out, sql)
            self.assertNotIn("OR REPLACE", out)
            self.assertEqual(out.count("%s"), sql.count("?"), sql)

    def test_replace_lowercase_quoted_and_explicit_columns(self):
        out = translate(
            'insert or replace into "tenant_config" '
            "(workspace_id, config_json) values (?, ?);")
        self.assertTrue(out.startswith("INSERT INTO tenant_config"), out)
        self.assertIn("DO UPDATE SET config_json=EXCLUDED.config_json", out)
        self.assertNotIn(";", out)

    def test_replace_unknown_table_fails_closed(self):
        with self.assertRaises(ValueError):
            translate("INSERT OR REPLACE INTO mystery VALUES(?,?)")

    def test_replace_without_pk_column_fails_closed(self):
        with self.assertRaises(ValueError):
            translate("INSERT OR REPLACE INTO tenant_config(config_json) VALUES(?)")

    def test_insert_translation_preserves_values_token_boundary(self):
        self.assertEqual(translate("INSERT OR IGNORE INTO schema_migrations VALUES(?,?)"),
                         "INSERT INTO schema_migrations VALUES(%s,%s) ON CONFLICT DO NOTHING")
        self.assertTrue(translate("INSERT OR REPLACE INTO subscriptions VALUES(?,?,?,?,?,?)").startswith("INSERT INTO subscriptions VALUES("))

    def test_ignore_any_table_and_plain_schema_migrations(self):
        self.assertIn("ON CONFLICT DO NOTHING", translate(
            "insert or ignore into users values(?,?,?,?,?)"))
        self.assertIn("ON CONFLICT DO NOTHING", translate(
            "INSERT INTO schema_migrations VALUES(?,?);"))
        # Plain inserts elsewhere must not gain conflict handling.
        self.assertNotIn("ON CONFLICT", translate(
            "INSERT INTO users VALUES(?,?,?,?,?)"))

    def test_percent_escaping_and_literal_preservation(self):
        out = translate(
            "SELECT * FROM api_events WHERE route LIKE '%/auth/%' AND ts>=?")
        self.assertIn("LIKE '%%/auth/%%'", out)
        self.assertTrue(out.endswith("ts>=%s"), out)
        # ? / REAL / ; inside literals are data, not syntax.
        out = translate("SELECT 'what? REAL; 100%' WHERE id=?")
        self.assertEqual(out, "SELECT 'what? REAL; 100%%' WHERE id=%s")

    def test_begin_and_pragma_variants(self):
        for sql in ("BEGIN IMMEDIATE", "begin immediate;", " BEGIN  EXCLUSIVE "):
            self.assertEqual(translate(sql), "BEGIN")
        self.assertEqual(translate("pragma foreign_keys=ON"),
                         "SELECT 1 WHERE false")


class SplitScriptTests(unittest.TestCase):
    def test_semicolons_in_literals_comments_and_dollar_quotes(self):
        script = (
            "CREATE TABLE t(x TEXT DEFAULT ';');\n"
            "-- comment; with semicolon\n"
            "DO $$ BEGIN RAISE NOTICE 'a;b'; END $$;\n"
            "INSERT INTO t VALUES('it''s;ok'); /* block; */ SELECT 1")
        stmts = split_script(script)
        self.assertEqual(len(stmts), 4, stmts)
        self.assertIn("DO $$", stmts[1])
        self.assertIn("it''s;ok", stmts[2])

    def test_executescript_rolls_back_on_error(self):
        executed = []

        class FakeCursor:
            rowcount = 0
            description = None
            def execute(self, sql, args=()):
                executed.append(sql)
                if "BOOM" in sql:
                    raise RuntimeError("boom")

        class FakeConn:
            rolled = False
            def cursor(self):
                return FakeCursor()
            def rollback(self):
                self.rolled = True

        fake_conn = FakeConn()
        fake_psycopg = types.ModuleType("psycopg")
        fake_rows = types.ModuleType("psycopg.rows")
        fake_rows.dict_row = object()
        fake_psycopg.rows = fake_rows
        fake_psycopg.connect = lambda url, **kw: fake_conn
        with mock.patch.dict(sys.modules, {"psycopg": fake_psycopg,
                                           "psycopg.rows": fake_rows}):
            conn = PostgresConnection("postgresql://u@127.0.0.1/db")
        with self.assertRaises(RuntimeError):
            conn.executescript("CREATE TABLE a(x REAL); BOOM; SELECT 1")
        self.assertTrue(fake_conn.rolled)
        self.assertEqual(len(executed), 2)  # third statement never ran


class RowCursorTests(unittest.TestCase):
    def test_row_integer_index_parity(self):
        row = _Row({"version": 4, "applied_at": 1.5})
        self.assertEqual(row[0], 4)
        self.assertEqual(row[-1], 1.5)
        self.assertEqual(row["version"], 4)
        self.assertEqual(dict(row), {"version": 4, "applied_at": 1.5})

    def test_cursor_without_result_set(self):
        class Cur:
            rowcount = 1
            description = None
            def fetchone(self):
                raise AssertionError("must not fetch without a result set")
            def fetchall(self):
                raise AssertionError("must not fetch without a result set")
        cursor = _Cursor(Cur())
        self.assertIsNone(cursor.fetchone())
        self.assertEqual(cursor.fetchall(), [])


class RlsMigrationTests(unittest.TestCase):
    def test_force_with_check_and_fail_closed_setting(self):
        sql = (ROOT / "ops/postgres/migrations"
               / "002_checkout_refund_rls.sql").read_text()
        for table in ("workspaces", "memberships", "tenant_config",
                      "usage_events", "subscriptions", "billing_events",
                      "checkout_orders", "refund_requests"):
            self.assertIn(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY", sql)
            self.assertIn(f"DROP POLICY IF EXISTS tenant_isolation ON {table}", sql)
            self.assertIn(f"CREATE POLICY tenant_isolation ON {table}", sql)
        self.assertEqual(sql.count("\n  WITH CHECK"), 8)
        self.assertIn("nullif(current_setting('app.workspace_id', true), '')", sql)
        # The old all-or-nothing guard silently skipped missing policies.
        self.assertNotIn("IF NOT EXISTS (SELECT 1 FROM pg_policies", sql)


class RollbackScriptTests(unittest.TestCase):
    def _run(self, app, *args):
        env = dict(os.environ, AI_TWIN_APP=str(app))
        return subprocess.run(
            ["bash", str(ROOT / "ops/rollback.sh"), *args],
            capture_output=True, text=True, env=env)

    def test_backup_invocation_matches_backup_py_cli(self):
        script = (ROOT / "ops/rollback.sh").read_text()
        self.assertNotIn('--app "$APP"', script)
        self.assertIn("BACKUP_ARGS=(create)", script)
        self.assertIn('--sessions-dir "$APP/agent/sessions"', script)
        self.assertIn('--backend-data-dir "$APP/backend-data"', script)
        # Every flag rollback passes must exist in backup.py's parser.
        help_out = subprocess.run(
            [sys.executable, str(ROOT / "ops/backup.py"), "--help"],
            capture_output=True, text=True).stdout
        for flag in ("--sessions-dir", "--backend-data-dir"):
            self.assertIn(flag, help_out)

    def test_dry_run_and_validation(self):
        with tempfile.TemporaryDirectory() as tmp:
            app = pathlib.Path(tmp)
            (app / ".known-good-sha").write_text("ABCDEF1234567\n")
            ok = self._run(app, "--dry-run")
            self.assertEqual(ok.returncode, 0, ok.stderr)
            self.assertIn("abcdef1234567", ok.stdout)
            self.assertNotEqual(self._run(app, "--exectue").returncode, 0)
            self.assertNotEqual(
                self._run(app, "--dry-run", "extra").returncode, 0)
            # Garbage containing hex characters must not fabricate a SHA.
            (app / ".known-good-sha").write_text("release deadbeef cafe\n")
            self.assertNotEqual(self._run(app, "--dry-run").returncode, 0)


class CoverageGateTests(unittest.TestCase):
    def test_threshold_parsing_is_strict(self):
        module = _load_coverage_check()
        args = module.parse_args(["--fail-under=85", "--per-file-floor", "55"])
        self.assertEqual((args.fail_under, args.per_file_floor), (85.0, 55.0))
        for bad in (["--fail-under"], ["--fail-under", "soon"],
                    ["--fail-under", "101"], ["--per-file-floor", "-1"],
                    ["--fail-underr", "85"], ["--unknown"]):
            with self.assertRaises(SystemExit, msg=str(bad)):
                module.parse_args(bad)

    def test_per_file_floor_never_passes_vacuously(self):
        module = _load_coverage_check()
        bad, measured = module.backend_files_below({}, 55)
        self.assertEqual((bad, measured), ([], 0))
        files = {
            "backend/saas.py": {"summary": {"percent_covered": 90.0}},
            "backend/postgres.py": {"summary": {"percent_covered": 40.0}},
            "backend/tests/test_x.py": {"summary": {"percent_covered": 0.0}},
            "backend/__init__.py": {"summary": {"percent_covered": 0.0}},
            "ops/backup.py": {"summary": {"percent_covered": 0.0}},
        }
        bad, measured = module.backend_files_below(files, 55)
        self.assertEqual(measured, 2)
        self.assertEqual(bad, ["backend/postgres.py 40.0%"])


if __name__ == "__main__":
    unittest.main()
