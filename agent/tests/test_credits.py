import unittest

from src.credits import CreditMeter, estimate_credits


class TestCredits(unittest.TestCase):
    def test_estimate_empty(self):
        self.assertEqual(estimate_credits(""), 0)
        self.assertEqual(estimate_credits(None), 0)

    def test_estimate_chars(self):
        self.assertEqual(estimate_credits("hello"), 5)

    def test_meter_summary_and_warn_once(self):
        m = CreditMeter(warn_at=10)
        m.record("hello world!")
        self.assertTrue(m.should_warn())
        self.assertFalse(m.should_warn())
        s = m.summary()
        self.assertEqual(s["spoken_turns"], 1)
        self.assertEqual(s["estimated_credits"], 12)
        self.assertEqual(s["monthly_credit_budget"], 100_000)


if __name__ == "__main__":
    unittest.main()
