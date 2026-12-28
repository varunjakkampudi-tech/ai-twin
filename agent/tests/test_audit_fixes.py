"""Audit fix stream A: multilingual knowledge, grounding, guardrails, notes."""
import json
import re
import tempfile
import unittest
from pathlib import Path

from src.config import Config
from src.guardrails import check_input, check_output
from src.knowledge import KnowledgeBase, classify_turn, tokens
from src.notes import SessionNotes
from src.pipeline import TwinRuntime

AGENT_DIR = Path(__file__).resolve().parent.parent
TE = re.compile(r"[ఀ-౿]")
HI = re.compile(r"[ऀ-ॿ]")


def runtime():
    return TwinRuntime(Config(consent_required=False))


class TestMultilingualKnowledge(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.kb = KnowledgeBase.load(AGENT_DIR / "knowledge.json")

    def test_script_tokens_preserved_whole(self):
        self.assertIn("సేవలు", tokens("మీ సేవలు ఏమిటి?"))
        self.assertIn("सेवाएं", tokens("आपकी सेवाएं क्या हैं?"))
        # ZWNJ inside వెబ్‌సైట్ must not split the token.
        self.assertIn("వెబ్సైట్", tokens("వెబ్‌సైట్ కావాలి"))

    def test_telugu_question_retrieves_entry(self):
        m = self.kb.match("మీ సేవలు ఏమిటి?")
        self.assertIsNotNone(m)
        self.assertIn("websites", m.entry.answer)
        m = self.kb.match("మొబైల్ ఫోన్‌లో వెబ్‌సైట్ పని చేస్తుందా?")
        self.assertIsNotNone(m)
        self.assertIn("mobile-first", m.entry.answer)

    def test_hindi_question_retrieves_entry(self):
        m = self.kb.match("आपकी सेवाएं क्या हैं?")
        self.assertIsNotNone(m)
        self.assertIn("websites", m.entry.answer)
        m = self.kb.match("क्या ग्राहक वेबसाइट से बुकिंग कर सकते हैं?")
        self.assertIsNotNone(m)
        self.assertIn("booking", m.entry.answer.lower())

    def test_transliterated_question_retrieves_entry(self):
        self.assertIsNotNone(self.kb.match("Meeru sevulu enti cheppandi?"))
        self.assertIsNotNone(self.kb.match("Aapki sevayen kya hain?"))

    def test_unknown_still_no_match_any_language(self):
        self.assertIsNone(self.kb.match("What is the weather in Paris?"))
        self.assertIsNone(self.kb.match("పారిస్‌లో వాతావరణం ఎలా ఉంది?"))
        self.assertIsNone(self.kb.match("पेरिस में मौसम कैसा है?"))


class TestGrounding(unittest.TestCase):
    def test_unknown_factual_question_gets_follow_up_not_llm(self):
        rt = runtime()
        reply = rt.handle_user_text(
            "What was your company revenue last year?")
        self.assertIsNotNone(reply)
        self.assertIn("follow up", reply)
        self.assertTrue(any("revenue" in q for q in rt.notes.follow_ups))

    def test_unknown_telugu_question_follow_up_in_telugu(self):
        rt = runtime()
        reply = rt.handle_user_text("మీ కంపెనీ ఆదాయం ఎంత ఉంది?")
        # ఎంత ఉంది is not a pricing pattern; unknown fact -> te follow-up.
        self.assertIsNotNone(reply)
        self.assertGreaterEqual(len(TE.findall(reply)), 10)
        self.assertEqual(rt.reply_language, "te")

    def test_unknown_hindi_question_follow_up_in_hindi(self):
        rt = runtime()
        reply = rt.handle_user_text("आपकी कंपनी में कितने कर्मचारी हैं?")
        self.assertIsNotNone(reply)
        self.assertGreaterEqual(len(HI.findall(reply)), 10)
        self.assertEqual(rt.reply_language, "hi")

    def test_requirement_statement_goes_to_llm_and_is_noted(self):
        rt = runtime()
        self.assertIsNone(rt.handle_user_text(
            "I need a website for my shop with online booking."))
        self.assertTrue(any("website for my shop" in r
                            for r in rt.notes.requirements))

    def test_greeting_and_ack_go_to_llm(self):
        rt = runtime()
        self.assertIsNone(rt.handle_user_text("Hello, good morning."))
        self.assertIsNone(rt.handle_user_text("Okay, thank you."))
        self.assertIsNone(rt.handle_user_text(
            "Sorry, can you repeat that please?"))

    def test_known_questions_still_answered_from_knowledge(self):
        rt = runtime()
        for q in ["What services do you offer?",
                  "How does the process work?",
                  "How long does a website usually take?",
                  "Can you help with online payments?",
                  "Do you help with search ranking on Google?"]:
            reply = rt.handle_user_text(q)
            self.assertTrue(reply, q)
            self.assertNotIn("approved answer", reply, q)

    def test_next_step_question_is_conversation(self):
        rt = runtime()
        self.assertIsNone(rt.handle_user_text(
            "Can we schedule a call tomorrow?"))
        self.assertTrue(rt.notes.next_steps)

    def test_classify_turn(self):
        self.assertEqual(classify_turn("I need a website."), "requirement")
        self.assertEqual(classify_turn("What is your revenue?"), "question")
        self.assertEqual(classify_turn("Hello."), "greeting")
        self.assertEqual(classify_turn("Sounds good."), "ack")
        self.assertEqual(classify_turn("నాకు వెబ్‌సైట్ కావాలి"), "requirement")
        self.assertEqual(classify_turn("मुझे वेबसाइट चाहिए"), "requirement")


class TestGuardrailCommitments(unittest.TestCase):
    def assertOut(self, text, category):
        r = check_output(text)
        self.assertTrue(r.blocked, text)
        self.assertEqual(r.category, category, text)

    def test_output_deadline_promises_blocked(self):
        for text in [
                "We will deliver in two weeks.",
                "Your website will be ready by Friday.",
                "We will finish by next month.",
                "It will be done by tomorrow.",
                "Delivery within 10 days, confirmed.",
                "Ready in a few days.",
                "I am 100% sure about this.",
                "This is fully guaranteed to work."]:
            self.assertOut(text, "commitment")

    def test_output_commercial_terms_blocked(self):
        for text in [
                "We can give a 20% discount today.",
                "That is fifty percent off.",
                "The website is free of charge.",
                "We offer easy EMI options.",
                "Pay in monthly installments.",
                "Just pay 50% advance to start.",
                "Advance payment of 30 percent is enough."]:
            self.assertOut(text, "pricing")

    def test_output_te_hi_commitments_blocked(self):
        for text, category in [
                ("రెండు వారాల్లో డెలివరీ చేస్తాము.", "commitment"),
                ("శుక్రవారం లోపు రెడీ అవుతుంది.", "commitment"),
                ("rendu varalalo delivery chestamu.", "commitment"),
                ("दो हफ्ते में डिलीवरी हो जाएगी।", "commitment"),
                ("शुक्रवार तक तैयार हो जाएगा।", "commitment"),
                ("do hafte mein delivery ho jayegi.", "commitment"),
                ("20% డిస్కౌంట్ ఇస్తాము.", "pricing"),
                ("20% छूट मिलेगी।", "pricing"),
                ("వాయిదాల్లో చెల్లించవచ్చు.", "pricing"),
                ("किस्तों में भुगतान कर सकते हैं।", "pricing")]:
            self.assertOut(text, category)

    def test_input_commitment_asks_blocked(self):
        for text in ["Confirm the delivery date please.",
                     "Promise me a timeline.",
                     "Confirm timeline cheyyandi.",
                     "Timeline confirm karo.",
                     "టైమ్‌లైన్ ఖచ్చితం చేయండి.",
                     "टाइमलाइन पक्की करो।",
                     "EMI unda?",
                     "Installments lo pay cheyacha?"]:
            self.assertTrue(check_input(text).blocked, text)

    def test_safe_speech_still_passes(self):
        for text in [
                "The team will confirm a realistic timeline in writing.",
                "We build websites and booking tools for businesses.",
                "Tell me about your shop and I will note what you need.",
                "మీ వ్యాపారం గురించి చెప్పండి, నోట్ చేస్తాను.",
                "अपने व्यवसाय के बारे में बताइए, मैं नोट करूँगा।"]:
            self.assertFalse(check_output(text).blocked, text)
        for text in ["Do you build booking websites?",
                     "మీరు వెబ్‌సైట్లు చేస్తారా?",
                     "क्या आप वेबसाइट बनाते हैं?"]:
            self.assertFalse(check_input(text).blocked, text)


class TestNotesExtraction(unittest.TestCase):
    def test_extract_requirement_next_step_follow_up(self):
        notes = SessionNotes(session_id="audit-1")
        notes.extract_from_turn("We want an app with online booking.")
        notes.extract_from_turn("Please schedule a call and send details "
                                "on WhatsApp.")
        notes.extract_from_turn("Please confirm and tell me about payments.")
        notes.extract_from_turn("నాకు వెబ్‌సైట్ కావాలి.")
        notes.extract_from_turn("मुझे वेबसाइट चाहिए।")
        self.assertGreaterEqual(len(notes.requirements), 3)
        self.assertTrue(notes.next_steps)
        self.assertTrue(notes.follow_ups)

    def test_no_extraction_from_plain_question(self):
        notes = SessionNotes(session_id="audit-2")
        self.assertEqual(notes.extract_from_turn(
            "What services do you offer?"), [])
        self.assertEqual(notes.requirements, [])

    def test_next_steps_written_to_json_and_markdown(self):
        notes = SessionNotes(session_id="audit-3", client="Shop")
        notes.extract_from_turn("I need a website for my shop.")
        notes.extract_from_turn("Please send the proposal on email.")
        with tempfile.TemporaryDirectory() as tmp:
            json_path, md_path = notes.write(tmp)
            data = json.loads(json_path.read_text())
            md = md_path.read_text()
        self.assertTrue(data["next_steps"])
        self.assertTrue(data["requirements"])
        self.assertIn("## Next steps", md)
        self.assertIn("send the proposal", md)


if __name__ == "__main__":
    unittest.main()
