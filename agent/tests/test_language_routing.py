"""Reply-language routing: Telugu/Hindi in, Telugu/Hindi out."""
import re
import unittest

from src.config import Config
from src.guardrails import canned_reply, check_input
from src.language import detect_language
from src.pipeline import TwinRuntime

TE = re.compile(r"[ఀ-౿]")
HI = re.compile(r"[ऀ-ॿ]")


class DetectLanguageTests(unittest.TestCase):
    def test_script_detection(self):
        self.assertEqual(detect_language("మీరు వెబ్‌సైట్ చేయగలరా?"), "te")
        self.assertEqual(detect_language("क्या आप वेबसाइट बना सकते हैं?"), "hi")
        self.assertEqual(detect_language("Do you build websites?"), "en")

    def test_transliteration_detection(self):
        self.assertEqual(
            detect_language("Meeru naa business kosam website cheyagalara?"),
            "te")
        self.assertEqual(
            detect_language("Kya aap mere business ke liye website bana "
                            "sakte hain?"), "hi")
        self.assertEqual(detect_language("What services do you offer?"), "en")


class CannedReplyLanguageTests(unittest.TestCase):
    def test_telugu_pricing_reply_is_telugu_script(self):
        r = check_input("ధర ఎంత అవుతుంది?", language="te")
        self.assertTrue(r.blocked)
        self.assertGreaterEqual(len(TE.findall(r.reply)), 10)

    def test_hindi_identity_reply_is_devanagari(self):
        r = check_input("क्या आप इंसान हैं?", language="hi")
        self.assertTrue(r.blocked)
        self.assertGreaterEqual(len(HI.findall(r.reply)), 10)
        self.assertIn("AI", r.reply)

    def test_english_unchanged(self):
        r = check_input("How much does it cost?", language="en")
        self.assertIn("pricing", r.reply)
        self.assertEqual(canned_reply("consent", "en")[:9], "I need to")


class RuntimeLanguageTests(unittest.TestCase):
    def _runtime(self):
        return TwinRuntime(Config(consent_required=False))

    def test_telugu_question_not_answered_by_english_knowledge(self):
        rt = self._runtime()
        # English knowledge match would fire for this in English; the
        # Telugu turn must go to the LLM (None) with language=te.
        self.assertIsNone(rt.handle_user_text(
            "Meeru naa business kosam website cheyagalara?"))
        self.assertEqual(rt.reply_language, "te")

    def test_hindi_question_sets_language(self):
        rt = self._runtime()
        self.assertIsNone(rt.handle_user_text(
            "Kya aap mere business ke liye website bana sakte hain?"))
        self.assertEqual(rt.reply_language, "hi")

    def test_english_still_uses_knowledge(self):
        rt = self._runtime()
        reply = rt.handle_user_text("What services do you offer?")
        self.assertEqual(rt.reply_language, "en")
        self.assertTrue(reply)  # knowledge or canned, never None here


class ExplicitSwitchTests(unittest.TestCase):
    def test_detect_requests(self):
        from src.language import detect_language_request
        self.assertEqual(detect_language_request("Please speak in Telugu"), "te")
        self.assertEqual(detect_language_request("Hindi mein baat karo"), "hi")
        self.assertEqual(detect_language_request("Speak in English"), "en")
        self.assertEqual(detect_language_request("తెలుగులో మాట్లాడండి"), "te")
        self.assertIsNone(detect_language_request("What services do you offer?"))

    def test_switch_ack_and_persistence(self):
        rt = TwinRuntime(Config(consent_required=False))
        ack = rt.handle_user_text("Please speak in Telugu.")
        self.assertGreaterEqual(len(TE.findall(ack)), 10)
        self.assertEqual(rt.reply_language, "te")
        # English follow-up keeps Telugu preference (LLM path, not
        # English knowledge) until changed.
        self.assertIsNone(rt.handle_user_text("What services do you offer?"))
        self.assertEqual(rt.reply_language, "te")
        ack = rt.handle_user_text("Hindi mein baat karo.")
        self.assertGreaterEqual(len(HI.findall(ack)), 10)
        ack = rt.handle_user_text("Speak in English.")
        self.assertIn("English", ack)
        self.assertEqual(rt.reply_language, "en")
        self.assertTrue(rt.handle_user_text("What services do you offer?"))


if __name__ == "__main__":
    unittest.main()
