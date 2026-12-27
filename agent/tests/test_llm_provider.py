import unittest

from src.config import Config, ConfigError


class LlmProviderTests(unittest.TestCase):
    def test_default_openrouter(self):
        cfg = Config.from_env({})
        self.assertEqual(cfg.llm_provider, "openrouter")
        self.assertIn("LLM_API_KEY", cfg.missing_for_live())

    def test_groq_provider_requires_groq_key(self):
        cfg = Config.from_env({"LLM_PROVIDER": "groq"})
        self.assertEqual(cfg.llm_provider, "groq")
        self.assertIn("GROQ_API_KEY", cfg.missing_for_live())
        self.assertNotIn("LLM_API_KEY", cfg.missing_for_live())

    def test_groq_model_env(self):
        cfg = Config.from_env({"LLM_PROVIDER": "groq",
                               "GROQ_MODEL": "openai/gpt-oss-120b"})
        self.assertEqual(cfg.groq_model, "openai/gpt-oss-120b")

    def test_unknown_provider_rejected(self):
        with self.assertRaises(ConfigError):
            Config.from_env({"LLM_PROVIDER": "bogus"})


if __name__ == "__main__":
    unittest.main()
