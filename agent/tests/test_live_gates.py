import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src.live_gates import (STT_FIXTURES, av_sync_verdict, disclosure_tile_html,
                            gate_table, interruption_verdict,
                            missing_key_message, obs_checklist_verdict,
                            provider_status, score_transcript)
from src.pipeline import TwinRuntime
from src.config import Config


class ProviderStatusTest(unittest.TestCase):
    def test_booleans_only_never_values(self):
        env = {"DEEPGRAM_API_KEY": "secret-value", "SIMLI_API_KEY": "  "}
        st = provider_status(env)
        self.assertTrue(st["deepgram"]["ready"])
        self.assertEqual(st["simli"]["missing"], ["SIMLI_API_KEY", "SIMLI_FACE_ID"])
        self.assertNotIn("secret-value", repr(st))

    def test_missing_message_has_paste_steps(self):
        msg = missing_key_message("simli", ["SIMLI_FACE_ID"])
        self.assertIn("NOT_MEASURED", msg)
        self.assertIn("Face ID", msg)
        self.assertIn("Never paste keys in chat", msg)


class GateVerdictTest(unittest.TestCase):
    def test_interruption_not_measured_below_10(self):
        self.assertEqual(interruption_verdict([100] * 9)["status"], "NOT_MEASURED")
        self.assertEqual(interruption_verdict([100] * 10)["status"], "PASS")
        self.assertEqual(interruption_verdict([400] * 10)["status"], "FAIL")

    def test_av_sync_not_measured_below_20(self):
        self.assertEqual(av_sync_verdict([50] * 19)["status"], "NOT_MEASURED")
        self.assertEqual(av_sync_verdict([-50, 50] * 10)["status"], "PASS")
        self.assertEqual(av_sync_verdict([150] * 20)["status"], "FAIL")

    def test_invalid_samples_raise(self):
        with self.assertRaises(ValueError):
            interruption_verdict([float("nan")] * 10)

    def test_obs_checklist_states(self):
        self.assertEqual(obs_checklist_verdict({})["status"], "NOT_MEASURED")
        from src.live_gates import OBS_CHECKLIST
        done = {i: True for i, _ in OBS_CHECKLIST}
        self.assertEqual(obs_checklist_verdict(done)["status"], "PASS")
        done["takeover"] = False
        self.assertEqual(obs_checklist_verdict(done)["status"], "FAIL")

    def test_gate_table_all_not_measured_without_live(self):
        rows = gate_table(provider_env={})
        self.assertTrue(all(r["status"] == "NOT_MEASURED" for r in rows))


class SttFixtureTest(unittest.TestCase):
    def test_telugu_fixture_scoring(self):
        te = [f for f in STT_FIXTURES if f["id"] == "te-1"][0]
        self.assertEqual(score_transcript(te, "")["status"], "NOT_MEASURED")
        self.assertEqual(score_transcript(te, te["say"])["status"], "PASS")
        bad = score_transcript(te, "something else")
        self.assertEqual(bad["status"], "FAIL")
        self.assertTrue(bad["missing_tokens"])

    def test_fixtures_cover_te_hi_en_mix(self):
        langs = {f["lang"] for f in STT_FIXTURES}
        self.assertTrue({"en", "te", "hi", "te-en"} <= langs)


class DisclosureAndPipelineTest(unittest.TestCase):
    def test_tile_escapes_name_and_discloses(self):
        tile = disclosure_tile_html("<script>x</script>")
        self.assertNotIn("<script>x</script>", tile)
        self.assertIn("NOT A LIVE PERSON", tile)

    def test_runtime_system_prompt_imports(self):
        # Regression: pipeline used build_system_prompt/greeting unimported.
        runtime = TwinRuntime(Config.from_env({}), platform="test")
        self.assertIn("disclosed AI", runtime.system_prompt())


if __name__ == "__main__":
    unittest.main()
