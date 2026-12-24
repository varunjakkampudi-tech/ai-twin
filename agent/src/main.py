"""Entrypoint: python -m src.main dev | start | console

Fails closed with a clear list of missing env vars before touching any
paid provider. Cost cap is checked before the avatar session starts.
"""
from __future__ import annotations

import logging
import os
from pathlib import Path

from .config import Config, ConfigError
from .pipeline import TwinRuntime, build_agent_session, make_agent_class

log = logging.getLogger("ai-twin-agent")


def load_config() -> Config:
    try:
        from dotenv import load_dotenv
        load_dotenv(Path(__file__).resolve().parent.parent / ".env")
    except ImportError:
        pass  # env may be injected by the host instead
    return Config.from_env(os.environ)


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
        runtime = TwinRuntime(config, platform="livekit")
        runtime.cost.check_can_start()  # hard stop before any paid minutes
        session, avatar = build_agent_session(config)
        await ctx.connect()
        # Order matters (LiveKit Simli guide): avatar first, then session.
        await avatar.start(session, room=ctx.room)
        agent = make_agent_class(runtime)()
        try:
            await session.start(agent=agent, room=ctx.room)
        finally:
            runtime.finish()

    agents.cli.run_app(server)


if __name__ == "__main__":
    main()
