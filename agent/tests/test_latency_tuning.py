"""Latency tuning guards: endpointing/preemptive/prewarm constants."""
import pathlib
import unittest

from src.pipeline import (ENDPOINTING_MAX_DELAY_S, ENDPOINTING_MIN_DELAY_S,
                          LLM_MAX_COMPLETION_TOKENS, LLM_TEMPERATURE,
                          VAD_MIN_SILENCE_S)
from src.prompt import build_system_prompt

SRC = pathlib.Path(__file__).resolve().parent.parent / "src"


class LatencyTuningTests(unittest.TestCase):
    def test_endpointing_tighter_than_sdk_defaults_but_safe(self):
        # SDK defaults: VAD silence 0.55s, endpointing min 0.5s.
        self.assertLess(VAD_MIN_SILENCE_S, 0.55)
        self.assertLess(ENDPOINTING_MIN_DELAY_S, 0.5)
        # Tightened 2026-12-27 (harness median 1310ms vs SDK ~768ms);
        # floor guards against cutting normal mid-sentence pauses.
        self.assertGreaterEqual(VAD_MIN_SILENCE_S, 0.25)
        self.assertGreaterEqual(ENDPOINTING_MIN_DELAY_S, 0.15)
        self.assertGreater(ENDPOINTING_MAX_DELAY_S, ENDPOINTING_MIN_DELAY_S)

    def test_preemptive_tts_enabled(self):
        text = (SRC / "pipeline.py").read_text()
        self.assertIn('"preemptive_tts": True', text)

    def test_llm_reply_budget(self):
        self.assertLessEqual(LLM_MAX_COMPLETION_TOKENS, 160)
        self.assertGreater(LLM_TEMPERATURE, 0)
        self.assertLess(LLM_TEMPERATURE, 1)

    def test_prompt_caps_spoken_length_keeps_disclosure(self):
        prompt = build_system_prompt()
        self.assertIn("35 words", prompt)
        self.assertIn("disclosed AI representative", prompt)
        self.assertIn("Never claim to be human", prompt)

    def test_vad_prewarmed_in_setup(self):
        main = (SRC / "main.py").read_text()
        self.assertIn("setup_fnc=prewarm", main)
        self.assertIn('proc.userdata["vad"] = load_vad()', main)
        self.assertIn("def prewarm(proc)", main)  # module-level: picklable
        self.assertIn("num_idle_processes=1", main)


if __name__ == "__main__":
    unittest.main()
