"""Audit #2 stream A: harness latency, per-participant consent, TTS
language safety, conditional provider config, reservation checkpoint/
reconcile, knowledge confidence/ambiguity, disclosure playback gate,
standalone retention cleanup, Deepgram Telugu hint."""
import asyncio
import base64
import json
import os
import sys
import tempfile
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

from src.config import Config, ConfigError
from src.consent import ConsentError, ConsentStore, verify_participants
from src.cost import CostCapExceeded, CostGuard
from src.knowledge import Entry, KnowledgeBase
from src.language import safe_tts_text, tts_supports_language
from src.notes import cleanup_retention
from src.pipeline import DisclosureError, TwinRuntime, guard_tts_text_stream

NOW = datetime(2026, 12, 27, tzinfo=timezone.utc)
KEY = base64.b64encode(b"k" * 32).decode()


def participant(identity, subject=None, kind=0):
    metadata = json.dumps({"consent_subject": subject}) if subject else ""
    return SimpleNamespace(identity=identity, metadata=metadata, kind=kind)


def runtime_in(tmp, subject="client-1", **env):
    config = Config.from_env({"SESSIONS_DIR": tmp,
                              "CONSENT_SUBJECT": subject,
                              "NOTES_ENCRYPTION_KEY": KEY, **env})
    return TwinRuntime(config, platform="livekit")


def grant_all(runtime, subject="client-1"):
    runtime.consent_store.grant(subject, "meeting")
    runtime.consent_store.grant(subject, "notes")


class TestHarnessLatency(unittest.TestCase):
    def test_first_energy_after_speech_end_synthetic_frames(self):
        import live_harness as harness
        # Reply starts 300ms after speech end, inside the 1s trailing
        # silence window; later frames must not move the timestamp.
        frames = [(9.0, 900), (10.0, 0), (10.2, 100), (10.3, 800),
                  (10.5, 900), (11.0, 900)]
        self.assertEqual(harness.first_energy_time(frames, 10.0), 10.3)
        self.assertIsNone(harness.first_energy_time(frames, 11.0))
        self.assertIsNone(harness.first_energy_time([(10.1, 350)], 10.0))

    def test_tracker_captures_concurrently_during_publish(self):
        import live_harness as harness
        listener = harness.Listener()
        # Frames recorded while publishing trailing silence (speech
        # ended at t=100, publish continues to t=101).
        for t, level in [(100.4, 700), (100.6, 800), (101.5, 900)]:
            listener.energy.record(t, level)
        self.assertEqual(listener.first_energy_after(100.0), 100.4)
        self.assertEqual(listener.last_energy, 101.5)  # not used as first

    def test_wait_response_uses_first_not_latest(self):
        import live_harness as harness
        listener = harness.Listener()
        t_end = time.monotonic() - 2.0
        listener.energy.record(t_end + 0.3, 800)
        listener.energy.record(t_end + 1.8, 900)
        latency, _pcm, t_first, _done = asyncio.run(
            harness.wait_response(listener, t_end, timeout=2, silence=0.1))
        self.assertAlmostEqual(latency, 300, delta=5)
        self.assertEqual(t_first, t_end + 0.3)


class TestPerParticipantConsent(unittest.TestCase):
    def test_every_participant_authenticated_not_first_match(self):
        with tempfile.TemporaryDirectory() as tmp:
            rt = runtime_in(tmp)
            grant_all(rt, "client-1")
            # First participant consented, second unknown: refuse.
            with self.assertRaises(ConsentError):
                rt.start(participants=[participant("a", "client-1"),
                                       participant("b")])
            # Second with unconsented subject: refuse.
            with self.assertRaises(ConsentError):
                rt.start(participants=[participant("a", "client-1"),
                                       participant("b", "stranger")])

    def test_all_consented_start_and_agent_exempt(self):
        with tempfile.TemporaryDirectory() as tmp:
            rt = runtime_in(tmp)
            grant_all(rt, "client-1")
            grant_all(rt, "client-2")
            reservation = rt.start(participants=[
                participant("a", "client-1"),
                participant("b", "client-2"),
                participant("simli-avatar-agent", kind=4)])  # avatar
            self.assertEqual(reservation.minutes, 60)
            rt.finish()

    def test_late_joiner_unknown_fails_closed(self):
        with tempfile.TemporaryDirectory() as tmp:
            rt = runtime_in(tmp)
            grant_all(rt, "client-1")
            rt.start(participants=[participant("a", "client-1")])
            with self.assertRaises(ConsentError):
                rt.verify_participant(participant("late"))  # no metadata
            with self.assertRaises(ConsentError):
                rt.verify_participant(participant("late2", "stranger"))
            # Config-subject fallback never covers a late joiner, even
            # though CONSENT_SUBJECT=client-1 is consented.
            grant_all(rt, "client-2")
            rt.verify_participant(participant("late3", "client-2"))
            # Roster poll catches an unconsented joiner too.
            with self.assertRaises(ConsentError):
                rt.check_live_limits(participants=[
                    participant("a", "client-1"), participant("x")])
            rt.finish()

    def test_config_fallback_only_single_initial_participant(self):
        with tempfile.TemporaryDirectory() as tmp:
            rt = runtime_in(tmp)
            grant_all(rt, "client-1")
            rt.start(participants=[participant("only")])  # covered
            with self.assertRaises(ConsentError):
                rt.verify_participant(participant("second"))
            rt.finish()
        with tempfile.TemporaryDirectory() as tmp:
            rt = runtime_in(tmp)
            grant_all(rt, "client-1")
            with self.assertRaises(ConsentError):  # two, one unknown
                rt.start(participants=[participant("a", "client-1"),
                                       participant("b")])

    def test_verify_participants_helper(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = ConsentStore(Path(tmp) / "consent.json")
            store.grant("client-1", "meeting")
            store.grant("client-1", "notes")
            verified = verify_participants(
                store, [participant("a", "client-1"),
                        participant("simli-avatar-agent", kind="agent")])
            self.assertEqual(verified, {"a": "client-1"})
            with self.assertRaises(ConsentError):
                verify_participants(store, [participant("b")])


class TestTtsLanguageSafety(unittest.TestCase):
    def test_capability_matrix(self):
        self.assertTrue(tts_supports_language("cartesia", "te"))
        self.assertTrue(tts_supports_language("cartesia", "hi"))
        self.assertTrue(tts_supports_language(
            "deepgram", "en", "aura-2-zeus-en"))
        self.assertFalse(tts_supports_language(
            "deepgram", "te", "aura-2-zeus-en"))
        self.assertFalse(tts_supports_language(
            "deepgram", "hi", "aura-2-zeus-en"))
        self.assertFalse(tts_supports_language("unknown", "en"))

    def test_safe_tts_text_never_garbles_script(self):
        for text, lang in [("సరే, తెలుగులో మాట్లాడతాను.", "te"),
                           ("ठीक है, हिंदी में बात करूँगा।", "hi")]:
            spoken, spoken_lang, substituted = safe_tts_text(
                text, lang, "deepgram", "aura-2-zeus-en")
            self.assertTrue(substituted)
            self.assertEqual(spoken_lang, "en")
            self.assertTrue(all(ord(c) < 0x0900 for c in spoken))
            spoken, _l, substituted = safe_tts_text(
                text, lang, "cartesia", "sonic-3")
            self.assertFalse(substituted)
            self.assertEqual(spoken, text)

    def test_runtime_aura_telugu_turn_gets_english_notice(self):
        rt = TwinRuntime(Config(consent_required=False,
                                tts_provider="deepgram"))
        reply = rt.handle_user_text("మీ కంపెనీ ఆదాయం ఎంత ఉంది?")
        self.assertIn("current voice", reply)
        self.assertTrue(all(ord(c) < 0x0900 for c in reply))
        self.assertEqual(rt.spoken_language(), "en")
        # Switch request to Telugu also answered safely in English.
        # Notice speaks once per session (Varun live test 2026-12-27);
        # later turns get a short English acknowledgement instead.
        ack = rt.handle_user_text("Please speak in Telugu.")
        self.assertNotIn("current voice", ack)
        self.assertTrue(all(ord(c) < 0x0900 for c in ack))

    def test_tts_stream_guard_substitutes_once(self):
        rt = TwinRuntime(Config(consent_required=False,
                                tts_provider="deepgram"))
        rt.reply_language = "te"

        async def chunks():
            yield "సరే. "
            yield "మీకు ఎలా సహాయం చేయగలను? "

        async def collect():
            return [c async for c in guard_tts_text_stream(chunks(), rt)]

        out = asyncio.run(collect())
        self.assertEqual(len(out), 1)
        self.assertIn("current voice", out[0])


class TestConditionalProviderConfig(unittest.TestCase):
    BASE = {"LIVEKIT_URL": "wss://example.livekit.cloud",
            "LIVEKIT_API_KEY": "x", "LIVEKIT_API_SECRET": "x",
            "SIMLI_API_KEY": "x", "SIMLI_FACE_ID": "x",
            "DEEPGRAM_API_KEY": "x", "LLM_API_KEY": "x",
            "NOTES_ENCRYPTION_KEY": KEY}

    def test_deepgram_tts_needs_no_cartesia_keys(self):
        cfg = Config.from_env({**self.BASE, "TTS_PROVIDER": "deepgram"})
        self.assertEqual(cfg.missing_for_live(), [])
        cfg.require_live()

    def test_cartesia_tts_needs_cartesia_keys(self):
        cfg = Config.from_env({**self.BASE, "TTS_PROVIDER": "cartesia"})
        self.assertIn("CARTESIA_API_KEY", cfg.missing_for_live())
        self.assertIn("CARTESIA_VOICE_ID", cfg.missing_for_live())
        cfg = Config.from_env({**self.BASE, "CARTESIA_API_KEY": "x",
                               "CARTESIA_VOICE_ID": "x"})
        self.assertEqual(cfg.missing_for_live(), [])

    def test_invalid_tts_provider_rejected(self):
        with self.assertRaises(ConfigError):
            Config.from_env({"TTS_PROVIDER": "espeak"})


class TestReservationCheckpoint(unittest.TestCase):
    def test_checkpoint_persists_and_reconcile_counts_after_crash(self):
        with tempfile.TemporaryDirectory() as tmp:
            ledger = Path(tmp) / "usage.json"
            guard = CostGuard(60, 200, ledger)
            guard.reserve_session(NOW)
            self.assertEqual(guard.checkpoint(12.5, NOW), 12.5)
            self.assertEqual(guard.checkpoint(5, NOW), 12.5)  # monotonic
            # Crash: process dies, reservation expires (60+30 grace).
            later = NOW + timedelta(minutes=91)
            fresh = CostGuard(60, 200, ledger)
            counted = fresh.reconcile_expired(later)
            self.assertEqual(len(counted), 1)
            self.assertEqual(counted[0]["minutes_counted"], 12.5)
            self.assertEqual(fresh.monthly_used(later), 12.5)
            self.assertEqual(fresh.remaining_monthly(later), 187.5)
            # Idempotent: second reconcile counts nothing again.
            self.assertEqual(fresh.reconcile_expired(later), [])
            self.assertEqual(fresh.monthly_used(later), 12.5)

    def test_expired_without_checkpoint_frees_minutes(self):
        with tempfile.TemporaryDirectory() as tmp:
            ledger = Path(tmp) / "usage.json"
            CostGuard(60, 60, ledger).reserve_session(NOW)
            later = NOW + timedelta(minutes=91)
            fresh = CostGuard(60, 60, ledger)
            self.assertEqual(fresh.reconcile_expired(later), [])
            self.assertEqual(fresh.reserve_session(later).minutes, 60)

    def test_settle_after_checkpoint_no_double_count(self):
        with tempfile.TemporaryDirectory() as tmp:
            ledger = Path(tmp) / "usage.json"
            guard = CostGuard(60, 200, ledger)
            guard.reserve_session(NOW)
            guard.checkpoint(10, NOW)
            guard.settle(14, NOW + timedelta(minutes=20))
            self.assertEqual(CostGuard(60, 200, ledger)
                             .monthly_used(NOW), 14)

    def test_checkpoint_without_reservation_fails_closed(self):
        with self.assertRaises(CostCapExceeded):
            CostGuard(60, 200).checkpoint(1, NOW)


class TestKnowledgeConfidence(unittest.TestCase):
    def test_unrelated_and_weak_match_unknown(self):
        kb = KnowledgeBase.load(
            Path(__file__).resolve().parent.parent / "knowledge.json")
        self.assertEqual(
            kb.assess("What is the weather in Paris tomorrow?").status,
            "unknown")
        # One strong token buried in an unrelated long question: weak.
        weak = kb.assess("What is the weather forecast for the website "
                         "launch party tomorrow in Paris with balloons?")
        self.assertEqual(weak.status, "unknown")
        self.assertLess(weak.confidence, 0.30)
        self.assertIsNone(kb.match(
            "What is the weather forecast for the website launch party "
            "tomorrow in Paris with balloons?"))

    def test_ambiguous_top2_close_defers(self):
        kb = KnowledgeBase([
            Entry("Do you build booking websites?", "Booking answer.",
                  "booking website appointments"),
            Entry("Do you build shopping websites?", "Shopping answer.",
                  "shopping website store"),
        ])
        result = kb.assess("Do you build websites?")
        self.assertEqual(result.status, "ambiguous")
        self.assertIsNone(kb.match("Do you build websites?"))
        clear = kb.assess("Do you build booking websites with "
                          "appointments?")
        self.assertEqual(clear.status, "match")
        self.assertGreaterEqual(clear.match.confidence, 0.30)

    def test_runtime_ambiguous_clarifies_not_guesses(self):
        rt = TwinRuntime(Config(consent_required=False))
        rt.kb = KnowledgeBase([
            Entry("Do you build booking websites?", "Booking answer.",
                  "booking website appointments"),
            Entry("Do you build shopping websites?", "Shopping answer.",
                  "shopping website store"),
        ])
        reply = rt.handle_user_text("Do you build websites?")
        self.assertIn("clarify", reply)
        self.assertTrue(rt.notes.follow_ups)


class FakeSpeechHandle:
    def __init__(self, interrupted=False, error=None):
        self.interrupted = interrupted
        self._error = error
        self.played = False

    async def wait_for_playout(self):
        await asyncio.sleep(0)
        self.played = True

    def exception(self):
        return self._error


class TestDisclosureGate(unittest.TestCase):
    def test_flag_only_after_confirmed_playback(self):
        rt = TwinRuntime(Config(consent_required=False))
        handle = FakeSpeechHandle()
        seen = {}

        def say(text):
            seen["flag_during_speech"] = rt.notes.disclosure_given
            seen["blocked_during_speech"] = rt.conversation_blocked()
            return handle

        confirmed = asyncio.run(rt.deliver_disclosure(say))
        self.assertTrue(confirmed)
        self.assertFalse(seen["flag_during_speech"])
        self.assertTrue(seen["blocked_during_speech"])
        self.assertTrue(handle.played)
        self.assertTrue(rt.notes.disclosure_given)
        self.assertFalse(rt.conversation_blocked())

    def test_conversation_blocked_until_confirmed(self):
        rt = TwinRuntime(Config(consent_required=False))
        rt.arm_disclosure_gate()
        with self.assertRaises(DisclosureError):
            rt.handle_user_text("What services do you offer?")
        asyncio.run(rt.deliver_disclosure(
            lambda text: FakeSpeechHandle()))
        self.assertTrue(rt.handle_user_text("What services do you offer?"))

    def test_interrupted_or_failed_playback_never_flags(self):
        for handle in (FakeSpeechHandle(interrupted=True),
                       FakeSpeechHandle(error=RuntimeError("tts down"))):
            rt = TwinRuntime(Config(consent_required=False))
            confirmed = asyncio.run(
                rt.deliver_disclosure(lambda text: handle))
            self.assertFalse(confirmed)
            self.assertFalse(rt.notes.disclosure_given)
            self.assertTrue(rt.conversation_blocked())


class TestRetentionCleanup(unittest.TestCase):
    def _seed(self, tmp):
        old = Path(tmp) / "old.json.enc"
        nested = Path(tmp) / "session-1" / "notes.md.enc"
        nested.parent.mkdir()
        fresh = Path(tmp) / "fresh.json.enc"
        ledger = Path(tmp) / "usage-ledger.json"
        consent = Path(tmp) / "consent.json"
        for path in (old, nested, fresh, ledger, consent):
            path.write_text("{}")
        past = time.time() - 31 * 86400
        for path in (old, nested, ledger, consent):
            os.utime(path, (past, past))
        return old, nested, fresh, ledger, consent

    def test_standalone_cleanup_deletes_expired_keeps_stores(self):
        with tempfile.TemporaryDirectory() as tmp:
            old, nested, fresh, ledger, consent = self._seed(tmp)
            result = cleanup_retention(tmp, retention_days=30)
            self.assertEqual(sorted(result["deleted"]),
                             sorted([old, nested]))
            self.assertTrue(fresh.exists())
            self.assertTrue(ledger.exists() and consent.exists())

    def test_cleanup_script_entry_dry_run_and_real(self):
        import retention_cleanup
        with tempfile.TemporaryDirectory() as tmp:
            old, _nested, fresh, _ledger, _consent = self._seed(tmp)
            self.assertEqual(retention_cleanup.main(
                ["--sessions-dir", tmp, "--retention-days", "30",
                 "--dry-run"]), 0)
            self.assertTrue(old.exists())  # dry run deletes nothing
            self.assertEqual(retention_cleanup.main(
                ["--sessions-dir", tmp, "--retention-days", "30"]), 0)
            self.assertFalse(old.exists())
            self.assertTrue(fresh.exists())


class TestDeepgramTeluguHint(unittest.TestCase):
    def test_pipeline_hints_te_under_multi_with_citation(self):
        source = (Path(__file__).resolve().parent.parent
                  / "src" / "pipeline.py").read_text(encoding="utf-8")
        self.assertIn('language_hint=["en", "hi", "te"]', source)
        self.assertIn("developers.deepgram.com/docs/"
                      "nova-3-language-prompting", source)

    def test_pinned_plugin_accepts_te_hint(self):
        # livekit-agents 1.8.13: DeepgramLanguages Literal lacks "te"
        # but language_hint is list[str] passed through unchecked.
        from livekit.plugins import deepgram
        stt = deepgram.STT(model="nova-3", language="multi",
                           language_hint=["en", "hi", "te"],
                           api_key="test-only")
        self.assertEqual(stt._opts.language_hint, ["en", "hi", "te"])
        self.assertEqual(str(stt._opts.language), "multi")


if __name__ == "__main__":
    unittest.main()
