import json
import tempfile
import unittest
from pathlib import Path

from src.knowledge import KnowledgeBase
from src.notes import SessionNotes

AGENT_DIR = Path(__file__).resolve().parent.parent


class TestKnowledge(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.kb = KnowledgeBase.load(AGENT_DIR / "knowledge.json")

    def test_seed_entries_no_prices(self):
        self.assertGreaterEqual(len(self.kb.entries), 10)
        for e in self.kb.entries:
            self.assertNotIn("$", e.answer)
            self.assertNotIn("\u20b9", e.answer)

    def test_match_services(self):
        m = self.kb.match("What services do you offer for businesses?")
        self.assertIsNotNone(m)
        self.assertIn("websites", m.entry.answer)

    def test_match_mobile(self):
        self.assertIsNotNone(self.kb.match("Will it work on mobile phones?"))

    def test_no_match_returns_none(self):
        self.assertIsNone(self.kb.match("What is the weather in Paris tomorrow?"))
        self.assertIsNone(self.kb.match(""))


class TestNotes(unittest.TestCase):
    def test_write_json_and_markdown(self):
        notes = SessionNotes(session_id="test-1", platform="meet",
                             client="Example Clinic", goal="Discovery",
                             attendees=["Owner"], disclosure_given=True)
        notes.add_qa("Do you build booking sites?", "Yes.", "knowledge")
        notes.add_requirement("Online booking with reminders")
        notes.add_requirement("Online booking with reminders")  # dedupe
        notes.add_action("Send written proposal", owner="team")
        notes.add_follow_up("Confirm payment gateway options")
        notes.finish({"turns": 3, "median_ms": 820}, minutes_used=12.5)
        with tempfile.TemporaryDirectory() as tmp:
            json_path, md_path = notes.write(tmp)
            data = json.loads(json_path.read_text())
            md = md_path.read_text()
        self.assertEqual(data["client"], "Example Clinic")
        self.assertEqual(len(data["requirements"]), 1)
        self.assertTrue(data["disclosure_given"])
        for needle in ["Example Clinic", "Online booking", "Send written proposal",
                       "Follow-ups owed", "AI disclosure given: yes"]:
            self.assertIn(needle, md)


if __name__ == "__main__":
    unittest.main()
