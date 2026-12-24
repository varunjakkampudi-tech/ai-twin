import unittest

from src.guardrails import check_input, check_output
from src.prompt import build_system_prompt, greeting


class TestGuardrails(unittest.TestCase):
    def test_pricing_blocked(self):
        r = check_input("How much will a website cost?")
        self.assertTrue(r.blocked)
        self.assertEqual(r.category, "pricing")
        self.assertIn("written proposal", r.reply)

    def test_interview_blocked(self):
        r = check_input("Can you attend my job interview for me?")
        self.assertTrue(r.blocked)
        self.assertEqual(r.category, "interview")

    def test_identity_disclosed(self):
        r = check_input("Are you a real person?")
        self.assertTrue(r.blocked)
        self.assertIn("disclosed AI representative", r.reply)
        self.assertIn("not a live person", r.reply)

    def test_commitment_blocked(self):
        self.assertTrue(check_input("Can you guarantee delivery by Monday?").blocked)

    def test_normal_question_passes(self):
        self.assertFalse(check_input("Do you build booking websites?").blocked)
        self.assertFalse(check_input("").blocked)

    def test_output_price_blocked(self):
        self.assertTrue(check_output("That will be $500 total.").blocked)
        self.assertTrue(check_output("I am a real human.").blocked)
        self.assertFalse(check_output("We build websites for businesses.").blocked)


class TestPrompt(unittest.TestCase):
    def test_prompt_rules(self):
        p = build_system_prompt(knowledge_block="KB-BLOCK", meeting_goal="Discovery")
        for needle in ["disclosed AI representative", "never impersonate",
                       "NEVER: share pricing", "English, Telugu, Hindi",
                       "Short spoken turns", "KB-BLOCK", "Discovery"]:
            self.assertIn(needle, p)

    def test_greeting_discloses(self):
        g = greeting()
        self.assertIn("disclosed AI representative", g)
        self.assertIn("not a live person", g)


if __name__ == "__main__":
    unittest.main()
