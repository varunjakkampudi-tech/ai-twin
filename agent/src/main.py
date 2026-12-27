"""Entrypoint: python -m src.main dev | start | console

Fails closed before touching any paid provider: live keys, notes
encryption key, server-side consent (meeting + notes) and an atomic
cost reservation of min(remaining monthly, session cap) minutes must all
pass before the Simli avatar starts. A watchdog ends the session at the
reserved allowance even if no further user turn arrives, and a consent
watchdog polls consent/cost limits every 2 seconds so a revocation (or
cap breach) ends the session immediately, not at the next user turn.
"""
from __future__ import annotations

import asyncio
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


async def run_session(session, avatar, ctx, runtime, agent,
                      reserved_minutes: float,
                      consent_poll_interval_s: float
                      = CONSENT_POLL_INTERVAL_S) -> None:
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
                _check_runtime_consent(runtime, _room_participants(ctx))
            except (ConsentError, CostCapExceeded) as exc:
                log.warning(
                    "Consent/cost gate revoked mid-session; ending "
                    "session immediately: %s", exc)
                await end_once()
                return
            except Exception:
                # A non-consent failure in the check itself must not
                # silently kill (or silently unguard) the session: log
                # it and keep polling; consent-store corruption raises
                # ConsentError above and fails closed.
                log.exception("Consent watchdog check failed; "
                              "continuing to poll")

    # Late joiners (audit #2 item 2): authenticate each new participant
    # immediately; unknown/unconsented joiner ends the session
    # fail-closed. The 2s poll below re-checks the full roster as a
    # belt-and-braces path if an event is ever missed.
    room = getattr(ctx, "room", None)
    on_room = getattr(room, "on", None)
    if callable(on_room):
        def _on_participant_connected(participant):
            verify = getattr(runtime, "verify_participant", None)
            if not callable(verify):
                return
            try:
                verify(participant)
            except (ConsentError, CostCapExceeded) as exc:
                log.warning("Unconsented late joiner; ending session "
                            "fail-closed: %s", exc)
                asyncio.get_running_loop().create_task(end_once())
            except Exception:
                log.exception("Late-joiner consent check failed; "
                              "ending session fail-closed")
                asyncio.get_running_loop().create_task(end_once())

        try:
            on_room("participant_connected", _on_participant_connected)
        except Exception:
            log.exception("Could not register participant_connected "
                          "handler; roster poll still guards consent")

    watchdog_task = asyncio.create_task(watchdog())
    consent_task = asyncio.create_task(consent_watchdog())
    try:
        # Order matters (LiveKit Simli guide): avatar first, then session.
        await avatar.start(session, room=ctx.room)
        await session.start(agent=agent, room=ctx.room)
        await closed.wait()
    finally:
        watchdog_task.cancel()
        consent_task.cancel()
        await asyncio.gather(watchdog_task, consent_task,
                             return_exceptions=True)
        runtime.finish()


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
        reservation = runtime.start(participants=participants)
    except (ConsentError, CostCapExceeded) as exc:
        log.warning("Refusing session before paid providers: %s", exc)
        runtime.finish()
        return
    userdata = getattr(getattr(ctx, "proc", None), "userdata", {}) or {}
    session, avatar = build_agent_session(config, vad=userdata.get("vad"))
    attach_latency_metrics(session, runtime)
    agent = make_agent_class(runtime)()
    await run_session(session, avatar, ctx, runtime, agent,
                      reservation.minutes)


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
