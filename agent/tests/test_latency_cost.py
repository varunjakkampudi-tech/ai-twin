import tempfile
import unittest
from pathlib import Path

from src.cost import CostCapExceeded, CostGuard
from src.latency import LatencyTracker, TurnLatency


class TestLatency(unittest.TestCase):
    def test_total_and_budget(self):
        t = TurnLatency(stt_final=200, llm_first_token=450,
                        tts_first_audio=620, avatar_first_frame=780)
        self.assertEqual(t.total_ms, 780)
        self.assertTrue(t.within_budget(1000))
        self.assertFalse(TurnLatency(200,400,900,1400).within_budget(1000))
        self.assertIsNone(TurnLatency(avatar_first_frame=100).total_ms)  # incomplete never totals
        with self.assertRaises(ValueError):
            TurnLatency(stt_final=-5)

    def test_summary_stats(self):
        tracker = LatencyTracker(budget_ms=1000)
        for total in [600, 800, 900, 1200]:
            tracker.record(TurnLatency(200, 400, 600, total))
        s = tracker.summary()
        self.assertEqual(s["turns"], 4)
        self.assertEqual(s["median_ms"], 850)
        self.assertEqual(s["within_budget_pct"], 75.0)
        self.assertEqual(s["stage_medians_ms"]["stt_final"], 200)
        self.assertGreater(s["p95_ms"], 900)

    def test_empty_summary(self):
        self.assertEqual(LatencyTracker().summary()["turns"], 0)


class TestCost(unittest.TestCase):
    def test_session_cap_hard_stop(self):
        guard = CostGuard(max_session_minutes=10, max_monthly_minutes=100)
        guard.record_minutes(6)
        with self.assertRaises(CostCapExceeded):
            guard.record_minutes(5)

    def test_monthly_ledger_persists(self):
        with tempfile.TemporaryDirectory() as tmp:
            ledger = Path(tmp) / "usage.json"
            CostGuard(60, 200, ledger).record_minutes(30)
            guard = CostGuard(60, 200, ledger)
            self.assertEqual(guard.monthly_used(), 30)
            self.assertEqual(guard.remaining_monthly(), 170)
            guard.check_can_start()  # no raise

    def test_monthly_cap_blocks_start(self):
        with tempfile.TemporaryDirectory() as tmp:
            ledger = Path(tmp) / "usage.json"
            guard = CostGuard(60, 20, ledger)
            try:
                guard.record_minutes(20)
            except CostCapExceeded:
                pass
            with self.assertRaises(CostCapExceeded):
                CostGuard(60, 20, ledger).check_can_start()


if __name__ == "__main__":
    unittest.main()

class TestGateVerdict(unittest.TestCase):
    def test_too_few_turns_not_measured(self):
        from src.latency import LatencyTracker, TurnLatency
        t = LatencyTracker()
        for _ in range(5):
            t.record(TurnLatency(100,200,300,500))
        self.assertEqual(t.gate_verdict()["status"], "NOT_MEASURED")

    def test_pass_and_fail(self):
        from src.latency import LatencyTracker, TurnLatency
        t = LatencyTracker()
        for _ in range(30):
            t.record(TurnLatency(100,300,500,800))
        self.assertEqual(t.gate_verdict()["status"], "PASS")
        t2 = LatencyTracker()
        for _ in range(30):
            t2.record(TurnLatency(100,300,500,2000))
        self.assertEqual(t2.gate_verdict()["status"], "FAIL")

    def test_region_risk(self):
        from src.config import Config
        self.assertIn("HIGH", Config.from_env({"LIVEKIT_REGION": "us"}).region_risk())
        self.assertIn("LOW", Config.from_env({"LIVEKIT_REGION": "ap-south-mumbai"}).region_risk())
        self.assertIn("UNKNOWN", Config.from_env({}).region_risk())
