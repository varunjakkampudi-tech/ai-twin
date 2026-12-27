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
Verified against the installed livekit-agents 1.8.13 (2026-12-27, SDK
source inspected locally, no keys): on_user_turn_completed(turn_ctx,
new_message) with ChatMessage.text_content, StopResponse importable from
livekit.agents, Agent.default.tts_node(agent, text, model_settings),
AgentSession.start(agent, room=...), session.say(...), session.aclose() /
session.shutdown(), and per-turn ChatMessage.metrics (e2e_latency,
playback_latency, llm_node_ttft, tts_node_ttfb) delivered via the
"conversation_item_added" session event. Live behaviour still needs the
keyed run; guardrail interception in tts_node does not depend on metrics.
"""
from __future__ import annotations

import logging
import time
import uuid
from pathlib import Path

from .config import Config
from .consent import ConsentError, ConsentStore
from .cost import CostCapExceeded, CostGuard
from .guardrails import (canned_reply, check_input, intercept_text_stream,
                         sanitize_output)
from .language import (REPLY_INSTRUCTIONS, SWITCH_ACK, detect_language,
                       detect_language_request)
from .knowledge import KnowledgeBase, classify_turn
from .latency import LatencyTracker, TurnTimer
from .notes import (SessionNotes, has_next_step_intent, load_encryption_key,
                    purge_expired)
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
        self.reply_language = "en"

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

        Stage timing here has no avatar_first_frame mark, so these turns
        are diagnostics. The complete end-to-end total arrives separately
        as SDK ChatMessage.metrics e2e_latency (user stopped speaking ->
        avatar started speaking) via record_sdk_metrics(); an incomplete
        stage turn with no covering SDK total keeps the gate NOT_MEASURED.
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
        # Reply in the client's language (live finding 2026-12-27:
        # Telugu/Hindi questions got English answers). Explicit switch
        # requests ("speak in Telugu") set a persistent preference;
        # a Telugu/Hindi question also switches; English questions keep
        # the current preference until changed (Varun 2026-12-27).
        requested = detect_language_request(text)
        detected = detect_language(text)
        if requested:
            self.reply_language = requested
        elif detected in ("te", "hi"):
            self.reply_language = detected
        try:
            self.check_live_limits()
        except ConsentError as exc:
            log.warning("Consent gate stopped session: %s", exc)
            self.notes.add_follow_up("Session stopped: consent not active")
            return canned_reply("consent", self.reply_language,
                                self.config.display_name)
        except CostCapExceeded as exc:
            log.warning("Cost gate stopped session: %s", exc)
            return ("We have reached the time limit for this session. "
                    "The team will follow up in writing. Thank you.")
        result = check_input(text, self.config.display_name,
                             self.reply_language)
        if result.blocked:
            self.notes.add_qa(text, result.reply, source=f"policy:{result.category}")
            if result.category in ("pricing", "commitment"):
                self.notes.add_follow_up(f"Written proposal/next steps for: {text.strip()}")
            return result.reply
        if requested:
            # Acknowledge in the newly chosen language; preference
            # persists for following turns until changed.
            ack = SWITCH_ACK[requested]
            self.notes.add_qa(text, ack, source="language-switch")
            return ack
        # Grounding (audit fix): match in every language (native-script
        # tags included) so we know whether an approved answer exists.
        # Knowledge answer text is English-only; for Telugu/Hindi the LLM
        # phrases the same approved knowledge in-language (it is in the
        # system prompt), so a match there still goes to the LLM.
        kind = classify_turn(text)
        match = self.kb.match(text)
        if kind != "question" or has_next_step_intent(text):
            # Requirement statements, greetings, acknowledgements,
            # clarifications and next-step asks are conversation: the
            # LLM replies, and structured notes capture the turn.
            self.notes.extract_from_turn(text)
            return None
        if match:
            if self.reply_language != "en":
                self.notes.extract_from_turn(text)
                return None
            safe = self.handle_agent_text(match.entry.answer)
            self.notes.add_qa(text, safe, source="knowledge")
            return safe
        # Unknown factual/company question: never let the LLM invent an
        # answer. Deterministic follow-up in the reply language, saved
        # as an owed follow-up in the notes.
        reply = canned_reply("follow_up", self.reply_language,
                             self.config.display_name)
        self.notes.add_qa(text, reply, source="follow-up")
        self.notes.add_follow_up(text.strip())
        return reply

    def handle_agent_text(self, text: str) -> str:
        safe = sanitize_output(text, self.config.display_name,
                               self.reply_language)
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


# Latency tuning (live turns 2026-12-27: e2e 1157-1871ms, median ~1512ms;
# target median <=1000ms). SDK defaults: VAD min_silence 0.55s +
# endpointing min_delay 0.5s stack before the reply can start, and
# preemptive TTS is off. Tighten silence/endpointing to 0.4s (still long
# enough not to cut normal pauses) and run TTS preemptively so first
# audio is ready when the turn confirms. Guardrail interception in
# tts_node still applies to preemptive speech.
# Tightened again 2026-12-27 after harness median 1310ms vs SDK e2e
# ~768ms: the gap is VAD silence + avatar buffer (Simli plugin exposes
# no buffer knob). VAD 0.4->0.3, endpointing min 0.3->0.2, max 2.0->1.2.
# Interruption min_duration 0.5->0.3 so barge-in stops speech faster.
VAD_MIN_SILENCE_S = 0.25
ENDPOINTING_MIN_DELAY_S = 0.15
ENDPOINTING_MAX_DELAY_S = 1.2
INTERRUPTION_MIN_DURATION_S = 0.3
LLM_MAX_COMPLETION_TOKENS = 120
LLM_TEMPERATURE = 0.4


def load_vad():
    """Load Silero VAD (imports onnxruntime; ~171ms event-loop block on
    first use in live log, so call from worker setup/prewarm)."""
    from livekit.plugins import silero
    return silero.VAD.load(min_silence_duration=VAD_MIN_SILENCE_S)


def _build_tts(config, cartesia, deepgram):
    """Cartesia Samar voice primary; Deepgram Aura fallback.

    Cartesia free credits exhausted 2026-12-27 (HTTP 402 in live
    session). Aura uses the existing Deepgram credit, English voice
    only - Hindi/Telugu spoken quality drops until Cartesia is funded
    through the payment gate or voice cloning lands.
    """
    if config.tts_provider == "deepgram":
        return deepgram.TTS(model=config.deepgram_tts_model,
                            api_key=config.deepgram_api_key,
                            speed=0.95, mip_opt_out=True)
    return cartesia.TTS(
        model=config.cartesia_model,
        voice=config.cartesia_voice_id,
        # Slightly slower than default reads more human (Varun live
        # feedback 2026-12-27: default voice felt robotic).
        speed=0.95,
        api_key=config.cartesia_api_key,
    )


def build_agent_session(config: Config, vad=None):
    """Construct AgentSession + Simli avatar. Requires live keys + SDK.

    ``vad`` may be a prewarmed VAD from the job process userdata; when
    absent it is loaded here (slower first session, same behaviour).
    """
    config.require_live()
    from livekit.agents import AgentSession
    from livekit.plugins import cartesia, deepgram, openai, simli

    if config.llm_provider == "groq":
        # Groq OpenAI-compatible endpoint; chosen for low TTFT (latency
        # gate). OpenRouter remains the fallback via LLM_PROVIDER.
        llm_kwargs = {"model": config.groq_model,
                      "api_key": config.groq_api_key,
                      "base_url": "https://api.groq.com/openai/v1",
                      "temperature": LLM_TEMPERATURE,
                      # Reasoning models spend tokens before visible text;
                      # low effort + headroom avoids empty replies.
                      "max_completion_tokens": 300,
                      "extra_body": {"reasoning_effort": "low"}}
    else:
        llm_kwargs = {"model": config.llm_model, "api_key": config.llm_api_key,
                      "temperature": LLM_TEMPERATURE,
                      "max_completion_tokens": LLM_MAX_COMPLETION_TOKENS}
    if config.llm_provider != "groq" and config.llm_base_url:
        llm_kwargs["base_url"] = config.llm_base_url
        if "openrouter" in config.llm_base_url:
            # Measured 2026-12-27 from Hyderabad VM: default routing TTFT
            # 629-1103ms, sort=latency 566-614ms. Latency gate needs it.
            llm_kwargs["extra_body"] = {"provider": {"sort": "latency"}}
    llm = openai.LLM(**llm_kwargs)
    if config.llm_provider == "groq" and config.llm_api_key:
        # Groq free tier hit its 100 requests/day cap mid-session
        # 2026-12-27 and the session died. Fall back to OpenRouter
        # automatically instead of dropping the meeting.
        from livekit.agents import llm as lk_llm
        fallback_kwargs = {"model": config.llm_model,
                           "api_key": config.llm_api_key,
                           "temperature": LLM_TEMPERATURE,
                           "max_completion_tokens": LLM_MAX_COMPLETION_TOKENS}
        if config.llm_base_url:
            fallback_kwargs["base_url"] = config.llm_base_url
            if "openrouter" in config.llm_base_url:
                fallback_kwargs["extra_body"] = {"provider": {"sort": "latency"}}
        llm = lk_llm.FallbackAdapter(
            [llm, openai.LLM(**fallback_kwargs)],
            attempt_timeout=4.0, max_retry_per_llm=0)
    session = AgentSession(
        vad=vad if vad is not None else load_vad(),
        turn_handling={
            "endpointing": {"mode": "fixed",
                            "min_delay": ENDPOINTING_MIN_DELAY_S,
                            "max_delay": ENDPOINTING_MAX_DELAY_S},
            # max_retries 1: preemptive retries burn Groq free-tier
            # daily requests (100/day cap hit 2026-12-27).
            "preemptive_generation": {"enabled": True,
                                      "preemptive_tts": True,
                                      "max_retries": 1},
            "interruption": {"enabled": True,
                             "min_duration": INTERRUPTION_MIN_DURATION_S},
        },
        # Multilingual Nova-3: the plugin language list has en-IN/hi/multi
        # but no Telugu ("te"), so Telugu STT is a live-gate risk to prove,
        # not a promised capability. Default en-US would fail Hindi outright.
        stt=deepgram.STT(model=config.deepgram_model,
                         api_key=config.deepgram_api_key,
                         language="multi", language_hint=["en", "hi"]),
        llm=llm,
        tts=_build_tts(config, cartesia, deepgram),
    )
    avatar = simli.AvatarSession(
        simli_config=simli.SimliConfig(
            api_key=config.simli_api_key,
            face_id=config.simli_face_id,
            # Plugin defaults are 600s session / 30s idle, which would kill
            # a 60-minute meeting and any 30s pause. Set the session cap
            # from our own cost cap and idle to Simli's API default 300s.
            max_session_length=config.max_session_minutes * 60,
            max_idle_time=300,
        ),
        # Participant name belongs on AvatarSession, not SimliConfig
        # (verified on livekit-agents 1.8.13; wrong placement raises).
        avatar_participant_name="Viswatra AI Representative - disclosed AI",
    )
    return session, avatar


def attach_latency_metrics(session, runtime: TwinRuntime) -> None:
    """Feed SDK per-turn metrics into the latency gate.

    Assistant ChatMessage.metrics carries e2e_latency (user stopped
    speaking -> avatar started speaking, playback included) on
    livekit-agents 1.8.13. Missing/invalid metrics leave the turn
    unmeasured; nothing is inferred.
    """
    def _on_item(event):
        item = getattr(event, "item", None)
        if getattr(item, "role", None) != "assistant":
            return
        if runtime.latency.record_sdk_metrics(getattr(item, "metrics", None)):
            # One line per measured turn so the 30-turn latency gate can
            # be read straight from worker.log. Milliseconds only - never
            # transcript text or any secret.
            stages = runtime.latency.sdk_stage_ms
            def _last(name):
                values = stages.get(name) or []
                return values[-1] if values else -1.0
            log.info("turn latency e2e_ms=%.1f turn=%d llm_ttft_ms=%.1f "
                     "tts_ttfb_ms=%.1f playback_ms=%.1f",
                     runtime.latency.sdk_totals_ms[-1],
                     len(runtime.latency.sdk_totals_ms),
                     _last("llm_node_ttft"), _last("tts_node_ttfb"),
                     _last("playback_latency"))

    session.on("conversation_item_added", _on_item)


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
                timed_text(), runtime.config.display_name,
                runtime.reply_language)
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

        def _set_tts_language(self):
            # Cartesia TTS defaults to language="en"; Telugu/Hindi script
            # must be synthesised with the matching language or it reads
            # as garbled English. update_options verified on 1.8.13.
            tts = getattr(self.session, "tts", None)
            update = getattr(tts, "update_options", None)
            if update is not None:
                try:
                    update(language=runtime.reply_language)
                except Exception:
                    log.warning("TTS language switch failed", exc_info=True)

        async def on_user_turn_completed(self, turn_ctx, new_message):
            # Signature + StopResponse verified on livekit-agents 1.8.13.
            text = getattr(new_message, "text_content", "") or ""
            runtime.begin_turn()
            canned = runtime.handle_user_text(text)
            self._set_tts_language()
            if canned:
                await self.session.say(runtime.handle_agent_text(canned))
                try:
                    from livekit.agents import StopResponse
                    raise StopResponse()
                except ImportError:
                    log.warning("StopResponse unavailable; LLM may also reply - verify SDK version")
            else:
                # Force reply language for this turn only.
                try:
                    turn_ctx.add_message(
                        role="system",
                        content=REPLY_INSTRUCTIONS[runtime.reply_language])
                except Exception:
                    log.warning("turn language instruction failed",
                                exc_info=True)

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
