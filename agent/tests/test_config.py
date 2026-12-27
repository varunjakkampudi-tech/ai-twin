import unittest

from src.config import Config, ConfigError, merge_env


class TestConfig(unittest.TestCase):
    def test_defaults(self):
        cfg = Config.from_env({})
        self.assertEqual(cfg.max_session_minutes, 60)
        self.assertEqual(cfg.latency_budget_ms, 1000)
        self.assertEqual(cfg.languages, ("en", "te", "hi"))

    def test_missing_live_keys_listed(self):
        missing = Config.from_env({}).missing_for_live()
        self.assertIn("SIMLI_API_KEY", missing)
        self.assertIn("LIVEKIT_URL", missing)
        self.assertIn("NOTES_ENCRYPTION_KEY", missing)
        with self.assertRaises(ConfigError):
            Config.from_env({}).require_live()

    def test_full_env_passes(self):
        env = {k: "x" for k in [
            "LIVEKIT_URL", "LIVEKIT_API_KEY", "LIVEKIT_API_SECRET",
            "SIMLI_API_KEY", "SIMLI_FACE_ID", "DEEPGRAM_API_KEY",
            "CARTESIA_API_KEY", "CARTESIA_VOICE_ID", "LLM_API_KEY"]}
        env["LIVEKIT_URL"] = "wss://example.livekit.cloud"
        import base64
        env["NOTES_ENCRYPTION_KEY"] = base64.b64encode(b"k" * 32).decode()
        Config.from_env(env).require_live()  # no raise

    def test_merge_env_empty_shell_never_masks_env_file(self):
        file_env = {"DEEPGRAM_API_KEY": "from-file", "LIVEKIT_REGION": "us"}
        merged = merge_env(file_env, {"DEEPGRAM_API_KEY": "",
                                      "LIVEKIT_REGION": "  ",
                                      "SIMLI_FACE_ID": "from-shell"})
        self.assertEqual(merged["DEEPGRAM_API_KEY"], "from-file")
        self.assertEqual(merged["LIVEKIT_REGION"], "us")
        self.assertEqual(merged["SIMLI_FACE_ID"], "from-shell")
        # Non-empty shell value still wins over the file.
        self.assertEqual(
            merge_env(file_env, {"DEEPGRAM_API_KEY": "shell"})["DEEPGRAM_API_KEY"],
            "shell")

    def test_invalid_caps_rejected(self):
        with self.assertRaises(ConfigError):
            Config.from_env({"MAX_SESSION_MINUTES": "abc"})
        with self.assertRaises(ConfigError):
            Config.from_env({"MAX_SESSION_MINUTES": "0"})
        with self.assertRaises(ConfigError):
            Config.from_env({"MAX_SESSION_MINUTES": "300", "MAX_MONTHLY_MINUTES": "200"})


if __name__ == "__main__":
    unittest.main()
