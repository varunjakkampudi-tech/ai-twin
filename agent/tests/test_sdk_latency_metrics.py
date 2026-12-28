"""SDK e2e_latency metrics feed the latency gate honestly.

livekit-agents 1.8.13 assistant ChatMessage.metrics: e2e_latency is
user-stopped-speaking -> avatar-started-speaking (seconds). A diagnostic
stage turn (no avatar frame mark) covered by an SDK total counts as
measured; uncovered incomplete turns keep the gate NOT_MEASURED.
"""
import unittest

from src.latency import LatencyTracker, TurnLatency


class TestSdkMetrics(unittest.TestCase):
    def test_valid_e2e_recorded_in_ms(self):
        t = LatencyTracker()
        self.assertTrue(t.record_sdk_metrics(
            {"e2e_latency": 0.82, "playback_latency": 0.12,
             "llm_node_ttft": 0.3, "tts_node_ttfb": 0.15}))
        self.assertEqual(t.sdk_totals_ms, [820.0])
        summ = t.summary()
        self.assertEqual(summ["sdk_turns"], 1)
        self.assertEqual(summ["median_ms"], 820.0)
        self.assertEqual(summ["sdk_stage_medians_ms"]["playback_latency"], 120.0)

    def test_invalid_metrics_never_recorded(self):
        t = LatencyTracker()
        for bad in (None, {}, {"e2e_latency": None}, {"e2e_latency": -1},
                    {"e2e_latency": float("nan")}, {"e2e_latency": True},
                    {"e2e_latency": "fast"}):
            self.assertFalse(t.record_sdk_metrics(bad))
        self.assertEqual(t.sdk_totals_ms, [])

    def test_sdk_totals_cover_diagnostic_incomplete_turns(self):
        t = LatencyTracker()
        for _ in range(30):
            t.record(TurnLatency(stt_final=100, llm_first_token=300,
                                 tts_first_audio=500))  # no avatar mark
            t.record_sdk_metrics({"e2e_latency": 0.8})
        verdict = t.gate_verdict()
        self.assertEqual(verdict["status"], "PASS")
        self.assertEqual(verdict["incomplete_turns"], 0)
        self.assertEqual(verdict["median_ms"], 800.0)

    def test_uncovered_incomplete_turn_blocks_gate(self):
        t = LatencyTracker()
        for _ in range(30):
            t.record(TurnLatency(stt_final=100, llm_first_token=300,
                                 tts_first_audio=500))
            t.record_sdk_metrics({"e2e_latency": 0.8})
        t.record(TurnLatency(stt_final=100))  # one reply, no SDK total
        verdict = t.gate_verdict()
        self.assertEqual(verdict["status"], "NOT_MEASURED")
        self.assertEqual(verdict["incomplete_turns"], 1)

    def test_sdk_slow_turns_fail_gate(self):
        t = LatencyTracker()
        for _ in range(30):
            t.record_sdk_metrics({"e2e_latency": 2.5})
        self.assertEqual(t.gate_verdict()["status"], "FAIL")


if __name__ == "__main__":
    unittest.main()
