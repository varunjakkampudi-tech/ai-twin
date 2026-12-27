"""Dry-run/offline tests for ops/ scripts. No provider or network calls:
the only HTTP used is a loopback server started by the test itself.

Run: agent/.venv/bin/python -m unittest discover -s ops/tests -v
(backup tests skip cleanly if cryptography is unavailable.)
"""
from __future__ import annotations

import base64
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

OPS_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(OPS_DIR))

try:
    import cryptography  # noqa: F401
    HAS_CRYPTO = True
except ImportError:
    HAS_CRYPTO = False

TEST_KEY = base64.b64encode(b"k" * 32).decode()


def run_script(name, *argv, env_extra=None):
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("OPS_", "NOTES_", "BACKEND_", "MAX_"))}
    env.update(env_extra or {})
    return subprocess.run(
        [sys.executable, str(OPS_DIR / name), *argv],
        capture_output=True, text=True, env=env, timeout=60)


def write(path: Path, content: str, age_days: float = 0) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    if age_days:
        old = time.time() - age_days * 86400
        os.utime(path, (old, old))
    return path


class RetentionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.sessions = root / "sessions"
        self.backend = root / "backend-data"
        write(self.sessions / "old.json.enc", "cipher", age_days=40)
        write(self.sessions / "fresh.json.enc", "cipher", age_days=1)
        write(self.sessions / "usage-ledger.json", "{}", age_days=90)
        write(self.sessions / "consent.json", "{}", age_days=90)
        write(self.sessions / "notes.txt", "keep", age_days=90)
        old_created = (datetime.now(timezone.utc)
                       - timedelta(days=40)).isoformat()
        fresh_created = datetime.now(timezone.utc).isoformat()
        write(self.backend / "ownerhash" / "notes" / "a.json.enc",
              json.dumps({"created_at": old_created}))
        write(self.backend / "ownerhash" / "notes" / "b.json.enc",
              json.dumps({"created_at": fresh_created}))
        write(self.backend / "ownerhash" / "notes" / "c.json.enc", "not json")

    def tearDown(self):
        self.tmp.cleanup()

    def args(self, *extra):
        return ("--sessions-dir", str(self.sessions),
                "--backend-data-dir", str(self.backend),
                "--retention-days", "30", *extra)

    def test_dry_run_deletes_nothing(self):
        proc = run_script("retention_cleanup.py", *self.args("--dry-run", "--json"))
        self.assertEqual(proc.returncode, 0, proc.stderr)
        result = json.loads(proc.stdout)
        self.assertEqual(result["expired_sessions"], 1)
        self.assertEqual(result["expired_backend"], 1)
        self.assertEqual(result["undatable_backend"], 1)
        self.assertTrue((self.sessions / "old.json.enc").exists())

    def test_real_run_deletes_only_expired(self):
        env = {"OPS_STATE_DIR": str(Path(self.tmp.name) / "state")}
        proc = run_script("retention_cleanup.py", *self.args("--json"),
                          env_extra=env)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertFalse((self.sessions / "old.json.enc").exists())
        self.assertTrue((self.sessions / "fresh.json.enc").exists())
        self.assertTrue((self.sessions / "usage-ledger.json").exists())
        self.assertTrue((self.sessions / "consent.json").exists())
        self.assertTrue((self.sessions / "notes.txt").exists())
        notes = self.backend / "ownerhash" / "notes"
        self.assertFalse((notes / "a.json.enc").exists())
        self.assertTrue((notes / "b.json.enc").exists())
        self.assertTrue((notes / "c.json.enc").exists())  # undatable kept

    def test_bad_retention_days_refused(self):
        proc = run_script("retention_cleanup.py", *self.args(),
                          )
        self.assertEqual(proc.returncode, 0)  # baseline ok
        proc = run_script("retention_cleanup.py",
                          "--sessions-dir", str(self.sessions),
                          "--retention-days", "0")
        self.assertEqual(proc.returncode, 2)


@unittest.skipUnless(HAS_CRYPTO, "cryptography not installed")
class BackupTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.sessions = root / "sessions"
        self.backend = root / "backend-data"
        self.backups = root / "backups"
        self.state = root / "state"
        write(self.sessions / "s1.json.enc", "encrypted-note")
        write(self.sessions / "usage-ledger.json", '{"version": 2}')
        write(self.sessions / ".env", "SECRET=never-archive")
        write(self.backend / "ownerhash" / "notes" / "a.json.enc", "record")
        self.env = {"OPS_BACKUP_KEY": TEST_KEY, "OPS_STATE_DIR": str(self.state)}

    def tearDown(self):
        self.tmp.cleanup()

    def args(self, command, *extra):
        return (command, "--sessions-dir", str(self.sessions),
                "--backend-data-dir", str(self.backend),
                "--backup-dir", str(self.backups), *extra)

    def test_dry_run_needs_no_key_and_writes_nothing(self):
        proc = run_script("backup.py", *self.args("create", "--dry-run", "--json"))
        self.assertEqual(proc.returncode, 0, proc.stderr)
        result = json.loads(proc.stdout)
        self.assertEqual(result["files"], 3)  # .env excluded
        self.assertFalse(self.backups.exists())

    def test_create_verify_restore_roundtrip(self):
        proc = run_script("backup.py", *self.args("create", "--json"),
                          env_extra=self.env)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        archives = list(self.backups.glob("ai-twin-backup-*.enc"))
        self.assertEqual(len(archives), 1)
        self.assertNotIn(b"encrypted-note", archives[0].read_bytes())
        proc = run_script("backup.py", *self.args("verify", "--json"),
                          env_extra=self.env)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertTrue(json.loads(proc.stdout)["ok"])
        target = Path(self.tmp.name) / "restore"
        proc = run_script("backup.py",
                          *self.args("restore", "--target", str(target), "--json"),
                          env_extra=self.env)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(
            (target / "sessions" / "s1.json.enc").read_text(), "encrypted-note")
        self.assertFalse((target / "sessions" / ".env").exists())
        # Non-empty target refused without --force.
        proc = run_script("backup.py",
                          *self.args("restore", "--target", str(target)),
                          env_extra=self.env)
        self.assertEqual(proc.returncode, 2)

    def test_no_key_refuses_and_wrong_key_fails_verify(self):
        proc = run_script("backup.py", *self.args("create"),
                          env_extra={"OPS_STATE_DIR": str(self.state)})
        self.assertEqual(proc.returncode, 2)
        self.assertFalse(list(self.backups.glob("*.enc"))
                         if self.backups.exists() else False)
        run_script("backup.py", *self.args("create"), env_extra=self.env)
        wrong = {"OPS_BACKUP_KEY": base64.b64encode(b"x" * 32).decode(),
                 "OPS_STATE_DIR": str(self.state)}
        proc = run_script("backup.py", *self.args("verify"), env_extra=wrong)
        self.assertEqual(proc.returncode, 2)

    def test_rotation_keeps_newest(self):
        self.backups.mkdir(parents=True)
        for i in range(5):
            write(self.backups / f"ai-twin-backup-2026010{i}T000000Z.enc", "old")
        proc = run_script("backup.py", *self.args("create", "--keep", "3", "--json"),
                          env_extra=self.env)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(len(list(self.backups.glob("*.enc"))), 3)


class HealthTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.sessions = root / "sessions"
        self.backend = root / "backend-data"
        self.backups = root / "backups"
        self.sessions.mkdir(parents=True)
        self.backend.mkdir(parents=True)
        self.backups.mkdir(parents=True)
        write(self.backups / "ai-twin-backup-20261228T000000Z.enc", "x")
        self.env = {"OPS_STATE_DIR": str(root / "state")}

    def tearDown(self):
        self.tmp.cleanup()

    def args(self, *extra):
        return ("--sessions-dir", str(self.sessions),
                "--backend-data-dir", str(self.backend),
                "--backup-dir", str(self.backups), *extra)

    def test_offline_ok(self):
        proc = run_script("health_check.py",
                          *self.args("--no-http", "--dry-run", "--json"),
                          env_extra=self.env)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertEqual(json.loads(proc.stdout)["status"], "ok")

    def test_corrupt_ledger_is_critical(self):
        write(self.sessions / "usage-ledger.json", "not json")
        proc = run_script("health_check.py",
                          *self.args("--no-http", "--dry-run", "--json"),
                          env_extra=self.env)
        self.assertEqual(proc.returncode, 2)
        checks = {c["name"]: c["status"]
                  for c in json.loads(proc.stdout)["checks"]}
        self.assertEqual(checks["usage-ledger"], "critical")

    def test_loopback_health_endpoint(self):
        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                body = b'{"status": "ok"}'
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *a):
                pass

        server = HTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            url = f"http://127.0.0.1:{server.server_address[1]}/health"
            proc = run_script("health_check.py",
                              *self.args("--health-url", url,
                                         "--dry-run", "--json"),
                              env_extra=self.env)
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        finally:
            server.shutdown()

    def test_unreachable_backend_is_critical(self):
        proc = run_script("health_check.py",
                          *self.args("--health-url", "http://127.0.0.1:1/health",
                                     "--timeout", "1", "--dry-run", "--json"),
                          env_extra=self.env)
        self.assertEqual(proc.returncode, 2)


class UsageAlertTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.sessions = root / "sessions"
        self.state = root / "state" / "usage-alert-state.json"
        self.month = datetime.now(timezone.utc).strftime("%Y-%m")
        self.env = {"OPS_STATE_DIR": str(root / "state")}

    def tearDown(self):
        self.tmp.cleanup()

    def write_ledger(self, used, reserved=0):
        ledger = {"version": 2, "months": {self.month: used},
                  "reservations": {}}
        if reserved:
            expires = (datetime.now(timezone.utc)
                       + timedelta(hours=1)).isoformat()
            ledger["reservations"]["r1"] = {
                "month": self.month, "minutes": reserved,
                "expires_at": expires, "checkpoint_minutes": 0}
        write(self.sessions / "usage-ledger.json", json.dumps(ledger))

    def args(self, *extra):
        return ("--sessions-dir", str(self.sessions),
                "--state-file", str(self.state),
                "--monthly-minutes", "200", *extra)

    def test_below_threshold_no_alert(self):
        self.write_ledger(50)
        proc = run_script("usage_alert.py", *self.args("--dry-run", "--json"),
                          env_extra=self.env)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(json.loads(proc.stdout)["new_alerts"], [])

    def test_crossing_alerts_once_then_dedupes(self):
        self.write_ledger(160, reserved=25)  # 185/200 = 92.5%
        proc = run_script("usage_alert.py", *self.args("--json"),
                          env_extra=self.env)
        self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
        thresholds = [a["threshold"]
                      for a in json.loads(proc.stdout)["new_alerts"]]
        self.assertEqual(thresholds, [50.0, 75.0, 90.0])
        proc = run_script("usage_alert.py", *self.args("--json"),
                          env_extra=self.env)
        self.assertEqual(proc.returncode, 0)
        self.assertEqual(json.loads(proc.stdout)["new_alerts"], [])

    def test_dry_run_writes_no_state(self):
        self.write_ledger(200)
        proc = run_script("usage_alert.py", *self.args("--dry-run", "--json"),
                          env_extra=self.env)
        self.assertEqual(proc.returncode, 1)
        self.assertFalse(self.state.exists())

    def test_credits_estimate_threshold(self):
        self.write_ledger(0)
        proc = run_script("usage_alert.py",
                          *self.args("--credits-used", "80000",
                                     "--credit-budget", "100000",
                                     "--dry-run", "--json"),
                          env_extra=self.env)
        self.assertEqual(proc.returncode, 1)
        alerts = json.loads(proc.stdout)["new_alerts"]
        self.assertEqual({a["metric"] for a in alerts}, {"credits-estimate"})

    def test_corrupt_ledger_is_critical_not_zero(self):
        write(self.sessions / "usage-ledger.json", "{broken")
        proc = run_script("usage_alert.py", *self.args("--dry-run"),
                          env_extra=self.env)
        self.assertEqual(proc.returncode, 2)


class SystemdUnitTests(unittest.TestCase):
    def test_units_exist_and_reference_scripts(self):
        systemd = OPS_DIR / "systemd"
        expected = {
            "ai-twin-retention": "retention_cleanup.py",
            "ai-twin-backup": "backup.py",
            "ai-twin-health": "health_check.py",
            "ai-twin-usage-alert": "usage_alert.py",
        }
        for unit, script in expected.items():
            service = (systemd / f"{unit}.service").read_text()
            timer = (systemd / f"{unit}.timer").read_text()
            self.assertIn(script, service)
            self.assertIn("EnvironmentFile=/etc/ai-twin/ops.env", service)
            self.assertIn(f"Unit={unit}.service", timer)
            self.assertIn("WantedBy=timers.target", timer)


if __name__ == "__main__":
    unittest.main()
