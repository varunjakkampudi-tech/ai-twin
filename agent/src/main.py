"""Entrypoint: python -m src.main dev | start | console

Fails closed before touching any paid provider: live keys, notes
encryption key, server-side consent (meeting + notes) and an atomic
cost reservation of min(remaining monthly, session cap) minutes must all
pass before the Simli avatar starts. A watchdog ends the session at the
reserved allowance even if no further user turn arrives, and a consent
watchdog polls consent/cost limits every 2 seconds so a revocation (or
cap breach) ends the session immediately, not at the next user turn.
Any unexpected consent-check failure also ends the session (audit #3
fail-closed: an unverifiable consent state is not consent). A human
operator can take over / resume via room data messages
{"type": "takeover"} / {"type": "resume"} (audit #3).
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
from pathlib import Path

from .config import Config, ConfigError, merge_env
from .consent import ConsentError
from .cost import CostCapExceeded
from .pipeline import (TwinRuntime, attach_latency_metrics,
                       build_agent_session,
                       consent_subject_from_participants, load_vad,
                       make_agent_class)
from .provider_resilience import retry_with_reconnect

log = logging.getLogger("ai-twin-agent")

# Consent/cost poll cadence while a session is live. Revocation must take
# effect within one interval even during silence (no user turn to gate).
CONSENT_POLL_INTERVAL_S = 2.0


def load_config() -> Config:
    file_env = {}
    try:
        from dotenv import dotenv_values
        file_env = dotenv_values(
            Path(__file__).resolve().parent.parent / ".env") or {}
    except ImportError:
        pass  # env may be injected by the host instead
    # Non-empty host values win; empty host vars never mask agent/.env.
    return Config.from_env(merge_env(file_env, os.environ))


async def _end_session(session, ctx) -> None:
    for name in ("aclose", "close", "shutdown"):
        method = getattr(session, name, None)
        if method is not None:
            result = method()
            if asyncio.iscoroutine(result):
                await result
            return
    shutdown = getattr(ctx, "shutdown", None)
    if shutdown is not None:
        shutdown()


def _room_participants(ctx) -> list:
    room = getattr(ctx, "room", None)
    remote = getattr(room, "remote_participants", None)
    if remote is None:
        return []
    if hasattr(remote, "values"):
        return list(remote.values())
    return list(remote or [])


def _check_runtime_consent(runtime, participants=None) -> None:
    """Raise ConsentError/CostCapExceeded if the session may not continue.

    Prefers runtime.check_live_limits(participants) (every participant's
    consent scopes + reserved-minutes cost check + usage checkpoint).
    Falls back to consent_store.require() for both scopes when a runtime
    exposes only the store. A runtime exposing neither (legacy test
    doubles) is a no-op so lifecycle behaviour is unchanged; the real
    TwinRuntime always exposes check_live_limits().
    """
    check = getattr(runtime, "check_live_limits", None)
    if callable(check):
        import inspect
        if len(inspect.signature(check).parameters) >= 1:
            check(participants)
        else:
            check()  # legacy test double without the roster argument
        return
    store = getattr(runtime, "consent_store", None)
    subject = getattr(runtime, "consent_subject", "")
    if store is not None and subject:
        for scope in ("meeting", "notes"):
            store.require(subject, scope)


# -- human takeover via room data (audit #3) ---------------------------
# Operator control messages are JSON data packets:
#   {"type": "takeover"}  agent speech/turns suppressed immediately
#   {"type": "resume"}    agent resumes
# The agent acknowledges with {"type": "takeover_ack", ...} on topic
# "takeover" when the room allows publishing. SECURITY (overnight
# audit): a control packet is honoured ONLY from an authorised
# operator - identity in OPERATOR_IDENTITIES, or server-minted token
# metadata role="operator". Client participants (backend tokens no
# longer grant data-publish either) cannot take over or resume the
# meeting. With no operator configured, control packets are ignored
# (fail closed); studio/local takeover still works.
TAKEOVER_TOPIC = "takeover"
_MAX_CONTROL_PAYLOAD_BYTES = 4096


def parse_takeover_message(packet):
    """Return "takeover"/"resume" for a control packet, else None.

    Accepts a LiveKit DataPacket (``.data`` bytes), raw bytes/str, or
    an already-decoded dict. Malformed, oversized or unrelated
    payloads (including our own takeover_ack) return None and must
    never change state.
    """
    data = getattr(packet, "data", packet)
    if isinstance(data, (bytes, bytearray)):
        if len(data) > _MAX_CONTROL_PAYLOAD_BYTES:
            return None
        try:
            data = bytes(data).decode("utf-8")
        except UnicodeDecodeError:
            return None
    if isinstance(data, str):
        if len(data) > _MAX_CONTROL_PAYLOAD_BYTES:
            return None
        try:
            data = json.loads(data)
        except ValueError:
            return None
    if not isinstance(data, dict):
        return None
    kind = str(data.get("type") or "").strip().lower()
    return kind if kind in ("takeover", "resume") else None


async def _publish_room_ack(room, payload_dict, topic) -> bool:
    """Publish a room data ack if possible; never raises."""
    participant = getattr(room, "local_participant", None)
    publish = getattr(participant, "publish_data", None)
    if not callable(publish):
        return False
    payload = json.dumps(payload_dict).encode("utf-8")
    try:
        try:
            result = publish(payload, reliable=True, topic=topic)
        except TypeError:
            result = publish(payload)
        if asyncio.iscoroutine(result) or hasattr(result, "__await__"):
            await result
        return True
    except Exception:
        log.warning("Room ack publish failed", exc_info=True)
        return False


def _audio_suppressed(runtime) -> bool:
    check = getattr(runtime, "is_audio_suppressed", None)
    if callable(check):
        return bool(check())
    return bool(getattr(runtime, "takeover_active", False)
                or getattr(runtime, "audio_suppressed", False))


async def _publish_takeover_ack(room, active: bool,
                                runtime=None) -> bool:
    """Takeover/external-audio-control ack: room data + backend event.

    The ack reports the ACTUAL audio state: a resume while consent
    revocation suppression is in force still acks audio_suppressed.
    """
    suppressed = _audio_suppressed(runtime) if runtime is not None \
        else bool(active)
    published = await _publish_room_ack(room, {
        "type": "takeover_ack",
        "takeover": bool(active),
        "state": "takeover" if active else "resumed",
        "audio_suppressed": suppressed,
        "external_audio_control": "suppressed" if suppressed
        else "released",
    }, TAKEOVER_TOPIC)
    ack = getattr(runtime, "ack_takeover", None)
    if callable(ack):
        try:
            await asyncio.to_thread(ack, bool(active), "operator")
        except Exception:
            log.warning("Backend takeover ack failed", exc_info=True)
    return published


async def _interrupt_session(session) -> None:
    """Stop current speech immediately (incl. uninterruptible)."""
    interrupt = getattr(session, "interrupt", None)
    if not callable(interrupt):
        return
    try:
        try:
            result = interrupt(force=True)
        except TypeError:
            result = interrupt()
        if asyncio.iscoroutine(result) or hasattr(result, "__await__"):
            await result
    except Exception:
        log.warning("Session interrupt failed; TTS guard still "
                    "suppresses speech", exc_info=True)


async def _stop_for_consent(runtime, session, room,
                            reason="consent_revoked") -> None:
    """Immediate audio suppression/stop + ack on consent revocation.

    Order matters: suppress first (TTS guard blocks every further
    chunk), interrupt speech already playing, then acknowledge on
    the room data channel and to the backend (signed event, queued
    in the durable outbox if the backend is unreachable). The caller
    ends the session right after.
    """
    suppress = getattr(runtime, "suppress_audio", None)
    if callable(suppress):
        suppress(reason)
    else:
        runtime.audio_suppressed = True
        runtime.consent_revoked = True
    await _interrupt_session(session)
    await _publish_room_ack(room, {
        "type": "consent_revocation_ack",
        "state": "stopped",
        "audio_suppressed": True,
        "reason": reason,
    }, "consent")
    ack = getattr(runtime, "ack_consent_revocation", None)
    if callable(ack):
        try:
            await asyncio.to_thread(ack)
        except Exception:
            log.warning("Backend consent-revocation ack failed",
                        exc_info=True)
    # Separate obligation: an emergency-stop control command pending
    # on the same terminated session gets its own control ack.
    control_ack = getattr(runtime, "ack_pending_control", None)
    if callable(control_ack):
        try:
            await asyncio.to_thread(control_ack)
        except Exception:
            log.warning("Backend control ack failed", exc_info=True)


def is_authorised_operator(packet, operator_identities=()) -> bool:
    """True only for an allowlisted identity or role=operator metadata.

    The sender is the LiveKit DataPacket participant (server-verified
    identity/metadata from the participant token); a packet with no
    participant, or a client participant, is never authorised.
    """
    participant = getattr(packet, "participant", None)
    if participant is None:
        return False
    identity = str(getattr(participant, "identity", "") or "")
    if identity and identity in set(operator_identities or ()):
        return True
    metadata = getattr(participant, "metadata", "") or ""
    try:
        data = json.loads(metadata) if isinstance(metadata, str) else metadata
    except ValueError:
        return False
    return isinstance(data, dict) and data.get("role") == "operator"


async def handle_takeover_packet(packet, runtime, session,
                                 room=None, operator_identities=None) -> bool:
    """Apply one room data packet; True when it was a control message.

    State is set BEFORE interrupting, so the TTS guard suppresses
    speech immediately even if interrupt() is unavailable or fails.
    Never raises: a bad control packet must not kill the session.
    Unauthorised senders are ignored exactly like garbage packets.
    """
    kind = parse_takeover_message(packet)
    if kind is None:
        return False
    if operator_identities is None:
        config = getattr(runtime, "config", None)
        operator_identities = getattr(config, "operator_identities", ()) or ()
    if not is_authorised_operator(packet, operator_identities):
        log.warning("Ignoring takeover control packet from "
                    "unauthorised participant")
        return False
    active = kind == "takeover"
    setter = getattr(runtime, "set_takeover", None)
    if callable(setter):
        setter(active)
    else:
        runtime.takeover_active = active
    log.warning("Human takeover %s via room data message",
                "activated" if active else "released (resume)")
    if active:
        # State already set above: TTS guard suppresses immediately;
        # interrupt also stops uninterruptible (disclosure) speech.
        await _interrupt_session(session)
    await _publish_takeover_ack(room, active, runtime)
    return True


def register_takeover_handler(room, runtime, session) -> bool:
    """Register the room data_received takeover handler. Never raises."""
    on_room = getattr(room, "on", None)
    if not callable(on_room):
        return False

    def _on_data_received(packet):
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            log.warning("Takeover packet received with no running "
                        "loop; ignored")
            return
        loop.create_task(
            handle_takeover_packet(packet, runtime, session, room))

    try:
        on_room("data_received", _on_data_received)
    except Exception:
        log.exception("Could not register data_received takeover "
                      "handler")
        return False
    return True


async def run_session(session, avatar, ctx, runtime, agent,
                      reserved_minutes: float,
                      consent_poll_interval_s: float
                      = CONSENT_POLL_INTERVAL_S,
                      avatar_start_attempts: int = 3,
                      provider_retry_base_delay_s: float = 0.25,
                      provider_retry_sleeper=None) -> None:
    """Start avatar + session and stay alive until the session ends.

    AgentSession.start() returns as soon as the session is running; it
    does NOT block for the meeting. Returning right after start() (the
    old behaviour) cancelled the watchdog and ran runtime.finish()
    immediately, closing notes/ledger at session start and losing every
    latency metric recorded afterwards. So wait for the session "close"
    event (livekit-agents 1.8.13: emitted on participant disconnect via
    RoomIO close_on_disconnect, user-initiated close, error, and job
    shutdown). The job shutdown callback is a belt-and-braces signal so
    the entrypoint can never hang if a close event is missed. The
    watchdog stays armed for the whole reserved allowance and ends the
    session at the cap; runtime.finish() runs exactly once, at real
    session end.

    The consent watchdog polls _check_runtime_consent() every
    consent_poll_interval_s (default 2s, injectable for tests). On
    ConsentError (revoked/expired/unverifiable) or CostCapExceeded it
    ends the session immediately - consent revocation must not wait for
    the next user turn, which may never come.
    """
    if consent_poll_interval_s <= 0:
        raise ValueError("consent_poll_interval_s must be positive")
    closed = asyncio.Event()

    def _on_close(event=None):
        reason = getattr(event, "reason", None)
        log.info("Session close event: %s",
                 getattr(reason, "value", reason) or "unknown")
        closed.set()

    session.on("close", _on_close)

    add_shutdown = getattr(ctx, "add_shutdown_callback", None)
    if add_shutdown is not None:
        async def _on_job_shutdown(reason=""):
            log.info("Job shutdown: %s", reason or "unknown")
            closed.set()

        add_shutdown(_on_job_shutdown)

    end_lock = asyncio.Lock()
    end_started = False

    async def end_once():
        # Both watchdogs may fire together; end the session exactly once.
        nonlocal end_started
        async with end_lock:
            if end_started:
                return
            end_started = True
            try:
                await _end_session(session, ctx)
            finally:
                closed.set()  # in case the close event never arrives

    async def watchdog():
        await asyncio.sleep(reserved_minutes * 60)
        log.warning("Reserved %.1f minutes used; ending session",
                    reserved_minutes)
        await end_once()

    async def consent_watchdog():
        while not closed.is_set():
            await asyncio.sleep(consent_poll_interval_s)
            if closed.is_set():
                return
            try:
                # Backend-authoritative consent poll (HTTP) runs off
                # the event loop so audio handling is never blocked;
                # suppression still lands within one poll interval.
                await asyncio.to_thread(
                    _check_runtime_consent, runtime,
                    _room_participants(ctx))
            except (ConsentError, CostCapExceeded) as exc:
                log.warning(
                    "Consent/cost gate revoked mid-session; "
                    "suppressing audio and ending session "
                    "immediately: %s", exc)
                await _stop_for_consent(
                    runtime, session, getattr(ctx, "room", None),
                    reason="consent_revoked"
                    if isinstance(exc, ConsentError) else "cost_cap")
                await end_once()
                return
            except Exception:
                # Fail closed (audit #3): if consent cannot be
                # verified, it is not consent. An unexpected check
                # failure ends the session exactly like a revocation;
                # polling on would run the meeting unguarded.
                log.exception("Consent watchdog check failed; ending "
                              "session fail-closed")
                await _stop_for_consent(
                    runtime, session, getattr(ctx, "room", None),
                    reason="consent_unverifiable")
                await end_once()
                return
            # External audio control (backend session paused/resumed)
            # detected by the consent poll: interrupt + room ack.
            consume = getattr(runtime,
                              "consume_external_takeover_ack", None)
            if callable(consume):
                # Drain every queued ack (pause+resume within one
                # interval publishes both, in order); consent ack
                # state is separate and handled on the stop path.
                while True:
                    ack = consume()
                    if not ack:
                        break
                    if ack.get("audio_suppressed"):
                        await _interrupt_session(session)
                    await _publish_room_ack(
                        getattr(ctx, "room", None),
                        {"type": "takeover_ack", **ack}, TAKEOVER_TOPIC)

    # Late joiners (audit #2 item 2): authenticate each new participant
    # immediately; unknown/unconsented joiner ends the session
    # fail-closed. The 2s poll below re-checks the full roster as a
    # belt-and-braces path if an event is ever missed.
    room = getattr(ctx, "room", None)
    # Human takeover control channel (audit #3), armed before the
    # avatar/session start so takeover works during disclosure too.
    register_takeover_handler(room, runtime, session)
    on_room = getattr(room, "on", None)
    if callable(on_room):
        def _on_participant_connected(participant):
            verify = getattr(runtime, "verify_participant", None)
            if not callable(verify):
                return

            async def _stop_and_end(reason):
                await _stop_for_consent(runtime, session, room,
                                        reason=reason)
                await end_once()

            try:
                verify(participant)
            except (ConsentError, CostCapExceeded) as exc:
                log.warning("Unconsented late joiner; suppressing "
                            "audio and ending session fail-closed: %s",
                            exc)
                asyncio.get_running_loop().create_task(
                    _stop_and_end("consent_revoked"))
            except Exception:
                log.exception("Late-joiner consent check failed; "
                              "ending session fail-closed")
                asyncio.get_running_loop().create_task(
                    _stop_and_end("consent_unverifiable"))

        try:
            on_room("participant_connected", _on_participant_connected)
        except Exception:
            log.exception("Could not register participant_connected "
                          "handler; roster poll still guards consent")

    watchdog_task = asyncio.create_task(watchdog())
    consent_task = asyncio.create_task(consent_watchdog())
    try:
        # Order matters (LiveKit Simli guide): avatar first, then
        # session. Avatar (Simli) start reconnects on transient /
        # timeout failures only; quota/rejection fail fast so no
        # credits burn. session.start is never retried (partial
        # start state is not safely replayable).
        await retry_with_reconnect(
            lambda: avatar.start(session, room=ctx.room),
            label="avatar provider start",
            max_attempts=avatar_start_attempts,
            base_delay_s=provider_retry_base_delay_s,
            sleeper=provider_retry_sleeper)
        await session.start(agent=agent, room=ctx.room)
        await closed.wait()
    finally:
        watchdog_task.cancel()
        consent_task.cancel()
        await asyncio.gather(watchdog_task, consent_task,
                             return_exceptions=True)
        runtime.finish()


class _FinishOnce:
    """Call runtime.finish() at most once, however many paths ask."""

    def __init__(self, runtime):
        self._runtime = runtime
        self._original = runtime.finish
        self.called = False

    def __call__(self):
        if self.called:
            return ()
        self.called = True
        return self._original()


async def run_after_reservation(runtime, operation):
    """Run ``operation()`` (an awaitable factory) after reservation.

    Reservation cleanup (audit #3): build_agent_session / attach /
    agent construction / run_session failures must never leak the
    reserved minutes or skip notes settlement. runtime.finish() is
    invoked exactly once on every path - including when run_session's
    own finally already called it - and the original exception is
    re-raised (a finish() failure while handling it is logged, never
    allowed to mask it). Cancellation counts as an exception here.
    """
    finish_once = _FinishOnce(runtime)
    runtime.finish = finish_once
    try:
        result = await operation()
    except BaseException:
        log.exception("Session setup/run failed after reservation; "
                      "finishing runtime to release it")
        try:
            finish_once()
        except Exception:
            log.exception("runtime.finish() failed during cleanup")
        raise
    else:
        finish_once()
        return result
    finally:
        runtime.finish = finish_once._original


async def entrypoint(ctx) -> None:
    """Module-level so the job process pool can pickle it (forkserver)."""
    config = load_config()
    await ctx.connect()
    participants = _room_participants(ctx)
    runtime = TwinRuntime(
        config, platform="livekit",
        consent_subject=consent_subject_from_participants(participants))
    try:
        # Every current participant authenticated + atomic reservation;
        # late joiners are gated in run_session (audit #2 item 2).
        # Map the backend session from room metadata / backend
        # lookup first, not BACKEND_SESSION_ID alone. (start() also
        # binds when given a room; binding here keeps entrypoint
        # compatible with runtimes whose start() takes no room.)
        bind = getattr(runtime, "bind_backend_session", None)
        if callable(bind):
            await asyncio.to_thread(bind, participants, ctx.room)
        reservation = runtime.start(participants=participants)
    except (ConsentError, CostCapExceeded) as exc:
        log.warning("Refusing session before paid providers: %s", exc)
        runtime.finish()
        return
    except BaseException:
        # Unexpected start failure may still hold a partial
        # reservation: settle/release it, then surface the failure.
        log.exception("Session start failed; finishing runtime")
        try:
            runtime.finish()
        except Exception:
            log.exception("runtime.finish() failed during cleanup")
        raise
    userdata = getattr(getattr(ctx, "proc", None), "userdata", {}) or {}

    async def _build_and_run():
        session, avatar = build_agent_session(
            config, vad=userdata.get("vad"))
        attach_latency_metrics(session, runtime)
        agent = make_agent_class(runtime)()
        await run_session(session, avatar, ctx, runtime, agent,
                          reservation.minutes)

    await run_after_reservation(runtime, _build_and_run)


def prewarm(proc) -> None:
    """Module-level (job pool pickles it): load VAD/onnxruntime in the
    idle job process, not on the first live turn (171ms event-loop
    block seen in worker.log)."""
    proc.userdata["vad"] = load_vad()


def main() -> None:
    logging.basicConfig(level=logging.INFO)
    config = load_config()
    try:
        config.require_live()
    except ConfigError as exc:
        raise SystemExit(f"Cannot start: {exc}")

    from livekit import agents
    from livekit.agents import AgentServer

    server = AgentServer(setup_fnc=prewarm, num_idle_processes=1)
    server.rtc_session(agent_name=config.agent_name)(entrypoint)

    agents.cli.run_app(server)


if __name__ == "__main__":
    main()
