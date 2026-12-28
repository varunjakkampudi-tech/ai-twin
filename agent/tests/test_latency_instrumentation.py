"""Live latency instrumentation: TurnTimer + TwinRuntime turn recording.

Honesty rule under test: a live turn without an observed avatar first
frame is recorded incomplete and the gate stays NOT_MEASURED.
"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src.config import Config
from src.latency import TurnTimer
from src.pipeline import TwinRuntime


class TestTurnTimer(unittest.TestCase):
    def test_offsets_and_first_mark_wins(self):
        now = [100.0]
        timer = TurnTimer(clock=lambda: now[0]).start()
        timer.mark("stt_final")
        now[0] += 0.30
        timer.mark("llm_first_token")
        now[0] += 0.50
        timer.mark("llm_first_token")  # ignored: first occurrence wins
        timer.mark("tts_first_audio")
        turn = timer.to_turn()
        self.assertEqual(turn.stt_final, 0.0)
        self.assertEqual(turn.llm_first_token, 300.0)
        self.assertEqual(turn.tts_first_audio, 800.0)
        self.assertFalse(turn.complete)
        self.assertEqual(turn.missing_stages, ("avatar_first_frame",))
        self.assertIsNone(turn.total_ms)

    def test_unknown_stage_rejected(self):
        with self.assertRaises(ValueError):
            TurnTimer().start().mark("bogus_stage")

    def test_complete_turn_total(self):
        now = [0.0]
        timer = TurnTimer(clock=lambda: now[0]).start()
        for stage, step in (("stt_final", 0.1), ("llm_first_token", 0.3),
                            ("tts_first_audio", 0.25),
                            ("avatar_first_frame", 0.15)):
            now[0] += step
            timer.mark(stage)
        turn = timer.to_turn()
        self.assertTrue(turn.complete)
        self.assertEqual(turn.total_ms, 800.0)
        self.assertTrue(turn.within_budget(1000))


class TestRuntimeTurnRecording(unittest.TestCase):
    def _runtime(self):
        return TwinRuntime(Config(consent_required=False))

    def test_finish_turn_records_once_and_gate_not_measured(self):
        runtime = self._runtime()
        runtime.begin_turn()
        runtime.mark_stage("llm_first_token")
        runtime.mark_stage("tts_first_audio")
        turn = runtime.finish_turn()
        self.assertIsNotNone(turn)
        self.assertFalse(turn.complete)  # no avatar frame observed
        self.assertIsNone(runtime.finish_turn())  # recorded exactly once
        verdict = runtime.latency.gate_verdict()
        self.assertEqual(verdict["status"], "NOT_MEASURED")
        self.assertEqual(verdict["incomplete_turns"], 1)

    def test_stage_medians_from_incomplete_turns_gate_still_not_measured(self):
        runtime = self._runtime()
        for llm_ms, tts_ms in ((300, 600), (500, 900)):
            runtime.begin_turn()
            timer = runtime._turn_timer
            timer._marks["llm_first_token"] = float(llm_ms)
            timer._marks["tts_first_audio"] = float(tts_ms)
            runtime.finish_turn()  # no avatar frame: incomplete
        summary = runtime.latency.summary()
        self.assertEqual(summary["turns"], 0)  # no complete totals faked
        self.assertNotIn("median_ms", summary)
        self.assertEqual(summary["stage_medians_ms"]["llm_first_token"], 400.0)
        self.assertEqual(summary["stage_medians_ms"]["tts_first_audio"], 750.0)
        self.assertNotIn("avatar_first_frame", summary["stage_medians_ms"])
        self.assertEqual(summary["stage_counts"]["avatar_first_frame"], 0)
        self.assertEqual(runtime.latency.gate_verdict()["status"],
                         "NOT_MEASURED")

    def test_mark_without_turn_is_noop(self):
        runtime = self._runtime()
        runtime.mark_stage("llm_first_token")  # must not raise
        self.assertIsNone(runtime.finish_turn())
        self.assertEqual(runtime.latency.summary()["recorded_turns"], 0)


if __name__ == "__main__":
    unittest.main()
