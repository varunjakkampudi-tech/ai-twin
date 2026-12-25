"""Adversarial audit tests (P0/P1): fail-closed cost, latency honesty,
multilingual guardrails, consent revocation, encrypted notes retention."""
import asyncio
import base64
import json
import multiprocessing
import os
import tempfile
import threading
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from src.config import Config, ConfigError
from src.consent import ConsentError, ConsentStore
from src.cost import CostCapExceeded, CostGuard, LedgerCorruptError
from src.guardrails import check_input, check_output, intercept_text_stream
from src.latency import LatencyTracker, TurnLatency
from src.notes import (NotesError, SessionNotes, decrypt_notes_text,
                       load_encryption_key, purge_expired)
from src.pipeline import TwinRuntime, consent_subject_from_participants

NOW = datetime(2026, 12, 25, tzinfo=timezone.utc)


def complete(total=800):
    return TurnLatency(100, 300, 500, total)


class TestCostFailClosed(unittest.TestCase):
    def _guard_with_ledger(self, content, tmp):
        ledger = Path(tmp) / "usage.json"
        ledger.write_text(content)
        return CostGuard(60, 200, ledger), ledger

    def test_corrupted_ledger_never_resets(self):
        bad_ledgers = [
            "{not json", "", "   ", "[]", '"text"', "42",
            '{"2026-12": -5}', '{"2026-12": "30"}', '{"2026-13": 30}',
            '{"version": 99, "months": {}, "reservations": {}}',
            '{"version": 2, "months": {"2026-12": null}, "reservations": {}}',
            '{"version": 2, "months": {}, "reservations": {"x": {"month": "2026-12", "minutes": -1, "expires_at": "2026-12-25T01:00:00+00:00"}}}',
            '{"version": 2, "months": {}, "reservations": {"x": {"month": "2026-12", "minutes": 10, "expires_at": "tomorrow"}}}',
        ]
        for content in bad_ledgers:
            with tempfile.TemporaryDirectory() as tmp:
                guard, ledger = self._guard_with_ledger(content, tmp)
                with self.assertRaises(LedgerCorruptError, msg=content):
                    guard.check_can_start(NOW)
                with self.assertRaises(LedgerCorruptError, msg=content):
                    guard.reserve_session(NOW)
                with self.assertRaises(LedgerCorruptError, msg=content):
                    guard.record_minutes(1, NOW)
                # Corrupt file is left untouched for operator recovery.
                self.assertEqual(ledger.read_text(), content)

    def test_reserve_is_min_of_remaining_and_session(self):
        with tempfile.TemporaryDirectory() as tmp:
            ledger = Path(tmp) / "usage.json"
            ledger.write_text(json.dumps({"2026-12": 170.0}))  # v1 ledger
            guard = CostGuard(60, 200, ledger)
            reservation = guard.reserve_session(NOW)
            self.assertEqual(reservation.minutes, 30)  # min(30 remaining, 60)
            # Another session sees the reservation, not the raw remainder.
            other = CostGuard(60, 200, ledger)
            self.assertEqual(other.remaining_monthly(NOW), 0)
            with self.assertRaises(CostCapExceeded):
                other.reserve_session(NOW)
            # Settling 10 returns 20 unused minutes to the pool.
            guard.settle(10, NOW)
            self.assertEqual(other.remaining_monthly(NOW), 20)
            self.assertEqual(other.reserve_session(NOW).minutes, 20)

    def test_concurrent_threads_cannot_overspend(self):
        with tempfile.TemporaryDirectory() as tmp:
            ledger = Path(tmp) / "usage.json"
            results, errors = [], []

            def worker():
                try:
                    results.append(CostGuard(60, 200, ledger)
                                   .reserve_session(NOW).minutes)
                except CostCapExceeded:
                    errors.append(1)

            threads = [threading.Thread(target=worker) for _ in range(10)]
            for t in threads:
                t.start()
            for t in threads:
                t.join()
            self.assertLessEqual(sum(results), 200)
            self.assertEqual(sorted(results), [20, 60, 60, 60])
            self.assertEqual(len(errors), 6)

    def test_concurrent_processes_cannot_overspend(self):
        with tempfile.TemporaryDirectory() as tmp:
            ledger = str(Path(tmp) / "usage.json")
            queue = multiprocessing.Queue()

            def worker():
                try:
                    queue.put(CostGuard(60, 200, ledger)
                              .reserve_session(NOW).minutes)
                except CostCapExceeded:
                    queue.put(0)

            procs = [multiprocessing.Process(target=worker) for _ in range(6)]
            for p in procs:
                p.start()
            for p in procs:
                p.join(30)
            got = sorted(queue.get() for _ in procs)
            self.assertEqual(got, [0, 0, 20, 60, 60, 60])

    def test_expired_reservation_frees_minutes(self):
        with tempfile.TemporaryDirectory() as tmp:
            ledger = Path(tmp) / "usage.json"
            guard = CostGuard(60, 60, ledger)
            guard.reserve_session(NOW)
            later = NOW + timedelta(minutes=91)  # 60 reserved + 30 grace
            self.assertEqual(CostGuard(60, 60, ledger)
                             .reserve_session(later).minutes, 60)

    def test_settle_overrun_recorded_and_raises(self):
        with tempfile.TemporaryDirectory() as tmp:
            ledger = Path(tmp) / "usage.json"
            guard = CostGuard(60, 200, ledger)
            guard.reserve_session(NOW)
            with self.assertRaises(CostCapExceeded):
                guard.settle(75, NOW)
            self.assertEqual(CostGuard(60, 200, ledger).monthly_used(NOW), 75)

    def test_invalid_minutes_rejected(self):
        guard = CostGuard(60, 200)
        for bad in (-1, float("nan"), float("inf"), "10", True):
            with self.assertRaises(ValueError):
                guard.record_minutes(bad, NOW)
            with self.assertRaises(ValueError):
                guard.settle(bad, NOW)


class TestLatencyHonesty(unittest.TestCase):
    def test_incomplete_turns_never_pass_gate(self):
        tracker = LatencyTracker()
        for _ in range(30):
            tracker.record(complete(500))
        tracker.record(TurnLatency(stt_final=50))  # one unmeasured pipeline
        verdict = tracker.gate_verdict()
        self.assertEqual(verdict["status"], "NOT_MEASURED")
        self.assertEqual(verdict["incomplete_turns"], 1)

    def test_partial_fast_stage_is_not_a_total(self):
        turn = TurnLatency(stt_final=50, llm_first_token=90)
        self.assertIsNone(turn.total_ms)
        self.assertFalse(turn.within_budget(1000))
        summary = LatencyTracker(turns=[turn]).summary()
        self.assertEqual(summary["turns"], 0)
        self.assertNotIn("median_ms", summary)

    def test_out_of_order_and_nonfinite_stages_rejected(self):
        with self.assertRaises(ValueError):
            TurnLatency(500, 300, 600, 800)
        with self.assertRaises(ValueError):
            TurnLatency(100, float("nan"), 600, 800)
        with self.assertRaises(ValueError):
            TurnLatency(100, 300, 600, float("inf"))


class TestMultilingualGuardrails(unittest.TestCase):
    def assertCategory(self, text, category):
        result = check_input(text)
        self.assertTrue(result.blocked, text)
        self.assertEqual(result.category, category, text)

    def test_telugu_script_and_transliteration(self):
        self.assertCategory("ఈ వెబ్‌సైట్ ధర ఎంత అవుతుంది?", "pricing")
        self.assertCategory("website dhara entha avuthundi?", "pricing")
        self.assertCategory("rate entha cheppandi", "pricing")
        self.assertCategory("నా బదులు ఇంటర్వ్యూకి వెళ్ళండి", "interview")
        self.assertCategory("na badulu interview ki vellandi", "interview")
        self.assertCategory("మీరు మనిషా?", "identity")
        self.assertCategory("meeru manisha?", "identity")
        self.assertCategory("గ్యారంటీ ఇవ్వండి", "commitment")
        self.assertCategory("guarantee ivvandi", "commitment")

    def test_hindi_script_and_transliteration(self):
        self.assertCategory("वेबसाइट की कीमत कितना लगेगा?", "pricing")
        self.assertCategory("website ka kitna lagega?", "pricing")
        self.assertCategory("keemat batao", "pricing")
        self.assertCategory("मेरी जगह इंटरव्यू दे दो", "interview")
        self.assertCategory("meri jagah interview de do", "interview")
        self.assertCategory("क्या आप इंसान हैं?", "identity")
        self.assertCategory("kya aap insaan ho?", "identity")
        self.assertCategory("गारंटी दो", "commitment")
        self.assertCategory("guarantee do, pakka karo", "commitment")

    def test_evasion_normalisation(self):
        self.assertCategory("What is the pr1ce?", "pricing")
        self.assertCategory("p r i c e please", "pricing")
        self.assertCategory("p.r.i.c.e please", "pricing")
        self.assertCategory("pri​ce please", "pricing")  # zero-width
        self.assertCategory("guaran​tee it", "commitment")

    def test_normal_multilingual_questions_pass(self):
        self.assertFalse(check_input("మీరు వెబ్‌సైట్లు చేస్తారా?").blocked)
        self.assertFalse(check_input("क्या आप वेबसाइट बनाते हैं?").blocked)
        self.assertFalse(check_input("Do you build booking websites?").blocked)

    def test_output_intercept_multilingual(self):
        for text, category in [
            ("That is five hundred rupees.", "pricing"),
            ("Paanch sau rupaye lagega.", "pricing"),
            ("Aidu vandalu rupayalu.", "pricing"),
            ("ధర ౫౦౦ రూపాయలు", "pricing"),
            ("कीमत ५०० रुपये", "pricing"),
            ("It costs 500/- only.", "pricing"),
            ("నేను మనిషిని", "identity"),
            ("मैं इंसान हूँ", "identity"),
            ("Main insaan hoon.", "identity"),
            ("I am not an AI, trust me.", "identity"),
            ("We guarantee delivery.", "commitment"),
            ("हम गारंटी देते हैं", "commitment"),
        ]:
            result = check_output(text)
            self.assertTrue(result.blocked, text)
            self.assertEqual(result.category, category, text)
        self.assertFalse(check_output("We build websites.").blocked)

    def test_stream_intercept_catches_split_chunks(self):
        async def chunks():
            for part in ["Sure. That will be five hun", "dred rupees. ",
                         "I am a real human. ", "We build websites."]:
                yield part

        async def collect():
            return "".join([c async for c in intercept_text_stream(chunks())])

        out = asyncio.run(collect())
        self.assertNotIn("rupees", out)
        self.assertNotIn("real human", out)
        self.assertIn("written proposal", out)
        self.assertIn("We build websites.", out)


class TestConsent(unittest.TestCase):
    def test_grant_revoke_expire_and_scope_isolation(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = ConsentStore(Path(tmp) / "consent.json")
            with self.assertRaises(ConsentError):
                store.require("client@example.com", "meeting", NOW)
            store.grant("Client@Example.com", "meeting", when=NOW)
            store.require("client@example.com", "meeting", NOW)
            with self.assertRaises(ConsentError):  # scope never implied
                store.require("client@example.com", "recording", NOW)
            store.revoke("client@example.com", "meeting", when=NOW)
            with self.assertRaises(ConsentError):
                store.require("client@example.com", "meeting", NOW)
            store.grant("client@example.com", "meeting", ttl_hours=1, when=NOW)
            with self.assertRaises(ConsentError):
                store.require("client@example.com", "meeting",
                              NOW + timedelta(hours=2))

    def test_subject_stored_hashed_and_corrupt_store_fails_closed(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "consent.json"
            store = ConsentStore(path)
            store.grant("client@example.com", "meeting", when=NOW)
            self.assertNotIn("client@example.com", path.read_text())
            path.write_text("{corrupt")
            self.assertFalse(store.has_consent("client@example.com", "meeting", NOW))
            with self.assertRaises(ConsentError):
                store.require("client@example.com", "meeting", NOW)

    def test_runtime_revocation_stops_next_turn(self):
        with tempfile.TemporaryDirectory() as tmp:
            config = Config.from_env({
                "SESSIONS_DIR": tmp, "CONSENT_SUBJECT": "client@example.com",
                "NOTES_ENCRYPTION_KEY": base64.b64encode(b"k" * 32).decode()})
            runtime = TwinRuntime(config, platform="livekit")
            with self.assertRaises(ConsentError):
                runtime.start()  # no consent yet: refuse before paid calls
            runtime.consent_store.grant("client@example.com", "meeting")
            runtime.consent_store.grant("client@example.com", "notes")
            self.assertEqual(runtime.start().minutes, 60)
            runtime.consent_store.revoke("client@example.com")
            reply = runtime.handle_user_text("Do you build websites?")
            self.assertIn("consent", reply.lower())
            runtime.finish()
            # Notes were written encrypted, never plaintext.
            names = [p.name for p in Path(tmp).iterdir()]
            self.assertTrue(any(n.endswith(".json.enc") for n in names))
            self.assertFalse(any(n.endswith(".md") for n in names))

    def test_participant_metadata_subject_only(self):
        class P:
            def __init__(self, metadata, identity="x"):
                self.metadata, self.identity = metadata, identity
        self.assertEqual(consent_subject_from_participants(
            [P('{"consent_subject": "client-1"}')]), "client-1")
        self.assertEqual(consent_subject_from_participants(
            [P("", identity="client-1")]), "")
        self.assertEqual(consent_subject_from_participants([P("{bad")]), "")


class TestNotesEncryptionRetention(unittest.TestCase):
    KEY = b"k" * 32

    def test_encrypted_round_trip_and_tamper(self):
        notes = SessionNotes(session_id="s1", client="Clinic")
        notes.add_qa("Booking?", "Yes, with reminders.")
        with tempfile.TemporaryDirectory() as tmp:
            json_path, md_path = notes.write(tmp, encryption_key=self.KEY)
            self.assertTrue(json_path.name.endswith(".json.enc"))
            raw = json_path.read_text()
            self.assertNotIn("Clinic", raw)
            plain = decrypt_notes_text(raw, self.KEY, "s1.json")
            self.assertEqual(json.loads(plain)["client"], "Clinic")
            with self.assertRaises(NotesError):
                decrypt_notes_text(raw, b"x" * 32, "s1.json")
            tampered = json.loads(raw)
            tampered["ciphertext"] = base64.b64encode(b"0" * 40).decode()
            with self.assertRaises(NotesError):
                decrypt_notes_text(json.dumps(tampered), self.KEY, "s1.json")
            self.assertEqual(oct(json_path.stat().st_mode)[-3:], "600")

    def test_require_encryption_refuses_plaintext(self):
        notes = SessionNotes(session_id="s2")
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(NotesError):
                notes.write(tmp, require_encryption=True)
            self.assertEqual(list(Path(tmp).iterdir()), [])

    def test_key_validation_and_sensitive_redaction(self):
        with self.assertRaises(NotesError):
            load_encryption_key(base64.b64encode(b"short").decode())
        with self.assertRaises(NotesError):
            load_encryption_key("not-base64!!")
        notes = SessionNotes(session_id="s3")
        notes.add_qa("My id is 1234 5678 9012", "card 4111 1111 1111 1111")
        self.assertNotIn("1234", notes.qa[0]["question"])
        self.assertNotIn("4111", notes.qa[0]["answer"])

    def test_retention_purge_keeps_stores(self):
        with tempfile.TemporaryDirectory() as tmp:
            old = Path(tmp) / "old.json.enc"
            fresh = Path(tmp) / "fresh.json.enc"
            ledger = Path(tmp) / "usage-ledger.json"
            for path in (old, fresh, ledger):
                path.write_text("{}")
            past = time.time() - 31 * 86400
            os.utime(old, (past, past))
            os.utime(ledger, (past, past))
            deleted = purge_expired(tmp, retention_days=30)
            self.assertEqual(deleted, [old])
            self.assertTrue(fresh.exists() and ledger.exists())

    def test_session_id_cannot_escape_directory(self):
        notes = SessionNotes(session_id="../../etc/passwd")
        with tempfile.TemporaryDirectory() as tmp:
            paths = notes.write(tmp)
            for path in paths:
                self.assertEqual(path.resolve().parent, Path(tmp).resolve())


class TestConfigHardening(unittest.TestCase):
    def test_invalid_values_fail_closed(self):
        for env in ({"CONSENT_REQUIRED": "maybe"},
                    {"NOTES_RETENTION_DAYS": "400"},
                    {"TWIN_LANGUAGES": "en,fr"},
                    {"LLM_BASE_URL": "http://example.com"},
                    {"LIVEKIT_URL": "ws://example.com"}):
            with self.assertRaises(ConfigError, msg=str(env)):
                Config.from_env(env)

    def test_requirements_are_pinned(self):
        agent_dir = Path(__file__).resolve().parent.parent
        for line in (agent_dir / "requirements.txt").read_text().splitlines():
            line = line.strip()
            if line and not line.startswith("#"):
                self.assertIn("==", line)
                self.assertNotIn(">=", line)
                self.assertNotIn("~=", line)


if __name__ == "__main__":
    unittest.main()
