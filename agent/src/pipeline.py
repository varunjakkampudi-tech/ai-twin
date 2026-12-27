"""LiveKit Agents wiring (adapter layer).

Vendor imports are lazy so unit tests and config checks run with no SDK
installed and no keys. API shapes verified against official LiveKit docs:
  - AgentServer + @server.rtc_session(agent_name=...)
  - AgentSession(stt=deepgram.STT(...), llm=openai.LLM(...), tts=cartesia.TTS(...))
  - simli.AvatarSession(...) then await avatar.start(session, room=ctx.room)
    BEFORE session.start(...)
  - Agent.tts_node(text, model_settings) is the last text stage before
    synthesis; overriding it intercepts ALL generated speech (LLM and
    canned) before TTS. Verified 2026-12-25, docs.livekit.io/agents/logic/nodes
TODO(confirm with real keys): on_user_turn_completed / StopResponse and
session shutdown method names on the installed livekit-agents 1.8.13 -
hooks are defensive so a renamed event degrades safely, never silently
skips a guardrail: tts_node interception does not depend on them.
"""
from __future__ import annotations

import logging
import time
import uuid
from pathlib import Path

from .config import Config
from .consent import ConsentError, ConsentStore
from .cost import CostCapExceeded, CostGuard
from .guardrails import (CONSENT_REPLY, check_input, intercept_text_stream,
                         sanitize_output)
from .knowledge import KnowledgeBase
from .latency import LatencyTracker, TurnTimer
from .notes import (SessionNotes, load_encryption_key, purge_expired)
from .prompt import build_system_prompt, greeting

log = logging.getLogger("ai-twin-agent")
AGENT_DIR = Path(__file__).resolve().parent.parent


class TwinRuntime:
    """Per-session state: consent, cost reservation, notes, latency, policy.

    ``start()`` must succeed before any paid provider is touched: it
    verifies server-side consent (meeting + notes scopes) and atomically
    reserves min(remaining monthly, session cap) minutes. ``finish()``
    settles actual minutes, writes encrypted notes and purges expired ones.
    """

    def __init__(self, config: Config, platform="", client="", goal="",
                 consent_subject=""):
        self.config = config
        self.kb = KnowledgeBase.load(AGENT_DIR / "knowledge.json")
        self.notes = SessionNotes(
            session_id=datetime_id(), platform=platform, client=client,
            goal=goal, retention_days=config.notes_retention_days)
        self.latency = LatencyTracker(budget_ms=config.latency_budget_ms)
        self.cost = CostGuard(
            config.max_session_minutes,
            config.max_monthly_minutes,
            ledger_path=Path(config.sessions_dir) / "usage-ledger.json",
        )
        self.consent_subject = consent_subject or config.consent_subject
        store_path = config.consent_store_path or str(
            Path(config.sessions_dir) / "consent.json")
        self.consent_store = ConsentStore(store_path)
        self.started_monotonic = time.monotonic()
        self._started = False
        self._finished = False
        self._turn_timer = None
        self._last_question = ""

    # -- lifecycle --------------------------------------------------------
    def start(self):
        """Verify consent + reserve minutes. Raise before any paid call."""
        if self.config.consent_required:
            if not self.consent_subject:
                raise ConsentError(
                    "No consent subject for this session (participant metadata "
                    "or CONSENT_SUBJECT); refusing to start")
            for scope in ("meeting", "notes"):
                self.consent_store.require(self.consent_subject, scope)
            self.notes.consent_scope = "meeting,notes"
        reservation = self.cost.reserve_session()
        self._started = True
        self.started_monotonic = time.monotonic()
        log.info("Session reserved %.1f minutes (cap %.0f, monthly %.0f)",
                 reservation.minutes, self.config.max_session_minutes,
                 self.config.max_monthly_minutes)
        return reservation

    def check_live_limits(self) -> None:
        """Per-turn gate: consent still active + inside reserved minutes."""
        if self.config.consent_required and self.consent_subject:
            for scope in ("meeting", "notes"):
                self.consent_store.require(self.consent_subject, scope)
        self.cost.check_session(self.elapsed_minutes())

    def system_prompt(self) -> str:
        return build_system_prompt(
            self.config.display_name, self.config.languages,
            self.kb.as_prompt_block(), self.notes.goal,
        )

    # -- live latency instrumentation ------------------------------------
    def begin_turn(self):
        """Start timing a user turn (end of speech / STT final)."""
        self._turn_timer = TurnTimer().start()
        self._turn_timer.mark("stt_final")
        return self._turn_timer

    def mark_stage(self, stage: str) -> None:
        if self._turn_timer is not None:
            self._turn_timer.mark(stage)

    def finish_turn(self):
        """Record the timed turn once; incomplete stays NOT_MEASURED.

        avatar_first_frame has no SDK callback yet, so live turns are
        recorded incomplete (honest gate) until that hook is confirmed
        with real keys - stage medians still show where time goes.
        """
        if self._turn_timer is None:
            return None
        turn = self._turn_timer.to_turn()
        self._turn_timer = None
        return self.latency.record(turn)

    def handle_user_text(self, text: str):
        """Return a canned reply when policy/knowledge decides, else None (LLM).

        Consent revocation or cost-cap expiry returns a stop reply instead
        of letting the LLM continue; the caller ends the session after it.
        """
        self._last_question = (text or "").strip()
        try:
            self.check_live_limits()
        except ConsentError as exc:
            log.warning("Consent gate stopped session: %s", exc)
            self.notes.add_follow_up("Session stopped: consent not active")
            return CONSENT_REPLY
        except CostCapExceeded as exc:
            log.warning("Cost gate stopped session: %s", exc)
            return ("We have reached the time limit for this session. "
                    "The team will follow up in writing. Thank you.")
        result = check_input(text, self.config.display_name)
        if result.blocked:
            self.notes.add_qa(text, result.reply, source=f"policy:{result.category}")
            if result.category in ("pricing", "commitment"):
                self.notes.add_follow_up(f"Written proposal/next steps for: {text.strip()}")
            return result.reply
        match = self.kb.match(text)
        if match:
            safe = self.handle_agent_text(match.entry.answer)
            self.notes.add_qa(text, safe, source="knowledge")
            return safe
        return None  # LLM answers; its speech is intercepted in tts_node

    def handle_agent_text(self, text: str) -> str:
        safe = sanitize_output(text, self.config.display_name)
        if safe != text:
            log.warning("Blocked generated output; substituting policy reply")
        return safe

    def elapsed_minutes(self) -> float:
        return (time.monotonic() - self.started_monotonic) / 60.0

    def finish(self):
        if self._finished:
            return ()
        self._finished = True
        minutes = self.elapsed_minutes() if self._started else 0.0
        try:
            if self._started:
                self.cost.settle(minutes)
            else:
                self.cost.release_reservation()
        except CostCapExceeded as exc:
            log.warning("Cost cap at session end: %s", exc)
        self.notes.finish(
            {**self.latency.summary(), "gate": self.latency.gate_verdict()},
            minutes)
        key = (load_encryption_key(self.config.notes_encryption_key)
               if self.config.notes_encryption_key else None)
        paths = self.notes.write(
            self.config.sessions_dir, encryption_key=key,
            require_encryption=bool(key) or self._started)
        deleted = purge_expired(self.config.sessions_dir,
                                self.config.notes_retention_days)
        if deleted:
            log.info("Retention purge deleted %d expired note file(s)", len(deleted))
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
    """Agent subclass: policy short-circuit per turn + TTS interception."""
    from livekit.agents import Agent

    class TwinAgent(Agent):
        def __init__(self):
            super().__init__(instructions=runtime.system_prompt())

        async def on_enter(self):
            runtime.notes.disclosure_given = True
            await self.session.say(
                runtime.handle_agent_text(greeting(runtime.config.display_name)))

        async def tts_node(self, text, model_settings):
            """Intercept every generated sentence BEFORE synthesis.

            Covers LLM speech and canned replies alike; a blocked sentence
            is replaced by the policy reply and never reaches TTS.
            """
            async def timed_text():
                first = True
                async for chunk in text:
                    if first:
                        runtime.mark_stage("llm_first_token")
                        first = False
                    yield chunk

            safe_text = intercept_text_stream(
                timed_text(), runtime.config.display_name)
            first_frame = True
            try:
                async for frame in Agent.default.tts_node(
                        self, safe_text, model_settings):
                    if first_frame:
                        runtime.mark_stage("tts_first_audio")
                        first_frame = False
                    yield frame
            finally:
                runtime.finish_turn()

        async def on_user_turn_completed(self, turn_ctx, new_message):
            # TODO(confirm with real keys): exact signature/StopResponse on 1.8.13.
            text = getattr(new_message, "text_content", "") or ""
            runtime.begin_turn()
            canned = runtime.handle_user_text(text)
            if canned:
                await self.session.say(runtime.handle_agent_text(canned))
                try:
                    from livekit.agents import StopResponse
                    raise StopResponse()
                except ImportError:
                    log.warning("StopResponse unavailable; LLM may also reply - verify SDK version")

    return TwinAgent


def consent_subject_from_participants(participants) -> str:
    """Explicit consent subject from participant metadata, else "".

    The meeting backend sets ``{"consent_subject": "<client-id>"}`` in the
    participant token metadata after collecting consent. Identity/name are
    never treated as consent.
    """
    import json
    for participant in participants or []:
        metadata = getattr(participant, "metadata", "") or ""
        try:
            data = json.loads(metadata) if isinstance(metadata, str) else metadata
        except ValueError:
            continue
        if isinstance(data, dict):
            subject = str(data.get("consent_subject") or "").strip()
            if subject:
                return subject
    return ""
