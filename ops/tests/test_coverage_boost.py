"""Coverage-boost tests (CI ratchet): _ops_common env/dir/alert paths,
usage-ledger parsing, backup key/archive errors and health checks.
Loopback only; no provider calls."""
from __future__ import annotations

import base64
import json
import os
import sqlite3
import sys
import tempfile
import threading
import unittest
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest import mock

OPS_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(OPS_DIR))

import _ops_common as common  # noqa: E402
import backup  # noqa: E402
import health_check  # noqa: E402
import usage_alert  # noqa: E402

NOW = datetime(2026, 12, 28, tzinfo=timezone.utc)


class OpsCommonTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def env(self, values):
        return mock.patch.dict(os.environ, values, clear=False)

    def test_env_int_float_validation(self):
        with self.env({"OPS_X_INT": "7", "OPS_X_FLOAT": "2.5"}):
            self.assertEqual(common.env_int("OPS_X_INT", 1), 7)
            self.assertEqual(common.env_float("OPS_X_FLOAT", 1.0), 2.5)
        with self.env({"OPS_X_INT": "seven"}):
            with self.assertRaises(ValueError):
                common.env_int("OPS_X_INT", 1)
        with self.env({"OPS_X_FLOAT": "lots"}):
            with self.assertRaises(ValueError):
                common.env_float("OPS_X_FLOAT", 1.0)
        with self.env({"OPS_X_INT": "", "OPS_X_FLOAT": ""}):
            self.assertEqual(common.env_int("OPS_X_INT", 3), 3)
            self.assertEqual(common.env_float("OPS_X_FLOAT", 3.5), 3.5)

    def test_directory_resolution(self):
        with self.env({"OPS_STATE_DIR": str(self.root / "state"),
                       "OPS_BACKUP_DIR": str(self.root / "backups"),
                       "OPS_SESSIONS_DIR": str(self.root / "sessions"),
                       "OPS_BACKEND_DATA_DIR": "relative-data"}):
            self.assertEqual(common.backup_dir(), self.root / "backups")
            self.assertEqual(common.sessions_dir(), self.root / "sessions")
            self.assertEqual(common.backend_data_dir(),
                             common.REPO_ROOT / "relative-data")
        with self.env({"OPS_BACKUP_DIR": "",
                       "OPS_STATE_DIR": str(self.root / "state"),
                       "OPS_SESSIONS_DIR": "rel-sessions",
                       "SESSIONS_DIR": "",
                       "OPS_BACKEND_DATA_DIR": "",
                       "BACKEND_DATA_DIR": str(self.root / "data")}):
            self.assertEqual(common.backup_dir(),
                             self.root / "backups")
            self.assertEqual(common.sessions_dir(),
                             common.REPO_ROOT / "agent" / "rel-sessions")
            self.assertEqual(common.backend_data_dir(), self.root / "data")

    def test_atomic_write_failure_cleans_temp(self):
        target = self.root / "sub" / "file.bin"
        with mock.patch.object(common.os, "replace",
                               side_effect=OSError("boom")):
            with self.assertRaises(OSError):
                common.atomic_write(target, b"data")
        self.assertEqual(list(target.parent.glob("*.tmp*")), [])

    def test_file_lock_contention(self):
        with self.env({"OPS_STATE_DIR": str(self.root / "state")}):
            with common.file_lock("job"):
                with self.assertRaises(RuntimeError):
                    with common.file_lock("job"):
                        pass

    def test_send_alert_refuses_plain_http_and_records(self):
        with self.env({"OPS_STATE_DIR": str(self.root / "state"),
                       "OPS_ALERT_WEBHOOK_URL": "http://example.com/hook"}):
            outcome = common.send_alert("k", "warn", "m", {})
        self.assertTrue(outcome["recorded"])
        self.assertTrue(outcome["webhook"].startswith("refused"))
        self.assertTrue(
            (self.root / "state" / "alerts.jsonl").is_file())

    def test_send_alert_loopback_webhook_and_failure(self):
        received = []

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                received.append(self.rfile.read(
                    int(self.headers["Content-Length"])))
                self.send_response(204)
                self.end_headers()

            def log_message(self, *args):
                pass

        server = HTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            url = f"http://127.0.0.1:{server.server_address[1]}/hook"
            with self.env({"OPS_STATE_DIR": str(self.root / "state"),
                           "OPS_ALERT_WEBHOOK_URL": url}):
                outcome = common.send_alert("k", "warn", "m", {"a": 1})
            self.assertEqual(outcome["webhook"], "sent:204")
            self.assertEqual(json.loads(received[0])["kind"], "k")
        finally:
            server.shutdown()
        with self.env({"OPS_STATE_DIR": str(self.root / "state"),
                       "OPS_ALERT_WEBHOOK_URL":
                           "http://127.0.0.1:9/hook"}):
            outcome = common.send_alert("k", "warn", "m", {})
        self.assertTrue(outcome["webhook"].startswith("failed:"))

    def test_send_alert_dry_run_and_record_error(self):
        outcome = common.send_alert("k", "warn", "m", {}, dry_run=True)
        self.assertEqual(outcome["webhook"], "skipped-dry-run")
        blocker = self.root / "blocker"
        blocker.write_text("file, not a dir", encoding="utf-8")
        with self.env({"OPS_STATE_DIR": str(blocker / "state"),
                       "OPS_ALERT_WEBHOOK_URL": ""}):
            outcome = common.send_alert("k", "warn", "m", {})
        self.assertFalse(outcome["recorded"])
        self.assertIn("record_error", outcome)


class UsageAlertTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.ledger = Path(self.tmp.name) / "usage-ledger.json"

    def tearDown(self):
        self.tmp.cleanup()

    def write(self, data):
        self.ledger.write_text(
            data if isinstance(data, str) else json.dumps(data),
            encoding="utf-8")

    def test_missing_and_legacy_ledger(self):
        self.assertFalse(
            usage_alert.read_ledger(self.ledger, "2026-12", NOW)["exists"])
        self.write({"2026-12": 12.5, "2026-11": 3})
        result = usage_alert.read_ledger(self.ledger, "2026-12", NOW)
        self.assertEqual(result["used_minutes"], 12.5)

    def test_invalid_ledgers_fail_closed(self):
        for data in ("not json", "[1, 2]",
                     {"version": 3},
                     {"version": 2, "months": []},
                     {"2026-13": 1},
                     {"2026-12": -1},
                     {"2026-12": True}):
            self.write(data)
            with self.assertRaises(usage_alert.LedgerError, msg=str(data)):
                usage_alert.read_ledger(self.ledger, "2026-12", NOW)

    def test_reservations(self):
        self.write({"version": 2, "months": {"2026-12": 10},
                    "reservations": {
                        "live": {"month": "2026-12", "minutes": 5,
                                 "expires_at":
                                     "2026-12-29T00:00:00+00:00"},
                        "old": {"month": "2026-12", "minutes": 7,
                                "expires_at":
                                    "2026-12-27T00:00:00+00:00"}}})
        result = usage_alert.read_ledger(self.ledger, "2026-12", NOW)
        self.assertEqual(result["reserved_minutes"], 5.0)
        for reservation in (
                {"month": "bad", "minutes": 1,
                 "expires_at": "2026-12-29T00:00:00+00:00"},
                {"month": "2026-12", "minutes": 1,
                 "expires_at": "not-a-time"},
                {"month": "2026-12", "minutes": 1,
                 "expires_at": "2026-12-29T00:00:00"}):
            self.write({"version": 2, "months": {},
                        "reservations": {"r": reservation}})
            with self.assertRaises(usage_alert.LedgerError):
                usage_alert.read_ledger(self.ledger, "2026-12", NOW)

    def test_thresholds_and_state(self):
        self.assertEqual(usage_alert.parse_thresholds("90,50,90"),
                         [50.0, 90.0])
        for raw in ("abc", "0", "101", ""):
            with self.assertRaises(ValueError):
                usage_alert.parse_thresholds(raw)
        self.assertEqual(usage_alert.crossed(95, [50.0, 90.0]),
                         [50.0, 90.0])
        state = Path(self.tmp.name) / "state.json"
        self.assertEqual(usage_alert.load_state(state), {})
        state.write_text("{bad", encoding="utf-8")
        with self.assertRaises(usage_alert.LedgerError):
            usage_alert.load_state(state)
        state.write_text("[1]", encoding="utf-8")
        with self.assertRaises(usage_alert.LedgerError):
            usage_alert.load_state(state)


class BackupTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_load_key_errors(self):
        with mock.patch.dict(os.environ, {"OPS_BACKUP_KEY": "",
                                          "OPS_BACKUP_KEY_FILE":
                                              str(self.root / "nope")}):
            with self.assertRaises(backup.BackupError):
                backup.load_key()
        with mock.patch.dict(os.environ, {"OPS_BACKUP_KEY": "!!!",
                                          "OPS_BACKUP_KEY_FILE": ""}):
            with self.assertRaises(backup.BackupError):
                backup.load_key()
        short = base64.b64encode(b"short").decode()
        with mock.patch.dict(os.environ, {"OPS_BACKUP_KEY": short,
                                          "OPS_BACKUP_KEY_FILE": ""}):
            with self.assertRaises(backup.BackupError):
                backup.load_key()
        key_file = self.root / "key.txt"
        key_file.write_text(base64.b64encode(b"k" * 32).decode(),
                            encoding="utf-8")
        with mock.patch.dict(os.environ, {"OPS_BACKUP_KEY": "",
                                          "OPS_BACKUP_KEY_FILE":
                                              str(key_file)}):
            self.assertEqual(backup.load_key(), b"k" * 32)

    def test_collect_skips_secrets_and_missing(self):
        source = self.root / "src"
        (source / "sub").mkdir(parents=True)
        (source / "keep.txt").write_text("x", encoding="utf-8")
        (source / ".env").write_text("SECRET=1", encoding="utf-8")
        (source / "sub" / "keep2.txt").write_text("y", encoding="utf-8")
        found = backup.collect([("src", source),
                                ("gone", self.root / "missing")])
        self.assertEqual([name for name, _ in found],
                         ["src/keep.txt", "src/sub/keep2.txt"])

    def test_build_tar_sqlite_and_wal(self):
        db = self.root / "data.sqlite3"
        conn = sqlite3.connect(str(db))
        conn.execute("CREATE TABLE t (x INTEGER)")
        conn.execute("INSERT INTO t VALUES (1)")
        conn.commit()
        conn.close()
        wal = self.root / "data.sqlite3-wal"
        wal.write_bytes(b"torn")
        plain = self.root / "note.txt"
        plain.write_text("hi", encoding="utf-8")
        blob = backup.build_tar([("data.sqlite3", db),
                                 ("data.sqlite3-wal", wal),
                                 ("note.txt", plain)])
        self.assertTrue(blob)

    def test_decrypt_archive_errors(self):
        with self.assertRaises(backup.BackupError):
            backup.decrypt_archive(b"not-a-header", b"k" * 32)
        bad_magic = json.dumps(
            {"magic": "nope", "version": 1}).encode() + b"\ncipher"
        with self.assertRaises(backup.BackupError):
            backup.decrypt_archive(bad_magic, b"k" * 32)


class HealthCheckTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_check_ledger_states(self):
        self.assertEqual(
            health_check.check_ledger(self.root)["status"],
            health_check.OK)
        (self.root / "usage-ledger.json").write_text(
            "[1]", encoding="utf-8")
        self.assertEqual(
            health_check.check_ledger(self.root)["status"],
            health_check.CRITICAL)
        (self.root / "usage-ledger.json").write_text(
            "{}", encoding="utf-8")
        self.assertEqual(
            health_check.check_ledger(self.root)["status"],
            health_check.OK)

    def test_check_dir_backup_disk(self):
        self.assertEqual(
            health_check.check_dir("x", self.root)["status"],
            health_check.OK)
        self.assertEqual(
            health_check.check_dir("x", self.root / "no")["status"],
            health_check.WARN)
        self.assertEqual(
            health_check.check_backup(self.root, 24, True)["status"],
            health_check.CRITICAL)
        self.assertEqual(
            health_check.check_backup(self.root, 24, False)["status"],
            health_check.WARN)
        (self.root / "ai-twin-backup-1.enc").write_bytes(b"x")
        self.assertEqual(
            health_check.check_backup(self.root, 24, True)["status"],
            health_check.OK)
        disk = health_check.check_disk(self.root / "a" / "b", 5, 1)
        self.assertEqual(disk["name"], "disk-free")


if __name__ == "__main__":
    unittest.main()
