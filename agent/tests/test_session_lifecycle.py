"""Entrypoint lifecycle: finish/watchdog/latency must survive the meeting.

Regression (live session 2026-12-27): AgentSession.start() returns as
soon as the session is running, so the old entrypoint finally-block ran
immediately - notes/ledger closed at session start, watchdog cancelled,
later latency metrics lost, and no per-turn latency lines in worker.log.
run_session() must wait for the session "close" event, keep the watchdog
armed for the reserved minutes, and finish exactly once at real end.
"""
import asyncio
import logging
import unittest
from types import SimpleNamespace

from src.latency import LatencyTracker
from src.main import run_session
from src.pipeline import attach_latency_metrics


class FakeSession:
    """Minimal AgentSession stand-in: on/emit, start, aclose -> close."""

    def __init__(self):
        self.handlers = {}
        self.started = False
        self.closed = False
        self.order = []

    def on(self, event, handler):
        self.handlers.setdefault(event, []).append(handler)

    def emit(self, event, payload=None):
        for handler in self.handlers.get(event, []):
            handler(payload)

    async def start(self, agent=None, room=None):
        self.started = True
        self.order.append("session.start")
        # Real SDK returns here while the meeting continues.

    async def aclose(self):
        self.closed = True
        self.emit("close", SimpleNamespace(reason="user_initiated"))


class FakeAvatar:
    def __init__(self, session):
        self.session = session

    async def start(self, session, room=None):
        session.order.append("avatar.start")


class FakeCtx:
    def __init__(self):
        self.room = SimpleNamespace(name="test-room")
        self.shutdown_callbacks = []

    def add_shutdown_callback(self, callback):
        self.shutdown_callbacks.append(callback)


class FakeRuntime:
    def __init__(self):
        self.finish_calls = 0
        self.latency = LatencyTracker()

    def finish(self):
        self.finish_calls += 1


class TestRunSessionLifecycle(unittest.IsolatedAsyncioTestCase):
    async def test_finish_not_called_before_close(self):
        session, ctx, runtime = FakeSession(), FakeCtx(), FakeRuntime()
        task = asyncio.create_task(run_session(
            session, FakeAvatar(session), ctx, runtime, agent=object(),
            reserved_minutes=60))
        await asyncio.sleep(0.05)
        self.assertTrue(session.started)
        self.assertEqual(session.order, ["avatar.start", "session.start"])
        self.assertFalse(task.done(), "entrypoint returned while session live")
        self.assertEqual(runtime.finish_calls, 0,
                         "notes/ledger closed before session end")

        session.emit("close", SimpleNamespace(
            reason=SimpleNamespace(value="participant_disconnected")))
        await asyncio.wait_for(task, timeout=2)
        self.assertEqual(runtime.finish_calls, 1)

    async def test_watchdog_cap_ends_session_and_finishes_once(self):
        session, ctx, runtime = FakeSession(), FakeCtx(), FakeRuntime()
        # 0.001 minutes = 60 ms reserved allowance.
        await asyncio.wait_for(run_session(
            session, FakeAvatar(session), ctx, runtime, agent=object(),
            reserved_minutes=0.001), timeout=5)
        self.assertTrue(session.closed, "watchdog did not end the session")
        self.assertEqual(runtime.finish_calls, 1)

    async def test_job_shutdown_callback_unblocks_entrypoint(self):
        session, ctx, runtime = FakeSession(), FakeCtx(), FakeRuntime()
        task = asyncio.create_task(run_session(
            session, FakeAvatar(session), ctx, runtime, agent=object(),
            reserved_minutes=60))
        await asyncio.sleep(0.05)
        self.assertEqual(len(ctx.shutdown_callbacks), 1)
        await ctx.shutdown_callbacks[0]("worker draining")
        await asyncio.wait_for(task, timeout=2)
        self.assertEqual(runtime.finish_calls, 1)

    async def test_start_failure_still_finishes_once(self):
        session, ctx, runtime = FakeSession(), FakeCtx(), FakeRuntime()

        async def boom(agent=None, room=None):
            raise RuntimeError("provider unavailable")

        session.start = boom
        with self.assertRaises(RuntimeError):
            await run_session(session, FakeAvatar(session), ctx, runtime,
                              agent=object(), reserved_minutes=60)
        self.assertEqual(runtime.finish_calls, 1)


class TestTurnLatencyLogLine(unittest.TestCase):
    def _capture(self):
        records = []

        class Handler(logging.Handler):
            def emit(self, record):
                records.append(record.getMessage())

        logger = logging.getLogger("ai-twin-agent")
        handler = Handler(level=logging.INFO)
        old_level = logger.level
        logger.setLevel(logging.INFO)
        logger.addHandler(handler)
        self.addCleanup(logger.removeHandler, handler)
        self.addCleanup(logger.setLevel, old_level)
        return records

    def test_latency_line_logged_ms_only(self):
        records = self._capture()
        session, runtime = FakeSession(), FakeRuntime()
        attach_latency_metrics(session, runtime)
        item = SimpleNamespace(
            role="assistant", text_content="secret transcript words",
            metrics={"e2e_latency": 0.82, "llm_node_ttft": 0.3})
        session.emit("conversation_item_added", SimpleNamespace(item=item))
        lines = [r for r in records if "turn latency" in r]
        self.assertEqual(lines, ["turn latency e2e_ms=820.0 turn=1 "
                                 "llm_ttft_ms=300.0 tts_ttfb_ms=-1.0 "
                                 "playback_ms=-1.0"])
        self.assertNotIn("secret transcript", " ".join(records))
        self.assertEqual(runtime.latency.sdk_totals_ms, [820.0])

    def test_no_latency_line_for_unmeasured_or_user_turns(self):
        records = self._capture()
        session, runtime = FakeSession(), FakeRuntime()
        attach_latency_metrics(session, runtime)
        for item in (
                SimpleNamespace(role="assistant", metrics=None),
                SimpleNamespace(role="assistant", metrics={"e2e_latency": -1}),
                SimpleNamespace(role="user", metrics={"e2e_latency": 0.5})):
            session.emit("conversation_item_added",
                         SimpleNamespace(item=item))
        self.assertEqual([r for r in records if "turn latency" in r], [])
        self.assertEqual(runtime.latency.sdk_totals_ms, [])


if __name__ == "__main__":
    unittest.main()


class PickleTests(unittest.TestCase):
    def test_entrypoint_and_prewarm_picklable(self):
        # Job pool uses forkserver: local functions crash live dispatch.
        import pickle
        from src.main import entrypoint, prewarm
        pickle.dumps(entrypoint)
        pickle.dumps(prewarm)
