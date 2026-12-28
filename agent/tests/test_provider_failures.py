"""Provider failure tests: quota / timeout / rejection / reconnect.

Mocks only - no live provider, no credits. Covers the classifier,
reconnect backoff (avatar start), LLM fallback construction for
both primaries, TTS provider selection, and disclosure playback
failure staying fail-closed.
"""
import asyncio
import tempfile
import unittest
from types import SimpleNamespace

from src.config import Config
from src.main import run_session
from src.pipeline import TwinRuntime, _build_llm, _build_tts
from src.provider_resilience import (
    QUOTA, REJECTED, TIMEOUT, TRANSIENT, UNKNOWN,
    classify_provider_error, failover_worthwhile,
    retry_same_provider, retry_with_reconnect)


class ProviderError(Exception):
    def __init__(self, message="", status_code=None):
        super().__init__(message)
        self.status_code = status_code


class RateLimitError(Exception):
    pass


class ClassifyTests(unittest.TestCase):
    def test_quota(self):
        for exc in (ProviderError(status_code=429),
                    ProviderError(status_code=402),
                    ProviderError("insufficient_quota"),
                    ProviderError("credits exhausted"),
                    RateLimitError("slow down")):
            self.assertEqual(classify_provider_error(exc), QUOTA, exc)
            self.assertFalse(retry_same_provider(QUOTA))
            self.assertTrue(failover_worthwhile(QUOTA))

    def test_timeout(self):
        for exc in (TimeoutError(), asyncio.TimeoutError(),
                    ProviderError(status_code=408),
                    ProviderError(status_code=504),
                    ProviderError("request timed out")):
            self.assertEqual(classify_provider_error(exc), TIMEOUT, exc)
            self.assertTrue(retry_same_provider(TIMEOUT))

    def test_rejection(self):
        for exc in (ProviderError(status_code=401),
                    ProviderError(status_code=403),
                    ProviderError(status_code=400),
                    ProviderError(status_code=422),
                    ProviderError("invalid api key")):
            self.assertEqual(classify_provider_error(exc), REJECTED, exc)
            self.assertFalse(retry_same_provider(REJECTED))
            self.assertTrue(failover_worthwhile(REJECTED))

    def test_transient_reconnect(self):
        for exc in (ConnectionError("reset"), BrokenPipeError(),
                    ProviderError(status_code=500),
                    ProviderError(status_code=503),
                    ProviderError("websocket closed")):
            self.assertEqual(classify_provider_error(exc), TRANSIENT,
                             exc)
            self.assertTrue(retry_same_provider(TRANSIENT))

    def test_unknown_fails_fast(self):
        kind = classify_provider_error(ValueError("something odd"))
        self.assertEqual(kind, UNKNOWN)
        self.assertFalse(retry_same_provider(kind))
        self.assertFalse(failover_worthwhile(kind))


class RetryReconnectTests(unittest.TestCase):
    def test_reconnect_succeeds_after_transient_failures(self):
        attempts, delays = [], []

        async def operation():
            attempts.append(1)
            if len(attempts) < 3:
                raise ConnectionError("connection reset")
            return "connected"

        async def sleeper(delay):
            delays.append(delay)

        result = asyncio.run(retry_with_reconnect(
            operation, label="mock provider", max_attempts=3,
            base_delay_s=0.1, sleeper=sleeper))
        self.assertEqual(result, "connected")
        self.assertEqual(len(attempts), 3)
        self.assertEqual(len(delays), 2)  # exponential backoff + jitter
        self.assertTrue(0.05 <= delays[0] <= 0.15)
        self.assertTrue(0.1 <= delays[1] <= 0.3)

    def test_quota_and_rejection_never_retried(self):
        for exc in (ProviderError(status_code=429),
                    ProviderError(status_code=402),
                    ProviderError(status_code=401)):
            attempts = []

            async def operation(exc=exc):
                attempts.append(1)
                raise exc

            with self.assertRaises(ProviderError):
                asyncio.run(retry_with_reconnect(
                    operation, max_attempts=3,
                    sleeper=lambda _d: asyncio.sleep(0)))
            self.assertEqual(len(attempts), 1, exc)

    def test_timeout_retried_then_raises(self):
        attempts = []

        async def operation():
            attempts.append(1)
            raise TimeoutError()

        with self.assertRaises(TimeoutError):
            asyncio.run(retry_with_reconnect(
                operation, max_attempts=2, base_delay_s=0,
                sleeper=lambda _d: asyncio.sleep(0)))
        self.assertEqual(len(attempts), 2)


class FakeLLM:
    def __init__(self, **kwargs):
        self.kwargs = kwargs


class FakeFallbackAdapter:
    def __init__(self, llms, **kwargs):
        self.llms = llms
        self.kwargs = kwargs


def fake_openai():
    return SimpleNamespace(LLM=FakeLLM)


def fake_lk_llm():
    return SimpleNamespace(FallbackAdapter=FakeFallbackAdapter)


class LlmFallbackConstructionTests(unittest.TestCase):
    def test_groq_primary_falls_back_to_openrouter(self):
        config = Config(llm_provider="groq", groq_api_key="g-key",
                        llm_api_key="o-key",
                        llm_base_url="https://openrouter.ai/api/v1")
        llm = _build_llm(config, fake_openai(), fake_lk_llm())
        self.assertIsInstance(llm, FakeFallbackAdapter)
        self.assertIn("groq.com", llm.llms[0].kwargs["base_url"])
        self.assertIn("openrouter", llm.llms[1].kwargs["base_url"])
        self.assertEqual(llm.kwargs["max_retry_per_llm"], 0)
        self.assertEqual(llm.kwargs["attempt_timeout"], 4.0)
        self.assertFalse(llm.kwargs["retry_on_chunk_sent"])

    def test_openrouter_primary_falls_back_to_groq(self):
        config = Config(llm_provider="openrouter",
                        llm_api_key="o-key", groq_api_key="g-key")
        llm = _build_llm(config, fake_openai(), fake_lk_llm())
        self.assertIsInstance(llm, FakeFallbackAdapter)
        self.assertEqual(llm.llms[0].kwargs["api_key"], "o-key")
        self.assertIn("groq.com", llm.llms[1].kwargs["base_url"])

    def test_no_second_key_no_invented_fallback(self):
        for config in (Config(llm_provider="groq",
                              groq_api_key="g-key"),
                       Config(llm_provider="openrouter",
                              llm_api_key="o-key")):
            llm = _build_llm(config, fake_openai(), fake_lk_llm())
            self.assertIsInstance(llm, FakeLLM)


class TtsSelectionTests(unittest.TestCase):
    def test_tts_provider_selection_with_mocks(self):
        calls = []

        def make(name):
            def factory(**kwargs):
                calls.append((name, kwargs))
                return name
            return SimpleNamespace(TTS=factory)

        cartesia, deepgram = make("cartesia"), make("deepgram")
        self.assertEqual(
            _build_tts(Config(tts_provider="cartesia",
                              cartesia_voice_id="v1",
                              cartesia_api_key="c-key"),
                       cartesia, deepgram),
            "cartesia")
        self.assertEqual(
            _build_tts(Config(tts_provider="deepgram",
                              deepgram_api_key="d-key"),
                       cartesia, deepgram),
            "deepgram")
        self.assertEqual([name for name, _ in calls],
                         ["cartesia", "deepgram"])


class FakeSession:
    def __init__(self):
        self.handlers = {}
        self.started = False

    def on(self, event, handler):
        self.handlers[event] = handler

    async def start(self, agent=None, room=None):
        self.started = True
        self.handlers["close"](SimpleNamespace(reason="done"))

    async def aclose(self):
        pass


class FakeAvatar:
    """Avatar provider mock: fails `failures` times, then connects."""

    def __init__(self, failures):
        self.failures = list(failures)
        self.attempts = 0

    async def start(self, session, room=None):
        self.attempts += 1
        if self.failures:
            raise self.failures.pop(0)


def fake_runtime():
    return SimpleNamespace(
        finish=lambda: None,
        check_live_limits=lambda participants=None: None,
        consume_external_takeover_ack=lambda: None)


class AvatarStartFailureTests(unittest.TestCase):
    def _run(self, avatar):
        session = FakeSession()
        ctx = SimpleNamespace(room=SimpleNamespace(
            remote_participants={}, on=lambda *a: None))
        asyncio.run(run_session(
            session, avatar, ctx, fake_runtime(), object(),
            reserved_minutes=1, consent_poll_interval_s=0.01,
            avatar_start_attempts=3, provider_retry_base_delay_s=0,
            provider_retry_sleeper=lambda _d: asyncio.sleep(0)))
        return session

    def test_avatar_reconnects_after_transient_failure(self):
        avatar = FakeAvatar([ConnectionError("websocket closed"),
                             ProviderError(status_code=503)])
        session = self._run(avatar)
        self.assertEqual(avatar.attempts, 3)
        self.assertTrue(session.started)

    def test_avatar_quota_fails_fast_session_never_starts(self):
        avatar = FakeAvatar([ProviderError(status_code=402)])
        session = FakeSession()
        ctx = SimpleNamespace(room=SimpleNamespace(
            remote_participants={}, on=lambda *a: None))
        with self.assertRaises(ProviderError):
            asyncio.run(run_session(
                session, avatar, ctx, fake_runtime(), object(),
                reserved_minutes=1, consent_poll_interval_s=0.01,
                avatar_start_attempts=3,
                provider_retry_base_delay_s=0,
                provider_retry_sleeper=lambda _d: asyncio.sleep(0)))
        self.assertEqual(avatar.attempts, 1)
        self.assertFalse(session.started)

    def test_avatar_rejection_fails_fast(self):
        avatar = FakeAvatar([ProviderError(status_code=401)])
        with self.assertRaises(ProviderError):
            self._run(avatar)
        self.assertEqual(avatar.attempts, 1)


class DisclosureProviderFailureTests(unittest.TestCase):
    def test_disclosure_say_failure_stays_blocked(self):
        with tempfile.TemporaryDirectory() as tmp:
            runtime = TwinRuntime(Config(consent_required=False,
                                         sessions_dir=tmp))

            async def failing_say(_text):
                raise ProviderError("tts quota", status_code=429)

            confirmed = asyncio.run(
                runtime.deliver_disclosure(failing_say))
            self.assertFalse(confirmed)
            self.assertTrue(runtime.conversation_blocked())
            self.assertFalse(runtime.notes.disclosure_given)


if __name__ == "__main__":
    unittest.main()
