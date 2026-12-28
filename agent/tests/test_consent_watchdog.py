"""Consent revocation must end a live session immediately.

Audit 2026-12-27 (stream C): consent was only re-checked per user turn
(TwinRuntime.handle_user_text -> check_live_limits), so revoking consent
during silence left the avatar/session running until the reserved-minutes
watchdog fired. run_session() now polls consent/cost limits every 2s
(injectable interval) and ends the session on ConsentError /
CostCapExceeded without waiting for a turn or a close event.
"""
import asyncio
import inspect
import unittest
from types import SimpleNamespace

from src.consent import ConsentError
from src.cost import CostCapExceeded
from src.main import CONSENT_POLL_INTERVAL_S, run_session

POLL_S = 0.01  # fast polls for tests; production default is 2s


class FakeSession:
    """AgentSession stand-in; aclose optionally emits the close event."""

    def __init__(self, emit_close_on_aclose=True):
        self.handlers = {}
        self.started = False
        self.aclose_calls = 0
        self.emit_close_on_aclose = emit_close_on_aclose

    def on(self, event, handler):
        self.handlers.setdefault(event, []).append(handler)

    def emit(self, event, payload=None):
        for handler in self.handlers.get(event, []):
            handler(payload)

    async def start(self, agent=None, room=None):
        self.started = True

    async def aclose(self):
        self.aclose_calls += 1
        if self.emit_close_on_aclose:
            self.emit("close", SimpleNamespace(reason="user_initiated"))


class FakeAvatar:
    async def start(self, session, room=None):
        pass


class FakeCtx:
    def __init__(self):
        self.room = SimpleNamespace(name="test-room")
        self.shutdown_callbacks = []

    def add_shutdown_callback(self, callback):
        self.shutdown_callbacks.append(callback)


class FakeRuntime:
    """check_live_limits passes `fail_after` times, then raises `error`."""

    def __init__(self, fail_after=None, error=None):
        self.finish_calls = 0
        self.check_calls = 0
        self.fail_after = fail_after
        self.error = error or ConsentError("meeting consent was revoked")

    def check_live_limits(self):
        self.check_calls += 1
        if self.fail_after is not None and self.check_calls > self.fail_after:
            raise self.error

    def finish(self):
        self.finish_calls += 1


class TestConsentWatchdog(unittest.IsolatedAsyncioTestCase):
    async def _run(self, session, runtime, reserved_minutes=60):
        await asyncio.wait_for(run_session(
            session, FakeAvatar(), FakeCtx(), runtime, agent=object(),
            reserved_minutes=reserved_minutes,
            consent_poll_interval_s=POLL_S), timeout=5)

    def test_default_poll_interval_is_two_seconds(self):
        self.assertEqual(CONSENT_POLL_INTERVAL_S, 2.0)
        default = inspect.signature(run_session).parameters[
            "consent_poll_interval_s"].default
        self.assertEqual(default, 2.0)

    async def test_revocation_ends_session_without_a_turn(self):
        session = FakeSession()
        runtime = FakeRuntime(fail_after=2)  # revoked on 3rd poll
        await self._run(session, runtime)
        self.assertTrue(session.started)
        self.assertEqual(session.aclose_calls, 1,
                         "revocation did not end the session")
        self.assertEqual(runtime.finish_calls, 1)
        self.assertGreaterEqual(runtime.check_calls, 3)

    async def test_cost_cap_breach_ends_session(self):
        session = FakeSession()
        runtime = FakeRuntime(
            fail_after=0, error=CostCapExceeded("session cap reached"))
        await self._run(session, runtime)
        self.assertEqual(session.aclose_calls, 1)
        self.assertEqual(runtime.finish_calls, 1)

    async def test_revocation_ends_even_without_close_event(self):
        # aclose() that never emits "close" must not hang the entrypoint.
        session = FakeSession(emit_close_on_aclose=False)
        runtime = FakeRuntime(fail_after=0)
        await self._run(session, runtime)
        self.assertEqual(session.aclose_calls, 1)
        self.assertEqual(runtime.finish_calls, 1)

    async def test_valid_consent_keeps_session_alive_until_close(self):
        session, runtime = FakeSession(), FakeRuntime(fail_after=None)
        task = asyncio.create_task(run_session(
            session, FakeAvatar(), FakeCtx(), runtime, agent=object(),
            reserved_minutes=60, consent_poll_interval_s=POLL_S))
        await asyncio.sleep(0.1)  # ~10 polls, all passing
        self.assertFalse(task.done(), "valid consent ended the session")
        self.assertEqual(session.aclose_calls, 0)
        self.assertGreaterEqual(runtime.check_calls, 3)
        self.assertEqual(runtime.finish_calls, 0)
        session.emit("close", SimpleNamespace(
            reason=SimpleNamespace(value="participant_disconnected")))
        await asyncio.wait_for(task, timeout=2)
        self.assertEqual(runtime.finish_calls, 1)

    async def test_consent_store_fallback_when_no_check_live_limits(self):
        calls = []

        class Store:
            def require(self, subject, scope):
                calls.append((subject, scope))
                if scope == "notes":
                    raise ConsentError("notes consent was revoked")

        class StoreOnlyRuntime:
            consent_store = Store()
            consent_subject = "client-1"

            def __init__(self):
                self.finish_calls = 0

            def finish(self):
                self.finish_calls += 1

        session, runtime = FakeSession(), StoreOnlyRuntime()
        await self._run(session, runtime)
        self.assertEqual(calls, [("client-1", "meeting"),
                                 ("client-1", "notes")])
        self.assertEqual(session.aclose_calls, 1)
        self.assertEqual(runtime.finish_calls, 1)

    async def test_runtime_without_any_consent_check_still_works(self):
        # Legacy lifecycle fakes expose neither check_live_limits nor a
        # consent store; run_session must behave exactly as before.
        class BareRuntime:
            def __init__(self):
                self.finish_calls = 0

            def finish(self):
                self.finish_calls += 1

        session, runtime = FakeSession(), BareRuntime()
        task = asyncio.create_task(run_session(
            session, FakeAvatar(), FakeCtx(), runtime, agent=object(),
            reserved_minutes=60, consent_poll_interval_s=POLL_S))
        await asyncio.sleep(0.05)
        self.assertFalse(task.done())
        session.emit("close", SimpleNamespace(reason="user_initiated"))
        await asyncio.wait_for(task, timeout=2)
        self.assertEqual(runtime.finish_calls, 1)

    async def test_unexpected_check_error_ends_session_fail_closed(self):
        # Audit #3: unverifiable consent is not consent. An unexpected
        # check failure ends the session on the first poll instead of
        # continuing to run unguarded.
        class FlakyRuntime(FakeRuntime):
            def check_live_limits(self):
                self.check_calls += 1
                raise RuntimeError("transient store read glitch")

        session, runtime = FakeSession(), FlakyRuntime()
        with self.assertLogs("ai-twin-agent", level="ERROR"):
            await self._run(session, runtime)
        self.assertEqual(session.aclose_calls, 1,
                         "unexpected consent error did not end session")
        self.assertEqual(runtime.check_calls, 1)
        self.assertEqual(runtime.finish_calls, 1)

    async def test_start_failure_still_finishes_once(self):
        session, runtime = FakeSession(), FakeRuntime(fail_after=None)

        async def boom(agent=None, room=None):
            raise RuntimeError("provider unavailable")

        session.start = boom
        with self.assertRaises(RuntimeError):
            await self._run(session, runtime)
        self.assertEqual(runtime.finish_calls, 1)

    async def test_non_positive_poll_interval_rejected(self):
        with self.assertRaises(ValueError):
            await run_session(FakeSession(), FakeAvatar(), FakeCtx(),
                              FakeRuntime(), agent=object(),
                              reserved_minutes=60,
                              consent_poll_interval_s=0)


if __name__ == "__main__":
    unittest.main()
