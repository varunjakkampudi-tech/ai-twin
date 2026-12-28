"""Regression coverage for retention after extracting the encrypted store."""
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from backend.store import EncryptedStore, LIVE_SESSION_STATUSES


class RetentionRegressionTests(unittest.TestCase):
    def test_old_live_sessions_preserved_and_terminal_session_deleted(self):
        now = datetime.now(timezone.utc)
        old = (now - timedelta(days=30)).isoformat()
        with tempfile.TemporaryDirectory() as directory:
            store = EncryptedStore(Path(directory), b"x" * 32)
            live = [store.put("owner", "sessions",
                              {"status": status, "created_at": old,
                               "disclosure_given": True})
                    for status in LIVE_SESSION_STATUSES]
            ended = store.put("owner", "sessions",
                              {"status": "completed", "created_at": old})
            result = store.cleanup_expired("owner", 7, now)
            self.assertEqual(result["deleted"]["sessions"], 1)
            for record in live:
                self.assertIsNotNone(store.get("owner", "sessions", record["id"]))
            self.assertIsNone(store.get("owner", "sessions", ended["id"]))
