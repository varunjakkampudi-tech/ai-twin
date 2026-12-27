"""Audit #3 (agent): credit counting point, consent fail-closed,
reservation cleanup, human takeover, backend sync. Offline only:
fakes everywhere, no SDK session, no network, no credits spent.
"""
import asyncio
import json
import tempfile
import unittest
import urllib.error
from types import SimpleNamespace
from unittest import mock

import src.main as main_module
from src.backend_sync import BackendSyncClient
from src.config import Config, ConfigError
from src.credits import CreditMeter
from src.language import TTS_LANGUAGE_NOTICE
from src.main import (handle_takeover_packet, parse_takeover_message,
                      register_takeover_handler, run_after_reservation,
                      run_session)
from src.pipeline import (HumanTakeoverError, TwinRuntime,
                          guard_tts_text_stream)


def make_runtime(**kwargs):
    kwargs.setdefault("operator_identities", ("operator-1",))
    return TwinRuntime(Config(consent_required=False, **kwargs))


def op_packet(kind):
    """Control packet from the authorised operator participant."""
    return SimpleNamespace(
        data=json.dumps({"type": kind}).encode(),
        participant=SimpleNamespace(identity="operator-1", metadata=""))


async def collect(chunks, runtime):
    async def stream():
        for chunk in chunks:
            yield chunk
    return [c async for c in guard_tts_text_stream(stream(), runtime)]


class TestCreditMeterChunkApi(unittest.TestCase):
    def test_chunks_are_one_turn_with_internal_whitespace(self):
        meter = CreditMeter()
        with meter.stream():
            meter.record_chunk("Hello ")
            meter.record_chunk("world")
            meter.record_chunk(" again. ")
        self.assertEqual(meter.spoken_chars, len("Hello world again."))
        self.assertEqual(meter.turns, 1)

    def test_empty_stream_and_whitespace_count_nothing(self):
        meter = CreditMeter()
        with meter.stream():
            meter.record_chunk("")
            meter.record_chunk("   ")
        self.assertEqual((meter.spoken_chars, meter.turns), (0, 0))

    def test_record_legacy_and_bare_chunk_each_one_turn(self):
        meter = CreditMeter()
        meter.record("hello world!")
        meter.record_chunk("again")
        self.assertEqual(meter.turns, 2)
        self.assertEqual(meter.spoken_chars, 12 + 5)

    def test_interleaved_streams_keep_separate_state(self):
        meter = CreditMeter()
        first = meter.begin_stream()
        second = meter.begin_stream()
        meter.record_chunk("Hello ", first)
        meter.record_chunk("Other ", second)
        meter.record_chunk("world.", first)
        meter.record_chunk("reply.", second)
        meter.end_stream(first)
        meter.end_stream(second)
        self.assertEqual(meter.spoken_chars,
                         len("Hello world.") + len("Other reply."))
        self.assertEqual(meter.turns, 2)

    def test_warn_exactly_once_across_chunks(self):
        meter = CreditMeter(warn_at=10)
        with meter.stream():
            meter.record_chunk("hello ")
            self.assertFalse(meter.should_warn())
            meter.record_chunk("world!")
            self.assertTrue(meter.should_warn())
            self.assertFalse(meter.should_warn())


class TestGuardCreditCounting(unittest.IsolatedAsyncioTestCase):
    async def test_streamed_chunks_counted_once_not_per_chunk(self):
        rt = make_runtime()
        out = await collect(["Hello ", "world", " again."], rt)
        self.assertEqual(out, ["Hello ", "world", " again."])
        self.assertEqual(rt.credits.spoken_chars,
                         len("Hello world again."))
        self.assertEqual(rt.credits.turns, 1)
        await collect(["Next."], rt)
        self.assertEqual(rt.credits.turns, 2)

    async def test_handle_agent_text_does_not_count(self):
        # Canned/disclosure text passes handle_agent_text AND the TTS
        # stream; counting in both was the double-count defect.
        rt = make_runtime()
        safe = rt.handle_agent_text("Hello world.")
        self.assertEqual(rt.credits.spoken_chars, 0)
        await collect([safe], rt)
        self.assertEqual(rt.credits.spoken_chars, len("Hello world."))
        self.assertEqual(rt.credits.turns, 1)

    async def test_canned_reply_counted_once_at_tts(self):
        rt = make_runtime()
        canned = rt.handle_user_text(
            "What is your company revenue last year?")
        self.assertTrue(canned)
        self.assertEqual(rt.credits.spoken_chars, 0)
        await collect([rt.handle_agent_text(canned)], rt)
        self.assertEqual(rt.credits.spoken_chars, len(canned.strip()))
        self.assertEqual(rt.credits.turns, 1)

    async def test_disclosure_counted_once_at_tts(self):
        rt = make_runtime()
        seen = {}

        class Handle:
            interrupted = False

            async def wait_for_playout(self):
                pass

            def exception(self):
                return None

        def say(text):
            seen["text"] = text
            # session.say() text reaches TTS through the same guard.
            asyncio.get_running_loop().create_task(collect([text], rt))
            return Handle()

        self.assertTrue(await rt.deliver_disclosure(say))
        await asyncio.sleep(0.05)
        self.assertEqual(rt.credits.spoken_chars,
                         len(seen["text"].strip()))
        self.assertEqual(rt.credits.turns, 1)

    async def test_suppressed_before_disclosure_not_counted(self):
        rt = make_runtime()
        rt.arm_disclosure_gate()
        out = await collect(["Secret speech."], rt)
        self.assertEqual(out, [])
        self.assertEqual((rt.credits.spoken_chars, rt.credits.turns),
                         (0, 0))

    async def test_substituted_notice_counted_as_spoken(self):
        rt = TwinRuntime(Config(consent_required=False,
                                tts_provider="deepgram"))
        rt.reply_language = "te"
        out = await collect(["సరే. ", "మీకు ఎలా సహాయం చేయగలను? "], rt)
        self.assertEqual(len(out), 1)
        self.assertIn(TTS_LANGUAGE_NOTICE, out[0])
        # Counted as the English notice actually spoken, never the
        # suppressed Telugu script; second chunk suppressed, uncounted.
        self.assertEqual(rt.credits.spoken_chars, len(out[0].strip()))
        self.assertEqual(rt.credits.turns, 1)

    async def test_warn_once_across_streams(self):
        rt = make_runtime()
        rt.credits = CreditMeter(warn_at=5)
        with self.assertLogs("ai-twin-agent", level="WARNING") as logs:
            await collect(["hello world"], rt)
            await collect(["again and again"], rt)
        warnings = [line for line in logs.output
                    if "Credit estimate" in line]
        self.assertEqual(len(warnings), 1)


class FakeSession:
    def __init__(self):
        self.handlers = {}
        self.aclose_calls = 0
        self.interrupt_calls = []

    def on(self, event, handler):
        self.handlers.setdefault(event, []).append(handler)

    def emit(self, event, payload=None):
        for handler in self.handlers.get(event, []):
            handler(payload)

    async def start(self, agent=None, room=None):
        pass

    async def aclose(self):
        self.aclose_calls += 1
        self.emit("close", SimpleNamespace(reason="user_initiated"))

    def interrupt(self, force=False):
        self.interrupt_calls.append(force)
        return asyncio.sleep(0)


class FakeAvatar:
    async def start(self, session, room=None):
        pass


class FakeRoom:
    def __init__(self):
        self.handlers = {}
        self.remote_participants = {}
        self.published = []
        room = self

        class Local:
            async def publish_data(self, payload, reliable=True,
                                   topic=""):
                room.published.append((payload, reliable, topic))

        self.local_participant = Local()

    def on(self, event, handler):
        self.handlers.setdefault(event, []).append(handler)


class FakeCtx:
    def __init__(self, room=None):
        self.room = room or FakeRoom()
        self.proc = SimpleNamespace(userdata={})

    def add_shutdown_callback(self, callback):
        pass

    async def connect(self):
        pass


class TestConsentWatchdogFailClosed(unittest.IsolatedAsyncioTestCase):
    async def test_unexpected_exception_ends_session(self):
        class Runtime:
            def __init__(self):
                self.check_calls = 0
                self.finish_calls = 0
                self.takeover_active = False

            def check_live_limits(self, participants=None):
                self.check_calls += 1
                raise RuntimeError("store exploded")

            def finish(self):
                self.finish_calls += 1

        session, runtime = FakeSession(), Runtime()
        with self.assertLogs("ai-twin-agent", level="ERROR"):
            await asyncio.wait_for(run_session(
                session, FakeAvatar(), FakeCtx(), runtime,
                agent=object(), reserved_minutes=60,
                consent_poll_interval_s=0.01), timeout=5)
        self.assertEqual(session.aclose_calls, 1)
        self.assertEqual(runtime.check_calls, 1)
        self.assertEqual(runtime.finish_calls, 1)


class CountingRuntime:
    def __init__(self, finish_error=None):
        self.finish_calls = 0
        self.finish_error = finish_error

    def finish(self):
        self.finish_calls += 1
        if self.finish_error:
            raise self.finish_error
        return ()


class TestReservationCleanup(unittest.IsolatedAsyncioTestCase):
    async def test_exception_after_reservation_finishes_once(self):
        runtime = CountingRuntime()

        async def boom():
            raise RuntimeError("build failed")

        with self.assertLogs("ai-twin-agent", level="ERROR"):
            with self.assertRaises(RuntimeError):
                await run_after_reservation(runtime, boom)
        self.assertEqual(runtime.finish_calls, 1)

    async def test_sync_exception_in_factory_finishes_once(self):
        runtime = CountingRuntime()

        def boom():
            raise ValueError("attach failed")

        with self.assertLogs("ai-twin-agent", level="ERROR"):
            with self.assertRaises(ValueError):
                await run_after_reservation(runtime, boom)
        self.assertEqual(runtime.finish_calls, 1)

    async def test_success_paths_finish_exactly_once(self):
        # Operation that finishes itself (run_session's finally) ...
        runtime = CountingRuntime()

        async def self_finishing():
            runtime.finish()
            return "done"

        self.assertEqual(
            await run_after_reservation(runtime, self_finishing), "done")
        self.assertEqual(runtime.finish_calls, 1)
        # ... and one that never finishes still releases reservation.
        runtime = CountingRuntime()

        async def quiet():
            return 7

        self.assertEqual(await run_after_reservation(runtime, quiet), 7)
        self.assertEqual(runtime.finish_calls, 1)

    async def test_finish_failure_never_masks_original(self):
        runtime = CountingRuntime(finish_error=OSError("disk full"))

        async def boom():
            raise RuntimeError("original failure")

        with self.assertLogs("ai-twin-agent", level="ERROR"):
            with self.assertRaises(RuntimeError):
                await run_after_reservation(runtime, boom)
        self.assertEqual(runtime.finish_calls, 1)

    async def test_cancellation_finishes_once_and_reraises(self):
        runtime = CountingRuntime()

        async def hang():
            await asyncio.sleep(60)

        task = asyncio.create_task(run_after_reservation(runtime, hang))
        await asyncio.sleep(0.02)
        task.cancel()
        with self.assertLogs("ai-twin-agent", level="ERROR"):
            with self.assertRaises(asyncio.CancelledError):
                await task
        self.assertEqual(runtime.finish_calls, 1)

    async def _entrypoint_with(self, *, build=None, attach=None,
                               agent_factory=None, run=None):
        runtime = CountingRuntime()
        runtime.start = lambda participants=None: SimpleNamespace(
            minutes=5)
        patches = [
            mock.patch.object(main_module, "load_config",
                              return_value=Config()),
            mock.patch.object(main_module, "TwinRuntime",
                              return_value=runtime),
            mock.patch.object(
                main_module, "build_agent_session",
                side_effect=build or (lambda config, vad=None:
                                      (FakeSession(), FakeAvatar()))),
            mock.patch.object(main_module, "attach_latency_metrics",
                              side_effect=attach or (lambda s, r: None)),
            mock.patch.object(
                main_module, "make_agent_class",
                side_effect=agent_factory or (lambda r: (lambda: object()))),
        ]
        if run is not None:
            patches.append(mock.patch.object(
                main_module, "run_session", side_effect=run))
        for patcher in patches:
            patcher.start()
        try:
            await main_module.entrypoint(FakeCtx())
        except BaseException as exc:  # surfaced to the caller to assert
            runtime.entrypoint_error = exc
        finally:
            for patcher in patches:
                patcher.stop()
        return runtime

    async def test_entrypoint_build_attach_agent_failures(self):
        def fail(*args, **kwargs):
            raise RuntimeError("init failed")

        for kwargs in ({"build": fail}, {"attach": fail},
                       {"agent_factory": lambda r: fail}):
            with self.assertLogs("ai-twin-agent", level="ERROR"):
                runtime = await self._entrypoint_with(**kwargs)
            self.assertIsInstance(runtime.entrypoint_error, RuntimeError)
            self.assertEqual(runtime.finish_calls, 1, kwargs.keys())

    async def test_entrypoint_finish_counts(self):
        def fail(*args, **kwargs):
            raise RuntimeError("init failed")

        # Build failure: exactly one finish, original error surfaces.
        runtime = CountingRuntime()
        runtime.start = lambda participants=None: SimpleNamespace(
            minutes=5)
        with mock.patch.object(main_module, "load_config",
                               return_value=Config()), \
                mock.patch.object(main_module, "TwinRuntime",
                                  return_value=runtime), \
                mock.patch.object(main_module, "build_agent_session",
                                  side_effect=fail):
            with self.assertLogs("ai-twin-agent", level="ERROR"):
                with self.assertRaises(RuntimeError):
                    await main_module.entrypoint(FakeCtx())
        self.assertEqual(runtime.finish_calls, 1)

        # run_session that finishes in its finally then raises:
        # still exactly one finish overall.
        async def run_then_fail(session, avatar, ctx, rt, agent, minutes):
            rt.finish()
            raise RuntimeError("session died")

        with self.assertLogs("ai-twin-agent", level="ERROR"):
            runtime = await self._entrypoint_with(run=run_then_fail)
        self.assertIsInstance(runtime.entrypoint_error, RuntimeError)
        self.assertEqual(runtime.finish_calls, 1)
        # Success path finishes once (run_session double).
        async def run_ok(session, avatar, ctx, rt, agent, minutes):
            rt.finish()

        runtime = await self._entrypoint_with(run=run_ok)
        self.assertEqual(runtime.finish_calls, 1)


class TestHumanTakeover(unittest.IsolatedAsyncioTestCase):
    async def test_runtime_state_guard_and_user_turn(self):
        rt = make_runtime()
        self.assertFalse(rt.takeover_active)
        self.assertTrue(rt.set_takeover(True))
        self.assertFalse(rt.set_takeover(True))  # no change
        with self.assertRaises(HumanTakeoverError):
            rt.handle_user_text("What services do you offer?")
        out = await collect(["Agent speech."], rt)
        self.assertEqual(out, [])
        self.assertEqual(rt.credits.spoken_chars, 0)
        self.assertTrue(rt.set_takeover(False))
        out = await collect(["Agent speech."], rt)
        self.assertEqual(out, ["Agent speech."])
        self.assertEqual(rt.credits.turns, 1)

    def test_parse_takeover_message(self):
        self.assertEqual(parse_takeover_message(
            SimpleNamespace(data=b'{"type": "takeover"}')), "takeover")
        self.assertEqual(parse_takeover_message('{"type":"resume"}'),
                         "resume")
        self.assertEqual(parse_takeover_message({"type": "takeover"}),
                         "takeover")
        for bad in (b"not json", b'{"type": "takeover_ack"}',
                    b'{"type": "other"}', b"[1,2]", b"", None,
                    b'{"type": "takeover", "pad": "' + b"x" * 5000 + b'"}'):
            self.assertIsNone(parse_takeover_message(
                SimpleNamespace(data=bad)), bad)

    async def test_handler_takeover_resume_ack_interrupt(self):
        rt, session, room = make_runtime(), FakeSession(), FakeRoom()
        handled = await handle_takeover_packet(
            op_packet("takeover"),
            rt, session, room)
        self.assertTrue(handled)
        self.assertTrue(rt.takeover_active)
        self.assertEqual(session.interrupt_calls, [True])
        payload, reliable, topic = room.published[-1]
        ack = json.loads(payload)
        self.assertEqual(ack["type"], "takeover_ack")
        self.assertEqual(ack["state"], "takeover")
        self.assertTrue(reliable)
        self.assertEqual(topic, "takeover")

        handled = await handle_takeover_packet(
            op_packet("resume"),
            rt, session, room)
        self.assertTrue(handled)
        self.assertFalse(rt.takeover_active)
        self.assertEqual(session.interrupt_calls, [True])  # no new one
        self.assertEqual(json.loads(room.published[-1][0])["state"],
                         "resumed")

    async def test_handler_ignores_garbage_and_survives_failures(self):
        rt, room = make_runtime(), FakeRoom()

        class BrokenSession:
            def interrupt(self, force=False):
                raise RuntimeError("not running")

        self.assertFalse(await handle_takeover_packet(
            SimpleNamespace(data=b"hello"), rt, BrokenSession(), room))
        self.assertFalse(rt.takeover_active)
        self.assertEqual(room.published, [])
        # Interrupt failure: state still set, ack still published.
        with self.assertLogs("ai-twin-agent", level="WARNING"):
            self.assertTrue(await handle_takeover_packet(
                op_packet("takeover"),
                rt, BrokenSession(), room))
        self.assertTrue(rt.takeover_active)
        self.assertEqual(len(room.published), 1)
        # No publish capability: still handled, never raises.
        self.assertTrue(await handle_takeover_packet(
            op_packet("resume"),
            rt, object(), SimpleNamespace()))
        self.assertFalse(rt.takeover_active)

    async def test_register_and_run_session_wiring(self):
        rt, session, room = make_runtime(), FakeSession(), FakeRoom()
        self.assertTrue(register_takeover_handler(room, rt, session))
        handler = room.handlers["data_received"][0]
        handler(op_packet("takeover"))
        await asyncio.sleep(0.05)
        self.assertTrue(rt.takeover_active)
        rt.set_takeover(False)

        # run_session registers data_received before starting.
        session2, room2 = FakeSession(), FakeRoom()
        task = asyncio.create_task(run_session(
            session2, FakeAvatar(), FakeCtx(room2), rt, agent=object(),
            reserved_minutes=60, consent_poll_interval_s=0.01))
        await asyncio.sleep(0.05)
        self.assertIn("data_received", room2.handlers)
        room2.handlers["data_received"][0](
            op_packet("takeover"))
        await asyncio.sleep(0.05)
        self.assertTrue(rt.takeover_active)
        self.assertEqual(session2.interrupt_calls, [True])
        session2.emit("close", SimpleNamespace(reason="done"))
        await asyncio.wait_for(task, timeout=5)


class FakeResponse:
    def __init__(self, status=200):
        self.status = status
        self.closed = False

    def read(self):
        return b"{}"

    def close(self):
        self.closed = True


class RecordingOpener:
    def __init__(self, response=None, error=None):
        self.calls = []
        self.response = response or FakeResponse()
        self.error = error

    def __call__(self, request, timeout=None):
        self.calls.append((request, timeout))
        if self.error:
            raise self.error
        return self.response


def backend_client(opener, **kwargs):
    return BackendSyncClient(
        base_url="https://backend.example", api_token="sekret-token",
        session_id="sess/1", opener=opener, **kwargs)


class TestBackendSyncClient(unittest.TestCase):
    def test_post_event_request_shape(self):
        opener = RecordingOpener()
        client = backend_client(opener)
        self.assertTrue(client.configured)
        self.assertTrue(client.post_event(
            "session_finished", {"minutes_used": 3}))
        request, timeout = opener.calls[0]
        self.assertEqual(
            request.full_url,
            "https://backend.example/v1/sessions/sess%2F1/events")
        self.assertEqual(request.get_method(), "POST")
        self.assertEqual(timeout, 3.0)
        self.assertEqual(request.headers["Authorization"],
                         "Bearer sekret-token")
        self.assertEqual(request.headers["Content-type"],
                         "application/json")
        body = json.loads(request.data)
        self.assertEqual(body, {"type": "session_finished",
                                "payload": {"minutes_used": 3}})
        self.assertTrue(opener.response.closed)
        self.assertNotIn("sekret-token", repr(client))

    def test_post_note_and_disclosure_confirmed(self):
        opener = RecordingOpener()
        client = backend_client(opener)
        self.assertTrue(client.post_note({"requirements": ["site"]}))
        self.assertTrue(client.disclosure_confirmed(
            {"agent_session_id": "a1"}))
        note_req, _ = opener.calls[0]
        self.assertEqual(note_req.full_url,
                         "https://backend.example/v1/notes")
        note_body = json.loads(note_req.data)
        self.assertEqual(note_body["session_id"], "sess/1")
        self.assertIn("site", note_body["body"])
        self.assertTrue(note_body["title"])
        event_req, _ = opener.calls[1]
        self.assertTrue(event_req.full_url.endswith("/events"))
        self.assertEqual(json.loads(event_req.data)["type"],
                         "disclosure_playback_confirmed")

    def test_unconfigured_and_partial_never_call_opener(self):
        opener = RecordingOpener()
        for client in (BackendSyncClient(opener=opener),
                       BackendSyncClient(base_url="https://x.example",
                                         opener=opener),
                       BackendSyncClient(api_token="t",
                                         session_id="s", opener=opener)):
            self.assertFalse(client.configured)
            self.assertFalse(client.post_event("x"))
            self.assertFalse(client.post_note({}))
            self.assertFalse(client.disclosure_confirmed())
        self.assertEqual(opener.calls, [])
        self.assertTrue(BackendSyncClient(
            base_url="https://x.example").partially_configured)

    def test_failures_return_false_never_raise_no_secret_logs(self):
        cases = [
            RecordingOpener(error=OSError("down")),
            RecordingOpener(response=FakeResponse(status=500)),
            RecordingOpener(error=urllib.error.HTTPError(
                "https://backend.example/api", 401, "no", {}, None)),
        ]
        for opener in cases:
            client = backend_client(opener)
            with self.assertLogs("ai-twin-agent",
                                 level="WARNING") as logs:
                self.assertFalse(client.post_event("session_finished"))
            joined = "\n".join(logs.output)
            self.assertNotIn("sekret-token", joined)
            self.assertNotIn("backend.example", joined)

    def test_config_fields_and_url_safety(self):
        cfg = Config.from_env({
            "BACKEND_URL": "https://backend.example/v1/",
            "BACKEND_API_TOKEN": "t", "BACKEND_SESSION_ID": "s"})
        client = BackendSyncClient.from_config(cfg)
        self.assertTrue(client.configured)
        self.assertEqual(client.base_url, "https://backend.example/v1")
        cfg = Config.from_env({"BACKEND_URL": "http://localhost:8000"})
        self.assertEqual(cfg.backend_url, "http://localhost:8000")
        with self.assertRaises(ConfigError):
            Config.from_env({"BACKEND_URL": "http://backend.example"})
        with self.assertRaises(ConfigError):
            Config.from_env(
                {"BACKEND_URL": "https://user:pass@backend.example"})
        env_client = BackendSyncClient.from_env({
            "BACKEND_URL": "https://b.example", "BACKEND_API_TOKEN": "t",
            "BACKEND_SESSION_ID": "s"})
        self.assertTrue(env_client.configured)


class FakeBackend:
    def __init__(self, configured=True):
        self.configured = configured
        self.partially_configured = False
        self.calls = []

    def disclosure_confirmed(self, payload=None):
        self.calls.append(("disclosure_confirmed", payload))
        return True

    def post_note(self, note):
        self.calls.append(("post_note", note))
        return True

    def post_event(self, event_type, payload=None):
        self.calls.append(("post_event", event_type, payload))
        return True


class TestBackendRuntimeWiring(unittest.IsolatedAsyncioTestCase):
    async def test_disclosure_and_finish_sync_when_configured(self):
        backend = FakeBackend()
        with tempfile.TemporaryDirectory() as tmp:
            rt = TwinRuntime(
                Config(consent_required=False, sessions_dir=tmp),
                backend_sync=backend)

            class Handle:
                interrupted = False

                async def wait_for_playout(self):
                    pass

                def exception(self):
                    return None

            self.assertTrue(await rt.deliver_disclosure(
                lambda text: Handle()))
            self.assertEqual(backend.calls[0][0], "disclosure_confirmed")
            self.assertEqual(
                backend.calls[0][1]["agent_session_id"],
                rt.notes.session_id)
            paths = rt.finish()
            self.assertTrue(paths)
            kinds = [call[0] for call in backend.calls]
            self.assertEqual(
                kinds, ["disclosure_confirmed", "post_note",
                        "post_event"])
            event = backend.calls[-1]
            self.assertEqual(event[1], "session_finished")
            self.assertTrue(event[2]["disclosure_given"])
            self.assertIn("credits", event[2])
            self.assertTrue(backend.calls[1][1]["disclosure_given"])

    async def test_no_sync_when_not_configured(self):
        backend = FakeBackend(configured=False)
        with tempfile.TemporaryDirectory() as tmp:
            rt = TwinRuntime(
                Config(consent_required=False, sessions_dir=tmp),
                backend_sync=backend)

            class Handle:
                interrupted = False

                async def wait_for_playout(self):
                    pass

                def exception(self):
                    return None

            self.assertTrue(await rt.deliver_disclosure(
                lambda text: Handle()))
            rt.finish()
            self.assertEqual(backend.calls, [])


if __name__ == "__main__":
    unittest.main()
