"""Entrypoint: python -m src.main dev | start | console

Fails closed before touching any paid provider: live keys, notes
encryption key, server-side consent (meeting + notes) and an atomic
cost reservation of min(remaining monthly, session cap) minutes must all
pass before the Simli avatar starts. A watchdog ends the session at the
reserved allowance even if no further user turn arrives.
"""
from __future__ import annotations

import asyncio
import logging
import os
from pathlib import Path

from .config import Config, ConfigError, merge_env
from .consent import ConsentError
from .cost import CostCapExceeded
from .pipeline import (TwinRuntime, build_agent_session,
                       consent_subject_from_participants, make_agent_class)

log = logging.getLogger("ai-twin-agent")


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


def main() -> None:
    logging.basicConfig(level=logging.INFO)
    config = load_config()
    try:
        config.require_live()
    except ConfigError as exc:
        raise SystemExit(f"Cannot start: {exc}")

    from livekit import agents
    from livekit.agents import AgentServer

    server = AgentServer()

    @server.rtc_session(agent_name=config.agent_name)
    async def entrypoint(ctx: agents.JobContext):
        await ctx.connect()
        participants = list(getattr(ctx.room, "remote_participants", {}).values()) \
            if hasattr(getattr(ctx.room, "remote_participants", None), "values") \
            else list(getattr(ctx.room, "remote_participants", []) or [])
        runtime = TwinRuntime(
            config, platform="livekit",
            consent_subject=consent_subject_from_participants(participants))
        try:
            reservation = runtime.start()  # consent + atomic cost reservation
        except (ConsentError, CostCapExceeded) as exc:
            log.warning("Refusing session before paid providers: %s", exc)
            runtime.finish()
            return
        session, avatar = build_agent_session(config)

        async def watchdog():
            await asyncio.sleep(reservation.minutes * 60)
            log.warning("Reserved %.1f minutes used; ending session",
                        reservation.minutes)
            await _end_session(session, ctx)

        watchdog_task = asyncio.create_task(watchdog())
        try:
            # Order matters (LiveKit Simli guide): avatar first, then session.
            await avatar.start(session, room=ctx.room)
            agent = make_agent_class(runtime)()
            await session.start(agent=agent, room=ctx.room)
        finally:
            watchdog_task.cancel()
            runtime.finish()

    agents.cli.run_app(server)


if __name__ == "__main__":
    main()
