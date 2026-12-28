"""Coverage-boost tests (CI ratchet): meeting modes under unittest
(the pytest-style module is not collected by unittest discovery),
store error paths, config validation and consent fail-closed paths."""
import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

from src import _store
from src.config import Config, ConfigError
from src.consent import ConsentError, ConsentStore, subject_hash
from src.meeting_modes import (
    MeetingMode, PreMeetingBrief, check_escalation, follow_up_draft,
    mode_allows_speech)


class MeetingModesTests(unittest.TestCase):
    def test_listen_mode_speech_rules(self):
        self.assertFalse(mode_allows_speech(MeetingMode.LISTEN))
        self.assertTrue(mode_allows_speech(
            MeetingMode.LISTEN, is_disclosure=True))
        self.assertTrue(mode_allows_speech(
            MeetingMode.LISTEN, is_escalation_notice=True))
        self.assertTrue(mode_allows_speech(MeetingMode.PARTICIPATE))
        self.assertTrue(mode_allows_speech(MeetingMode.PRESENT))

    def test_escalation_triggers_and_urgency(self):
        self.assertEqual(
            check_escalation("What is the price?").urgency, "normal")
        self.assertEqual(
            check_escalation("Can we sign the contract?").urgency, "high")
        self.assertEqual(
            check_escalation("Please connect me to a human").urgency,
            "high")
        self.assertIsNotNone(check_escalation("ధర ఎంత?"))
        self.assertIsNone(check_escalation("Tell me about services"))
        self.assertIsNone(check_escalation(""))
        self.assertIsNone(check_escalation(None))

    def test_brief_and_follow_up(self):
        brief = PreMeetingBrief(title="Discovery", attendees=["Client"],
                                approved_topics=["services"])
        text = brief.render()
        self.assertIn("AI representative", text)
        self.assertIn("pricing", text)
        draft = follow_up_draft(title="Discovery", requirements=["Site"],
                                next_steps=[], open_questions=["When?"])
        self.assertIn("Site", draft)
        self.assertIn("None captured", draft)


class StoreErrorPathTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "store.json"

    def tearDown(self):
        self.tmp.cleanup()

    def test_unreadable_store_fails_closed(self):
        self.path.write_text("{}", encoding="utf-8")
        with mock.patch.object(Path, "read_text",
                               side_effect=OSError("denied")):
            with self.assertRaises(_store.StoreCorruptError):
                _store.read_json(self.path)

    def test_chmod_failure_is_tolerated(self):
        real_chmod = _store.os.chmod

        def flaky_chmod(path, mode):
            if mode == 0o700:
                raise OSError("nope")
            return real_chmod(path, mode)

        with mock.patch.object(_store.os, "chmod",
                               side_effect=flaky_chmod):
            _store.atomic_write_json(self.path, {"a": 1})
            with _store.file_lock(self.path):
                pass
        self.assertEqual(_store.read_json(self.path), {"a": 1})

    def test_atomic_write_failure_cleans_temp_and_reraises(self):
        with mock.patch.object(_store.json, "dump",
                               side_effect=ValueError("bad data")):
            with self.assertRaises(ValueError):
                _store.atomic_write_json(self.path, {"a": object()})
        self.assertEqual(list(Path(self.tmp.name).glob("*.tmp")), [])
        self.assertFalse(self.path.exists())


class ConfigValidationTests(unittest.TestCase):
    def test_bad_agent_name_mode_and_template(self):
        with self.assertRaises(ConfigError):
            Config.from_env({"LIVEKIT_AGENT_NAME": "two words"})
        with self.assertRaises(ConfigError):
            Config.from_env({"MEETING_MODE": "shout"})
        with self.assertRaises(ConfigError):
            Config.from_env({"AGENCY_TEMPLATE": "crypto"})

    def test_direct_config_unknown_tts_and_bad_notes_key(self):
        cfg = Config(tts_provider="unknown-tts")
        self.assertIn("TTS_PROVIDER (cartesia|deepgram)",
                      cfg.missing_for_live())
        cfg = Config(notes_encryption_key="not-a-valid-key")
        with self.assertRaises(ConfigError):
            cfg.require_live()


class ConsentFailClosedTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "consent.json"
        self.store = ConsentStore(self.path)

    def tearDown(self):
        self.tmp.cleanup()

    def write(self, data):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(data), encoding="utf-8")
        self.store._cache_key = None
        self.store._cache_data = None

    def test_empty_subject_and_unknown_scopes(self):
        with self.assertRaises(ConsentError):
            subject_hash("  ")
        with self.assertRaises(ConsentError):
            self.store.grant("a@example.com", "everything")
        with self.assertRaises(ConsentError):
            self.store.revoke("a@example.com", "everything")
        with self.assertRaises(ConsentError):
            self.store.require("a@example.com", "everything")

    def test_naive_times_rejected(self):
        naive = datetime(2026, 12, 28, 12, 0)
        with self.assertRaises(ConsentError):
            self.store.grant("a@example.com", "meeting", when=naive)
        with self.assertRaises(ConsentError):
            self.store.revoke("a@example.com", "meeting", when=naive)

    def test_invalid_schema_and_records_refuse_consent(self):
        self.write({"version": 2, "records": []})
        with self.assertRaises(ConsentError):
            self.store.record_for("a@example.com", "meeting")
        self.assertFalse(self.store.has_consent("a@example.com", "meeting"))
        self.write({"version": 1, "records": [
            {"subject": "not-a-hash", "scope": "meeting",
             "granted_at": "2026-12-28T00:00:00+00:00",
             "expires_at": "2027-01-28T00:00:00+00:00"}]})
        with self.assertRaises(ConsentError):
            self.store.record_for("a@example.com", "meeting")

    def test_invalid_record_timestamps_refuse_consent(self):
        base = {"subject": subject_hash("a@example.com"),
                "scope": "meeting"}
        self.write({"version": 1, "records": [
            {**base, "granted_at": "not-a-time",
             "expires_at": "2027-01-28T00:00:00+00:00"}]})
        with self.assertRaises(ConsentError):
            self.store.record_for("a@example.com", "meeting")
        self.write({"version": 1, "records": [
            {**base, "granted_at": "2026-12-28T00:00:00",
             "expires_at": "2027-01-28T00:00:00+00:00"}]})
        with self.assertRaises(ConsentError):
            self.store.record_for("a@example.com", "meeting")

    def test_grant_has_consent_and_revoke(self):
        now = datetime(2026, 12, 28, tzinfo=timezone.utc)
        self.store.grant("a@example.com", "meeting", when=now)
        self.assertTrue(
            self.store.has_consent("a@example.com", "meeting", when=now))
        self.assertFalse(
            self.store.has_consent("b@example.com", "meeting", when=now))
        self.assertEqual(
            self.store.revoke("a@example.com", "meeting", when=now), 1)
        self.assertFalse(
            self.store.has_consent("a@example.com", "meeting", when=now))


if __name__ == "__main__":
    unittest.main()
