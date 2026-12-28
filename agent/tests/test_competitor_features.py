import unittest
from datetime import date

from src.competitor_features import (
    AgendaTracker,
    detect_confusion,
    extract_action_items,
    extract_decisions,
    extract_open_questions,
    meeting_health,
    owner_whisper,
    parse_due,
)

REF = date(2026, 12, 28)  # Monday


class TestConfusion(unittest.TestCase):
    def test_plain_statement_no_signal(self):
        s = detect_confusion("That sounds good, please continue.")
        self.assertEqual(s.level, "none")
        self.assertEqual(s.suggested_action, "continue")

    def test_explicit_confusion_clarify(self):
        s = detect_confusion("Sorry, that is not clear, can you explain again?")
        self.assertIn(s.level, ("mild", "high"))
        self.assertIn("confusion", s.kinds)

    def test_telugu_and_hindi_confusion(self):
        self.assertEqual(detect_confusion("Naaku ardham kaledu").score, 3)
        self.assertEqual(detect_confusion("Samajh nahi aaya").score, 3)

    def test_frustration_escalates(self):
        s = detect_confusion("This is frustrating, I already told you twice")
        self.assertEqual(s.level, "high")
        self.assertEqual(s.suggested_action, "escalate_to_owner")
        self.assertIn("frustration", s.kinds)

    def test_repeated_question_counts(self):
        q = "What is the delivery timeline for the website?"
        s = detect_confusion(q, previous_texts=[q])
        self.assertIn("repeat", s.kinds)
        self.assertGreaterEqual(s.score, 3)

    def test_empty_text_safe(self):
        self.assertEqual(detect_confusion("").level, "none")
        self.assertEqual(detect_confusion(None).level, "none")


class TestAgenda(unittest.TestCase):
    def setUp(self):
        self.agenda = AgendaTracker(
            ["Pricing and payment terms", "Delivery timeline", "Support plan"])

    def test_coverage_and_remaining(self):
        newly = self.agenda.observe("Let us discuss pricing and payment terms")
        self.assertEqual(newly, ["Pricing and payment terms"])
        self.assertEqual(self.agenda.coverage_pct, 33)
        self.assertEqual(self.agenda.remaining,
                         ["Delivery timeline", "Support plan"])

    def test_unrelated_utterance_covers_nothing(self):
        self.assertEqual(self.agenda.observe("Nice weather today"), [])
        self.assertEqual(self.agenda.coverage_pct, 0)

    def test_next_prompt_and_completion(self):
        self.agenda.observe("pricing payment")
        self.agenda.observe("delivery timeline is four weeks")
        self.assertIn("Support plan", self.agenda.next_prompt())
        self.agenda.observe("support plan details")
        self.assertEqual(self.agenda.coverage_pct, 100)
        self.assertIsNone(self.agenda.next_prompt())

    def test_timebox_warning(self):
        warn = self.agenda.timebox_warning(elapsed_minutes=27,
                                           total_minutes=30)
        self.assertIn("agenda item", warn)
        self.assertIsNone(self.agenda.timebox_warning(
            elapsed_minutes=5, total_minutes=30))
        self.assertIsNone(self.agenda.timebox_warning(
            elapsed_minutes=5, total_minutes=0))

    def test_empty_agenda(self):
        empty = AgendaTracker([])
        self.assertEqual(empty.coverage_pct, 100)
        self.assertIsNone(empty.next_prompt())


class TestParseDue(unittest.TestCase):
    def test_relative_days(self):
        self.assertEqual(parse_due("by today", reference=REF), REF)
        self.assertEqual(parse_due("tomorrow", reference=REF),
                         date(2026, 12, 29))
        self.assertEqual(parse_due("in 3 days", reference=REF),
                         date(2026, 12, 31))
        self.assertEqual(parse_due("next week", reference=REF),
                         date(2027, 1, 4))

    def test_weekday_upcoming_and_next(self):
        self.assertEqual(parse_due("by Friday", reference=REF),
                         date(2027, 1, 1))
        self.assertEqual(parse_due("by next Friday", reference=REF),
                         date(2027, 1, 8))
        self.assertEqual(parse_due("by Monday", reference=REF), REF)

    def test_explicit_dates(self):
        self.assertEqual(parse_due("by 2027-01-05", reference=REF),
                         date(2027, 1, 5))
        self.assertEqual(parse_due("by 5 January", reference=REF),
                         date(2027, 1, 5))
        self.assertIsNone(parse_due("by 2027-13-40", reference=REF))
        self.assertIsNone(parse_due("whenever possible", reference=REF))


class TestActionItems(unittest.TestCase):
    def test_owner_and_due_extracted(self):
        items = extract_action_items(
            [{"speaker": "Client",
              "text": "Priya will send the proposal by Friday."}],
            reference=REF, known_names=["Priya"])
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0].owner, "Priya")
        self.assertEqual(items[0].due, "2027-01-01")
        self.assertEqual(items[0].task, "Send the proposal")

    def test_i_will_uses_speaker_we_will_uses_team(self):
        items = extract_action_items(
            [{"speaker": "Ravi", "text": "I will share the invoice tomorrow."},
             {"speaker": "Ravi", "text": "We will confirm the scope."}],
            reference=REF)
        self.assertEqual(items[0].owner, "Ravi")
        self.assertEqual(items[0].due, "2026-12-29")
        self.assertEqual(items[1].owner, "team")
        self.assertIsNone(items[1].due)

    def test_please_request_unassigned_not_guessed(self):
        items = extract_action_items(
            [{"speaker": "Client",
              "text": "Please send the contract by 5 January."}],
            reference=REF)
        self.assertEqual(items[0].owner, "unassigned")
        self.assertEqual(items[0].due, "2027-01-05")

    def test_dedupe_and_non_actions_ignored(self):
        items = extract_action_items(
            [{"speaker": "A", "text": "I will send the proposal by Friday."},
             {"speaker": "A", "text": "I will send the proposal by Friday."},
             {"speaker": "B", "text": "It will rain tomorrow probably."},
             {"speaker": "B", "text": "The website looks nice."}],
            reference=REF)
        self.assertEqual(len(items), 1)

    def test_empty_input(self):
        self.assertEqual(extract_action_items([], reference=REF), [])
        self.assertEqual(extract_action_items(None, reference=REF), [])


class TestDecisionsQuestionsWhisperHealth(unittest.TestCase):
    TURNS = [
        {"speaker": "Client", "text": "What is the delivery timeline?"},
        {"speaker": "Twin", "text": "Four weeks. We decided to start Monday."},
        {"speaker": "Client", "text": "Can you also add online payments?"},
    ]

    def test_decisions(self):
        self.assertEqual(extract_decisions(self.TURNS),
                         ["We decided to start Monday"])

    def test_open_questions_only_unanswered(self):
        self.assertEqual(extract_open_questions(self.TURNS),
                         ["Can you also add online payments?"])

    def test_owner_whisper_never_auto_sends(self):
        w = owner_whisper("What is the final price?", reason="pricing")
        self.assertEqual(len(w["suggested_replies"]), 3)
        self.assertFalse(w["auto_send"])
        self.assertEqual(len(owner_whisper("?", reason="other")
                             ["suggested_replies"]), 3)

    def test_meeting_health(self):
        agenda = AgendaTracker(["Delivery timeline"])
        agenda.observe("delivery timeline four weeks")
        health = meeting_health(self.TURNS, agenda=agenda)
        self.assertEqual(health["turns"], 3)
        self.assertEqual(sum(health["talk_ratio_pct"].values()), 100)
        self.assertEqual(health["agenda"]["coverage_pct"], 100)
        self.assertEqual(len(health["open_questions"]), 1)

    def test_health_empty(self):
        health = meeting_health([])
        self.assertEqual(health["turns"], 0)
        self.assertEqual(health["talk_ratio_pct"], {})


if __name__ == "__main__":
    unittest.main()
