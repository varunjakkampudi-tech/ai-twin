"""Voice-understanding fixes from Varun's live final test 2026-12-27.

STT misheard "Telugu" as "Tenehu"; Deepgram TTS update_options has no
language parameter (TypeError every turn); fallback notice repeated.
"""
import asyncio
import pathlib
import unittest
from types import SimpleNamespace

from src.config import Config
from src.pipeline import (STT_ENDPOINTING_MS, STT_KEYTERMS,
                          STT_UTTERANCE_END_MS, TwinRuntime,
                          guard_tts_text_stream, set_tts_language)

SRC = pathlib.Path(__file__).resolve().parent.parent / "src"


def runtime(provider="deepgram"):
    cfg = Config.from_env({"TTS_PROVIDER": provider})
    return TwinRuntime(cfg)


class SttConfigTests(unittest.TestCase):
    def test_keyterms_cover_languages_brand_services(self):
        for term in ("Telugu", "Hindi", "English", "Viswatra",
                     "తెలుగు", "हिंदी", "website", "requirements"):
            self.assertIn(term, STT_KEYTERMS)

    def test_endpointing_not_word_cutting_default(self):
        self.assertGreaterEqual(STT_ENDPOINTING_MS, 200)
        self.assertGreaterEqual(STT_UTTERANCE_END_MS, 800)

    def test_stt_wiring_uses_keyterm_and_endpointing(self):
        text = (SRC / "pipeline.py").read_text()
        self.assertIn("keyterm=STT_KEYTERMS", text)
        self.assertIn("endpointing_ms=STT_ENDPOINTING_MS", text)
        self.assertIn('language_hint=["en", "hi", "te"]', text)


class TtsLanguageGuardTests(unittest.TestCase):
    def test_deepgram_update_options_never_called_with_language(self):
        calls = []

        class AuraLike:
            def update_options(self, *, model=None, speed=None):
                calls.append(True)

        rt = runtime("deepgram")
        rt.reply_language = "te"
        self.assertFalse(set_tts_language(AuraLike(), rt))
        self.assertEqual(calls, [])

    def test_cartesia_language_switch_applied(self):
        seen = {}

        class CartesiaLike:
            def update_options(self, *, language=None, speed=None):
                seen["language"] = language

        rt = runtime("cartesia")
        rt.reply_language = "te"
        self.assertTrue(set_tts_language(CartesiaLike(), rt))
        self.assertEqual(seen["language"], "te")

    def test_missing_or_broken_tts_never_raises(self):
        rt = runtime("cartesia")
        self.assertFalse(set_tts_language(None, rt))
        self.assertFalse(set_tts_language(SimpleNamespace(), rt))

        class Broken:
            def update_options(self, *, language=None):
                raise TypeError("boom")

        self.assertFalse(set_tts_language(Broken(), rt))
        self.assertFalse(set_tts_language(Broken(), rt))  # warn once


class NoticeOnceTests(unittest.TestCase):
    def test_consume_notice_once_per_session(self):
        rt = runtime()
        self.assertTrue(rt.consume_tts_notice())
        self.assertFalse(rt.consume_tts_notice())

    def test_guard_stream_notice_once_across_turns(self):
        rt = runtime()
        rt.disclosure_state = "confirmed"

        async def chunks():
            yield "మీకు ఏ సేవలు కావాలి?"

        async def run():
            first = [c async for c in guard_tts_text_stream(chunks(), rt)]
            second = [c async for c in guard_tts_text_stream(chunks(), rt)]
            return first, second

        first, second = asyncio.run(run())
        self.assertEqual(len(first), 1)   # English notice, once
        self.assertEqual(second, [])      # suppressed after that


if __name__ == "__main__":
    unittest.main()
