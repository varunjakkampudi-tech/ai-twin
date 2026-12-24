"""LiveKit Agents wiring (adapter layer).

Vendor imports are lazy so unit tests and config checks run with no SDK
installed and no keys. API shapes verified 2026-12-24 against official
LiveKit docs (see agent/README.md "Sources"):
  - AgentServer + @server.rtc_session(agent_name=...)
  - AgentSession(stt=deepgram.STT(...), llm=openai.LLM(...), tts=cartesia.TTS(...))
  - simli.AvatarSession(simli_config=simli.SimliConfig(api_key=..., face_id=...))
    then await avatar.start(session, room=ctx.room) BEFORE session.start(...)
TODO(confirm with real keys): event names for transcript/metrics hooks and
Agent.on_user_turn_completed / StopResponse behaviour on the installed
livekit-agents 1.8.x - hooks below are defensive (getattr-guarded) so a
renamed event degrades to "no notes hook", never a crashed meeting.
"""
from __future__ import annotations

import logging
import time
import uuid
from pathlib import Path

from .config import Config
from .cost import CostCapExceeded, CostGuard
from .guardrails import check_input, check_output
from .knowledge import KnowledgeBase
from .latency import LatencyTracker
from .notes import SessionNotes
from .prompt import build_system_prompt, greeting

log = logging.getLogger("ai-twin-agent")
AGENT_DIR = Path(__file__).resolve().parent.parent


class TwinRuntime:
    """Per-session state shared by hooks: notes, latency, cost, guardrails."""

    def __init__(self, config: Config, platform="", client="", goal=""):
        self.config = config
        self.kb = KnowledgeBase.load(AGENT_DIR / "knowledge.json")
        self.notes = SessionNotes(
            session_id=datetime_id(), platform=platform, client=client, goal=goal
        )
        self.latency = LatencyTracker(budget_ms=config.latency_budget_ms)
        self.cost = CostGuard(
            config.max_session_minutes,
            config.max_monthly_minutes,
            ledger_path=Path(config.sessions_dir) / "usage-ledger.json",
        )
        self.started_monotonic = time.monotonic()
        self._last_question = ""

    def system_prompt(self) -> str:
        return build_system_prompt(
            self.config.display_name, self.config.languages,
            self.kb.as_prompt_block(), self.notes.goal,
        )

    def handle_user_text(self, text: str):
        """Return a canned reply when policy/knowledge decides, else None (LLM)."""
        self._last_question = (text or "").strip()
        result = check_input(text, self.config.display_name)
        if result.blocked:
            self.notes.add_qa(text, result.reply, source=f"policy:{result.category}")
            if result.category in ("pricing", "commitment"):
                self.notes.add_follow_up(f"Written proposal/next steps for: {text.strip()}")
            return result.reply
        match = self.kb.match(text)
        if match:
            self.notes.add_qa(text, match.entry.answer, source="knowledge")
            return match.entry.answer
        return None  # LLM answers from prompt knowledge, or honest follow-up

    def handle_agent_text(self, text: str) -> str:
        result = check_output(text)
        if result.blocked:
            log.warning("Blocked generated output (%s); substituting policy reply", result.category)
            return result.reply
        return text

    def elapsed_minutes(self) -> float:
        return (time.monotonic() - self.started_monotonic) / 60.0

    def finish(self):
        minutes = self.elapsed_minutes()
        try:
            self.cost.record_minutes(minutes)
        except CostCapExceeded as exc:
            log.warning("Cost cap at session end: %s", exc)
        self.notes.finish(self.latency.summary(), minutes)
        paths = self.notes.write(self.config.sessions_dir)
        log.info("Session notes written: %s", ", ".join(str(p) for p in paths))
        return paths


def datetime_id() -> str:
    from datetime import datetime, timezone
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S") + "-" + uuid.uuid4().hex[:8]


def build_agent_session(config: Config):
    """Construct AgentSession + Simli avatar. Requires live keys + SDK."""
    config.require_live()
    from livekit.agents import AgentSession
    from livekit.plugins import cartesia, deepgram, openai, silero, simli

    llm_kwargs = {"model": config.llm_model, "api_key": config.llm_api_key}
    if config.llm_base_url:  # OpenAI-compatible endpoint, e.g. OpenRouter
        llm_kwargs["base_url"] = config.llm_base_url
    session = AgentSession(
        vad=silero.VAD.load(),
        stt=deepgram.STT(model=config.deepgram_model, api_key=config.deepgram_api_key),
        llm=openai.LLM(**llm_kwargs),
        tts=cartesia.TTS(
            model=config.cartesia_model,
            voice=config.cartesia_voice_id,
            api_key=config.cartesia_api_key,
        ),
    )
    avatar = simli.AvatarSession(
        simli_config=simli.SimliConfig(
            api_key=config.simli_api_key,
            face_id=config.simli_face_id,
            avatar_participant_name="Viswatra AI Representative - disclosed AI",
        )
    )
    return session, avatar


def make_agent_class(runtime: TwinRuntime):
    """Agent subclass with guardrail/knowledge short-circuit per user turn."""
    from livekit.agents import Agent

    class TwinAgent(Agent):
        def __init__(self):
            super().__init__(instructions=runtime.system_prompt())

        async def on_enter(self):
            runtime.notes.disclosure_given = True
            await self.session.say(greeting(runtime.config.display_name))

        async def on_user_turn_completed(self, turn_ctx, new_message):
            # TODO(confirm with real keys): exact signature/StopResponse on 1.8.x.
            text = getattr(new_message, "text_content", "") or ""
            canned = runtime.handle_user_text(text)
            if canned:
                await self.session.say(runtime.handle_agent_text(canned))
                try:
                    from livekit.agents import StopResponse
                    raise StopResponse()
                except ImportError:
                    log.warning("StopResponse unavailable; LLM may also reply - verify SDK version")

    return TwinAgent
