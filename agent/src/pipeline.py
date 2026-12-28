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

import asyncio
import logging
import time
import uuid
from pathlib import Path

from .backend_sync import BackendSyncClient
from .config import Config
from .consent import (ConsentError, ConsentStore, is_agent_participant,
                      participant_consent_subject)
from .cost import CostCapExceeded, CostGuard
from .credits import CreditMeter
from .guardrails import (canned_reply, check_input, intercept_text_stream,
                         sanitize_output)
from .language import (REPLY_INSTRUCTIONS, SWITCH_ACK, SWITCH_ACK_INSTRUCTION,
                       SWITCH_ACK_SHORT, TTS_LANGUAGE_NOTICE,
                       detect_language, detect_language_request,
                       safe_tts_text, script_language, switch_request_only,
                       tts_supports_language)
from .knowledge import KnowledgeBase, classify_turn
from .latency import LatencyTracker, TurnTimer
from .notes import (SessionNotes, has_next_step_intent, load_encryption_key,
                    purge_expired)
from .prompt import build_system_prompt, greeting

log = logging.getLogger("ai-twin-agent")

# Usage checkpoint cadence: persisted into the reservation so a crash
# loses at most this much uncounted usage (audit #2 item 7).
CHECKPOINT_INTERVAL_S = 30.0


class DisclosureError(RuntimeError):
    """Conversation attempted before disclosure playback was confirmed."""


class AudioSuppressedError(DisclosureError):
    """Turn attempted while agent audio is suppressed (consent revoked).

    Subclasses DisclosureError so the turn handler drops the turn
    fail-closed through the same path as takeover/disclosure blocks.
    """


class HumanTakeoverError(DisclosureError):
    """User turn attempted while a human has taken over the meeting.

    Subclasses DisclosureError so the agent turn handler drops the
    turn (StopResponse) through the same fail-closed path: while
    takeover is active the agent must not reply, speak or take notes
    on the human's conversation.
    """


AGENT_DIR = Path(__file__).resolve().parent.parent


class TwinRuntime:
    """Per-session state: consent, cost reservation, notes, latency, policy.

    ``start()`` must succeed before any paid provider is touched: it
    verifies server-side consent (meeting + notes scopes) and atomically
    reserves min(remaining monthly, session cap) minutes. ``finish()``
    settles actual minutes, writes encrypted notes and purges expired ones.
    """

    def __init__(self, config: Config, platform="", client="", goal="",
                 consent_subject="", backend_sync=None):
        self.config = config
        self.kb = KnowledgeBase.load(AGENT_DIR / "knowledge.json")
        self.notes = SessionNotes(
            session_id=datetime_id(), platform=platform, client=client,
            goal=goal, retention_days=config.notes_retention_days)
        self.latency = LatencyTracker(budget_ms=config.latency_budget_ms)
        self.credits = CreditMeter()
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
        # Set when a switch request arrives with a real question: the
        # LLM reply must acknowledge briefly, then answer in full.
        self._switch_ack_pending = False
        # English fallback notice spoken at most once per session
        # (live test 2026-12-27: repeated notice every turn).
        self._tts_notice_sent = False
        self._tts_language_warned = False
        # Per-participant consent (audit #2 item 2): identity -> subject
        # for every authenticated human; re-checked on every turn/poll.
        self._participant_subjects = {}
        self._last_checkpoint_monotonic = 0.0
        # Disclosure gate (audit #2 item 9): armed when the live agent
        # starts speaking the greeting; conversation is blocked until
        # playback completion is confirmed, and only then is
        # notes.disclosure_given set.
        self.disclosure_state = "pending"  # pending|confirmed|failed
        self._disclosure_gate_armed = False
        self._disclosure_in_progress = False
        # Human takeover (audit #3) + external audio control (audit
        # 2026-12-28): operator room-data takeover and backend session
        # "paused" state are tracked separately so releasing one never
        # cancels the other; takeover_active is their union and the
        # TTS guard suppresses all speech while it is set.
        self._operator_takeover = False
        self._external_takeover = False
        self.takeover_active = False
        self._pending_external_acks = []
        # Separate ack states (audit P0/P1): consent-revocation ack
        # and control (takeover/resume) ack are independent
        # obligations. Acking one must never mark the other done,
        # and a control ack owed without a state transition (e.g.
        # takeover requested while already paused, or after an agent
        # restart) must still be sent exactly once per control key.
        self._consent_ack_state = "none"  # none|sent|queued_or_failed
        self._control_ack_state = "none"  # none|sent|queued_or_failed
        self._last_control_ack_key = None
        self._last_control_ack_active = None
        # Consent revocation suppression: set the moment consent is
        # found revoked/unverifiable, before any stop/ack completes,
        # so no further audio can be generated or played.
        self.consent_revoked = False
        self.audio_suppressed = False
        self._suppression_reason = ""
        self._consent_ack_sent = False
        # Backend sync + authoritative consent (audit 2026-12-28):
        # BACKEND_URL + credential makes the backend the consent
        # authority; the session is mapped from room/participant
        # metadata or backend lookup, BACKEND_SESSION_ID is fallback.
        self.backend = backend_sync or BackendSyncClient.from_config(config)
        if getattr(self.backend, "partially_configured", False):
            log.warning("Backend sync partially configured (need "
                        "BACKEND_URL and BACKEND_API_TOKEN and/or "
                        "BACKEND_AGENT_SECRET); backend sync disabled, "
                        "local consent store remains authority")

    # -- lifecycle --------------------------------------------------------
    def start(self, participants=None, room=None):
        """Verify consent + reserve minutes. Raise before any paid call.

        ``participants`` (live room roster) is authenticated one by one:
        EVERY human participant needs active meeting+notes consent, not
        just the first with metadata (audit #2 item 2). The operator
        CONSENT_SUBJECT default may cover exactly one metadata-less
        participant at start (single-client deployment); it never covers
        additional or late-joining participants. With no roster at all
        (console/dry-run) the config subject alone is required.
        """
        # Startup reconcile (audit #2 item 7): a previous crashed
        # session's checkpointed minutes count before new minutes are
        # reserved, never silently refunded.
        # Map the backend session first (room metadata / participant
        # metadata / backend room lookup; env is only a fallback) so
        # authoritative consent polling targets the right session.
        # Production consent invariant (defence in depth: from_env and
        # require_live already reject this; a directly-constructed
        # Config must not start a consent-free live session either).
        if getattr(self.config, "is_production", False) \
                and not self.config.consent_required:
            raise ConsentError(
                "CONSENT_REQUIRED=false is not allowed in production; "
                "refusing to start")
        self.bind_backend_session(participants=participants, room=room)
        counted = self.cost.reconcile_expired()
        if counted:
            log.warning("Reconciled %d expired reservation(s), %.1f "
                        "checkpointed minute(s) counted as usage",
                        len(counted),
                        sum(c["minutes_counted"] for c in counted))
        if self.config.consent_required:
            if participants is not None:
                self.verify_participants(
                    participants, allow_config_fallback=True)
            if not self._participant_subjects:
                if self.consent_subject:
                    self._require_consent({self.consent_subject},
                                          force=True)
                elif self._backend_authoritative() \
                        and getattr(self.backend, "session_id", ""):
                    # Mapped backend session carries its own consent
                    # subject; the backend record is authoritative.
                    session = self._require_consent(set(), force=True)
                    self.consent_subject = str(
                        session.get("consent_subject")
                        or session.get("subject") or "").strip()
                else:
                    raise ConsentError(
                        "No consent subject for this session (participant "
                        "metadata or CONSENT_SUBJECT); refusing to start")
            self.notes.consent_scope = "meeting,notes"
        reservation = self.cost.reserve_session()
        self._flush_backend_outbox()
        self._started = True
        self.started_monotonic = time.monotonic()
        log.info("Session reserved %.1f minutes (cap %.0f, monthly %.0f)",
                 reservation.minutes, self.config.max_session_minutes,
                 self.config.max_monthly_minutes)
        return reservation

    def verify_participants(self, participants,
                            allow_config_fallback=False) -> dict:
        """Authenticate every human participant; fail closed (item 2).

        Already-registered identities are re-checked for revocation.
        A new identity without a consent_subject in its token metadata
        raises ConsentError - including late joiners, for whom the
        config-subject fallback is never available.
        """
        if not self.config.consent_required:
            return dict(self._participant_subjects)
        humans = [p for p in (participants or [])
                  if not is_agent_participant(p)]
        pending = {}
        for participant in humans:
            identity = str(getattr(participant, "identity", "") or "")
            known = self._participant_subjects.get(identity) if identity else None
            subject = participant_consent_subject(participant) or known
            if not subject and allow_config_fallback \
                    and len(humans) == 1 and self.consent_subject \
                    and not self._participant_subjects:
                subject = self.consent_subject
            if not subject:
                raise ConsentError(
                    "Participant without authenticated consent subject "
                    f"(identity={identity or 'unknown'}); refusing session")
            pending[identity or subject] = subject
        self._last_verified_subjects = set(pending.values())
        if pending:
            # One unified check: backend-authoritative when configured
            # (revocation there overrides any local grant), else the
            # local consent store for every subject/scope.
            self._require_consent(set(pending.values()))
            self._participant_subjects.update(pending)
        return dict(self._participant_subjects)

    def verify_participant(self, participant) -> dict:
        """Late-joiner gate: one new participant, no config fallback."""
        return self.verify_participants([participant],
                                        allow_config_fallback=False)

    def check_live_limits(self, participants=None) -> None:
        """Per-turn/poll gate: all consent active + inside allowance.

        Consent is backend-authoritative when the backend is
        configured (polled by the 2s watchdog in src/main.py, so a
        backend revocation suppresses audio and stops the session
        without waiting for a turn); otherwise the local store is
        checked. Any consent failure suppresses audio immediately,
        before the caller stops the session and acknowledges.
        Also checkpoints elapsed usage into the reservation (throttled)
        so a crash cannot refund spent minutes (audit #2 item 7).
        """
        try:
            verified = set()
            if participants is not None:
                self.verify_participants(participants)
                # Only subjects checked in THIS call count as verified;
                # known subjects absent from the roster are re-checked
                # below (revocation during silence / empty roster).
                verified = set(getattr(
                    self, "_last_verified_subjects", set()))
            if self.config.consent_required:
                subjects = set(self._participant_subjects.values())
                if not subjects and self.consent_subject:
                    subjects = {self.consent_subject}
                remaining = subjects - verified
                if remaining or (not subjects
                                 and self._backend_authoritative()
                                 and getattr(self.backend,
                                             "session_id", "")):
                    self._require_consent(remaining)
        except ConsentError:
            self.suppress_audio("consent_revoked")
            raise
        elapsed = self.elapsed_minutes()
        self.cost.check_session(elapsed)
        self._checkpoint(elapsed)

    # -- unified consent authority ---------------------------------------
    def _backend_authoritative(self) -> bool:
        return bool(getattr(self.backend, "authoritative", False)
                    and callable(getattr(self.backend,
                                         "require_consent", None)))

    def _require_consent(self, subjects, force=False) -> dict:
        """Require active meeting+notes consent for every subject.

        Backend-authoritative when configured: a backend revocation
        or unverifiable backend state fails closed even if the local
        store still shows a grant, and a backend grant is sufficient
        without a duplicate local record. Returns the backend session
        record ({} for local checks).
        """
        subjects = {str(s).strip() for s in subjects or ()
                    if str(s).strip()}
        if self._backend_authoritative():
            session = self.backend.require_consent(
                subjects, force=force)
            self._sync_external_takeover(session)
            return session or {}
        for subject in subjects:
            for scope in ("meeting", "notes"):
                self.consent_store.require(subject, scope)
        return {}

    def bind_backend_session(self, participants=None, room=None) -> str:
        """Map the backend session from room/participant metadata or
        backend room lookup; BACKEND_SESSION_ID is only a fallback."""
        resolve = getattr(self.backend, "resolve_session", None)
        if not callable(resolve):
            return getattr(self.backend, "session_id", "") or ""
        try:
            return resolve(participants=participants, room=room) or ""
        except Exception:
            log.warning("Backend session mapping failed",
                        exc_info=True)
            return getattr(self.backend, "session_id", "") or ""

    def _flush_backend_outbox(self) -> None:
        flush = getattr(self.backend, "flush_outbox", None)
        if not callable(flush):
            return
        try:
            remaining = flush()
            if remaining:
                log.warning("Backend outbox still has %d queued "
                            "item(s)", remaining)
        except Exception:
            log.warning("Backend outbox flush failed", exc_info=True)

    # -- audio suppression / acknowledgements ------------------------------
    def suppress_audio(self, reason="consent_revoked") -> None:
        """Suppress all agent audio immediately (idempotent)."""
        if reason.startswith("consent"):
            self.consent_revoked = True
        if not self.audio_suppressed:
            self.audio_suppressed = True
            self._suppression_reason = reason
            log.warning("Agent audio suppressed immediately: %s", reason)
            self.notes.add_follow_up(
                "Session stopped: consent not active")

    def is_audio_suppressed(self) -> bool:
        return bool(self.audio_suppressed or self.is_takeover_active())

    def ack_states(self) -> dict:
        """Consent vs control ack obligations, tracked separately."""
        return {
            "consent_ack": self._consent_ack_state,
            "control_ack": self._control_ack_state,
            "control_ack_active": self._last_control_ack_active,
        }

    def ack_consent_revocation(self) -> bool:
        """Backend ack event for revocation + suppression (once)."""
        if self._consent_ack_sent:
            return True
        if not getattr(self.backend, "configured", False):
            self._consent_ack_state = "queued_or_failed"
            return False
        payload = {"agent_session_id": self.notes.session_id,
                   "audio_suppressed": True,
                   "reason": self._suppression_reason
                   or "consent_revoked"}
        try:
            # Client method is consent_revoked_ack (command-bound);
            # consent_revocation_ack is the event type / legacy name.
            ack = getattr(self.backend, "consent_revoked_ack", None) \
                or getattr(self.backend, "consent_revocation_ack", None)
            ok = ack(payload) if callable(ack) else \
                self.backend.post_event("consent_revocation_ack", payload)
        except Exception:
            log.warning("Backend consent-revocation ack failed",
                        exc_info=True)
            self._consent_ack_state = "queued_or_failed"
            return False
        self._consent_ack_sent = bool(ok)
        # False means queued in the durable outbox or failed: not
        # "sent", and it never touches the control ack state.
        self._consent_ack_state = "sent" if ok else "queued_or_failed"
        return bool(ok)

    def ack_takeover(self, active: bool, source="operator") -> bool:
        """Backend ack event for external audio control.

        Independent of the consent ack: a takeover/resume ack never
        satisfies a consent-revocation ack and vice versa.
        """
        if not getattr(self.backend, "configured", False):
            self._control_ack_state = "queued_or_failed"
            return False
        payload = {"agent_session_id": self.notes.session_id,
                   "audio_suppressed": bool(active)
                   or self.is_audio_suppressed()}
        try:
            ack = getattr(self.backend, "takeover_ack", None)
            if callable(ack):
                ok = bool(ack(active, source=source, payload=payload))
            else:
                ok = bool(self.backend.post_event(
                    "takeover_ack",
                    {"takeover": bool(active), "source": source,
                     **payload}))
        except Exception:
            log.warning("Backend takeover ack failed", exc_info=True)
            self._control_ack_state = "queued_or_failed"
            return False
        self._control_ack_state = "sent" if ok else "queued_or_failed"
        self._last_control_ack_active = bool(active)
        return ok

    def ack_pending_control(self) -> bool:
        """Ack a pending backend control command (e.g. emergency
        stop) on the stop path. Separate from the consent ack: a
        terminated session may owe both, and each is discharged
        with its own command_id."""
        pending = getattr(self.backend,
                          "pending_control_command_id", "")
        if not pending:
            return True
        return self.ack_takeover(True, source="session_stop")

    def _checkpoint(self, elapsed_minutes=None, force=False) -> None:
        if not self._started or self.cost.reservation is None:
            return
        now = time.monotonic()
        if not force and now - self._last_checkpoint_monotonic \
                < CHECKPOINT_INTERVAL_S:
            return
        self._last_checkpoint_monotonic = now
        self.cost.checkpoint(
            self.elapsed_minutes() if elapsed_minutes is None
            else elapsed_minutes)

    def system_prompt(self) -> str:
        return build_system_prompt(
            self.config.display_name, self.config.languages,
            self.kb.as_prompt_block(), self.notes.goal,
            mode=getattr(self.config, "meeting_mode", "participate"),
            template=getattr(self.config, "agency_template", ""),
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

    # -- disclosure gate (audit #2 item 9) --------------------------------
    def arm_disclosure_gate(self) -> None:
        self._disclosure_gate_armed = True

    @property
    def disclosure_confirmed(self) -> bool:
        return self.disclosure_state == "confirmed"

    def conversation_blocked(self) -> bool:
        """True while live conversation must wait for disclosure."""
        return self._disclosure_gate_armed and not self.disclosure_confirmed

    # -- human takeover / external audio control --------------------------
    def _sync_takeover_flag(self) -> None:
        self.takeover_active = bool(self._operator_takeover
                                    or self._external_takeover)

    def set_takeover(self, active: bool) -> bool:
        """Operator takeover; returns True when it changed."""
        active = bool(active)
        changed = active != self._operator_takeover
        self._operator_takeover = active
        self._sync_takeover_flag()
        if changed:
            log.warning("Human takeover %s",
                        "ACTIVE: agent speech/turns suppressed"
                        if active else "ended: agent resumed")
        return changed

    def set_external_takeover(self, active: bool,
                              source="backend_session_paused") -> bool:
        """External (backend) audio control; ack on every transition.

        A backend session status of "paused" suppresses agent audio
        exactly like operator takeover; returning to an active status
        releases only the external hold. Each transition is
        acknowledged to the backend immediately and queued for a room
        ack by the watchdog (consume_external_takeover_ack).
        """
        active = bool(active)
        changed = active != self._external_takeover
        if not changed:
            return False
        self._external_takeover = active
        self._sync_takeover_flag()
        log.warning("External audio control %s (%s)",
                    "ACTIVE: agent speech/turns suppressed"
                    if active else "released", source)
        # Queue, never overwrite: a pause+resume inside one watchdog
        # interval must publish both acks, in order.
        self._pending_external_acks.append({
            "takeover": active,
            "state": "takeover" if active else "resumed",
            "audio_suppressed": self.is_audio_suppressed(),
            "source": source,
        })
        self.ack_takeover(active, source=source)
        return True

    def _sync_external_takeover(self, session) -> None:
        session = session or {}
        note = getattr(self.backend, "note_session_ack_state", None)
        if callable(note):
            note(session)
        status = str(session.get("status") or "")
        changed = False
        if status == "paused":
            changed = self.set_external_takeover(True)
        elif status in ("created", "consented", "active"):
            changed = self.set_external_takeover(False)
        # Control ack owed even without a transition (takeover while
        # already paused, resume while already active, agent restart
        # mid-control): ack the current state once per control key.
        # A transition above already acked this exact state.
        if session.get("control_ack_required"):
            key = (str(session.get("control_action") or ""), status,
                   str(session.get("version") or ""),
                   str(session.get("updated_at") or ""))
            if changed:
                self._last_control_ack_key = key
            elif key != self._last_control_ack_key:
                self._last_control_ack_key = key
                active = status == "paused"
                self._pending_external_acks.append({
                    "takeover": active,
                    "state": "takeover" if active else "resumed",
                    "audio_suppressed": self.is_audio_suppressed(),
                    "source": "backend_control_ack",
                })
                self.ack_takeover(active,
                                  source="backend_control_ack")

    def consume_external_takeover_ack(self):
        if not self._pending_external_acks:
            return None
        return self._pending_external_acks.pop(0)

    def is_takeover_active(self) -> bool:
        return bool(getattr(self, "_operator_takeover", False)
                    or getattr(self, "_external_takeover", False)
                    or getattr(self, "takeover_active", False))

    async def deliver_disclosure(self, say) -> bool:
        """Speak the disclosure greeting; confirm only after playback.

        ``say(text)`` returns a SpeechHandle (wait_for_playout /
        interrupted / exception) or an awaitable. notes.disclosure_given
        is set ONLY after confirmed, uninterrupted playback; failure or
        interruption leaves the gate blocked and returns False so the
        caller ends the session fail-closed.
        """
        self.arm_disclosure_gate()
        self._disclosure_in_progress = True
        try:
            if self.is_audio_suppressed():
                raise DisclosureError(
                    "Audio suppressed; disclosure not delivered")
            handle = say(self.handle_agent_text(
                greeting(self.config.display_name)))
            wait = getattr(handle, "wait_for_playout", None)
            if callable(wait):
                await wait()
            elif handle is not None:
                import inspect
                if inspect.isawaitable(handle):
                    await handle
            if getattr(handle, "interrupted", False):
                raise DisclosureError("Disclosure playback was interrupted")
            if self.is_audio_suppressed():
                # Speech was suppressed mid-disclosure: playback of
                # silence must never count as confirmed disclosure.
                raise DisclosureError(
                    "Human takeover during disclosure playback")
            exception = getattr(handle, "exception", None)
            if callable(exception):
                try:
                    error = exception()
                except Exception:
                    error = None
                if error is not None:
                    raise DisclosureError(
                        f"Disclosure playback failed: {error}")
        except Exception as exc:
            self.disclosure_state = "failed"
            self.notes.disclosure_given = False
            log.warning("Disclosure not confirmed; blocking conversation: %s",
                        exc)
            return False
        finally:
            self._disclosure_in_progress = False
        self.disclosure_state = "confirmed"
        self.notes.disclosure_given = True
        if self.backend.configured:
            # Sync off the event loop; client never raises (3s cap).
            # Guarded anyway: backend trouble must not un-confirm a
            # disclosure that was actually played.
            try:
                await asyncio.to_thread(
                    self.backend.disclosure_confirmed,
                    {"agent_session_id": self.notes.session_id})
            except Exception:
                log.warning("Backend disclosure sync failed",
                            exc_info=True)
        return True

    # -- TTS language safety (audit #2 item 5) ----------------------------
    def tts_can_speak(self, language: str) -> bool:
        return tts_supports_language(self.config.tts_provider, language,
                                     self.config.deepgram_tts_model)

    def spoken_language(self) -> str:
        """Language replies will actually be spoken in."""
        return self.reply_language if self.tts_can_speak(
            self.reply_language) else "en"

    def reply_instruction(self) -> str:
        """Per-turn LLM language instruction; consumes switch-ack flag."""
        instruction = REPLY_INSTRUCTIONS[self.spoken_language()]
        if self._switch_ack_pending:
            self._switch_ack_pending = False
            instruction += SWITCH_ACK_INSTRUCTION
        return instruction

    def consume_tts_notice(self) -> bool:
        """True once per session: speak the fallback notice a single time."""
        if self._tts_notice_sent:
            return False
        self._tts_notice_sent = True
        return True

    def _canned(self, category: str) -> str:
        """Canned reply in a language the TTS voice can actually speak."""
        if self.tts_can_speak(self.reply_language):
            return canned_reply(category, self.reply_language,
                                self.config.display_name)
        log.warning("TTS provider %s cannot speak %s; using English "
                    "notice + English reply instead of garbled script",
                    self.config.tts_provider, self.reply_language)
        notice = TTS_LANGUAGE_NOTICE + " " if self.consume_tts_notice() else ""
        return notice + canned_reply(category, "en",
                                     self.config.display_name)

    def handle_user_text(self, text: str):
        """Return a canned reply when policy/knowledge decides, else None (LLM).

        Consent revocation or cost-cap expiry returns a stop reply instead
        of letting the LLM continue; the caller ends the session after it.
        """
        if self.audio_suppressed:
            raise AudioSuppressedError(
                "Agent audio suppressed; consent not active")
        if self.is_takeover_active():
            raise HumanTakeoverError(
                "Human takeover active; agent turn blocked")
        if self.conversation_blocked():
            raise DisclosureError(
                "Conversation blocked until disclosure playback is "
                "confirmed")
        self._last_question = (text or "").strip()
        # Reply in the client's language (live finding 2026-12-27:
        # Telugu/Hindi questions got English answers). Explicit switch
        # requests ("speak in Telugu") set a persistent preference;
        # a Telugu/Hindi question also switches; English questions keep
        # the current preference until changed (live finding 2026-12-27).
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
            self.suppress_audio("consent_revoked")
            return self._canned("consent")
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
            return self._safe_spoken(result.reply)
        ack_prefix = ""
        if requested and switch_request_only(text):
            # Acknowledge in the newly chosen language; preference
            # persists for following turns until changed. If the TTS
            # voice cannot speak it (Aura English-only), say so in
            # English instead of garbling the acknowledgement.
            ack = (SWITCH_ACK[requested] if self.tts_can_speak(requested)
                   else (TTS_LANGUAGE_NOTICE if self.consume_tts_notice()
                         else "Understood. Please go ahead."))
            self.notes.add_qa(text, ack, source="language-switch")
            return ack
        if requested:
            # Switch + real question in one turn: never answer with
            # the acknowledgement alone (Hindi full-answer fix). The
            # LLM path gets an ack-then-answer instruction; canned
            # paths below get the one-line acknowledgement prefixed.
            self._switch_ack_pending = True
            if self.tts_can_speak(requested):
                ack_prefix = SWITCH_ACK_SHORT[requested] + " "
        # Grounding (audit fix): match in every language (native-script
        # tags included) so we know whether an approved answer exists.
        # Knowledge answer text is English-only; for Telugu/Hindi the LLM
        # phrases the same approved knowledge in-language (it is in the
        # system prompt), so a match there still goes to the LLM.
        kind = classify_turn(text)
        assessment = self.kb.assess(text)
        match = assessment.match
        if kind != "question" or has_next_step_intent(text):
            # Requirement statements, greetings, acknowledgements,
            # clarifications and next-step asks are conversation: the
            # LLM replies, and structured notes capture the turn.
            self.notes.extract_from_turn(text)
            return None
        if assessment.status == "ambiguous":
            # Top-2 approved entries are too close (audit #2 item 8):
            # clarify/defer, never guess between approved answers.
            self._switch_ack_pending = False
            reply = ack_prefix + self._canned("clarify")
            self.notes.add_qa(text, reply, source="knowledge-ambiguous")
            self.notes.add_follow_up(text.strip())
            return reply
        if match:
            if self.spoken_language() != "en":
                # LLM phrases the approved answer in-language.
                self.notes.extract_from_turn(text)
                return None
            self._switch_ack_pending = False
            safe = ack_prefix + self.handle_agent_text(match.entry.answer)
            self.notes.add_qa(text, safe, source="knowledge")
            return safe
        # Unknown factual/company question: never let the LLM invent an
        # answer. Deterministic follow-up in the reply language, saved
        # as an owed follow-up in the notes.
        self._switch_ack_pending = False
        reply = ack_prefix + self._canned("follow_up")
        self.notes.add_qa(text, reply, source="follow-up")
        self.notes.add_follow_up(text.strip())
        return reply

    def _safe_spoken(self, text: str) -> str:
        """Replace unspeakable-language text with the English notice."""
        spoken, _lang, substituted = safe_tts_text(
            text, self.reply_language, self.config.tts_provider,
            self.config.deepgram_tts_model)
        if substituted:
            log.warning("TTS provider %s cannot speak %s; substituted "
                        "English notice (never garble Telugu/Hindi)",
                        self.config.tts_provider,
                        script_language(text) or self.reply_language)
            if not self.consume_tts_notice():
                return "Understood. Please go ahead."
        return spoken

    def handle_agent_text(self, text: str) -> str:
        """Sanitize agent text. Credits are NOT counted here (audit #3):
        canned/disclosure text counted here was counted again when it
        reached TTS, while streamed LLM text was never counted. The
        single counting point is guard_tts_text_stream(), which sees
        the actual provider-bound text exactly once."""
        safe = sanitize_output(text, self.config.display_name,
                               self.spoken_language())
        if safe != text:
            log.warning("Blocked generated output; substituting policy reply")
        return safe

    def record_spoken_chunk(self, text: str, stream_token=None) -> float:
        """Count one provider-bound TTS chunk; warn once at threshold."""
        credits = self.credits.record_chunk(text, stream_token)
        if credits and self.credits.should_warn():
            log.warning("Credit estimate this session: %s",
                        self.credits.summary())
        return credits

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
        paths = ()
        try:
            paths = self.notes.write(
                self.config.sessions_dir, encryption_key=key,
                require_encryption=bool(key) or self._started)
            deleted = purge_expired(self.config.sessions_dir,
                                    self.config.notes_retention_days)
            if deleted:
                log.info("Retention purge deleted %d expired note "
                         "file(s)", len(deleted))
        finally:
            self._flush_backend_outbox()
            # Backend sync (audit #3) runs even if local notes write
            # failed; the client never raises and is inert unless
            # fully configured. Note first, then the finished event.
            if self.backend.configured:
                try:
                    self.backend.post_note(self.notes.to_dict())
                except Exception:
                    log.warning("Backend note sync failed",
                                exc_info=True)
                try:
                    self.backend.post_event("session_finished", {
                        "agent_session_id": self.notes.session_id,
                        "minutes_used": round(minutes, 2),
                        "disclosure_given": self.notes.disclosure_given,
                        "takeover_active": self.is_takeover_active(),
                        "audio_suppressed": self.is_audio_suppressed(),
                        "consent_revoked": self.consent_revoked,
                        "credits": self.credits.summary(),
                        "latency": {**self.latency.summary(),
                                    "gate": self.latency.gate_verdict()},
                        "notes_files_written": len(paths),
                    })
                except Exception:
                    log.warning("Backend session-finished sync failed",
                                exc_info=True)
        log.info("Session credit estimate: %s", self.credits.summary())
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
VAD_MIN_SILENCE_S = 0.35
ENDPOINTING_MIN_DELAY_S = 0.25
ENDPOINTING_MAX_DELAY_S = 1.5
# Deepgram finalises an utterance after this much silence; the SDK
# default 25ms cut words mid-sentence in his live test
# 2026-12-27 ("Telugu" heard as "Tenehu"). 300ms keeps words whole.
STT_ENDPOINTING_MS = 300
STT_UTTERANCE_END_MS = 1000
# Keyterm boosting (nova-3 keyterm param, verified SDK 1.8.13):
# language names + brand/service vocabulary clients actually say.
STT_KEYTERMS = [
    "Telugu", "Hindi", "English", "Viswatra", "తెలుగు", "हिंदी",
    "website", "software", "development", "application", "mobile app",
    "requirement", "requirements", "meeting", "services", "price",
    "quotation", "timeline", "Hyderabad", "Bhimavaram",
]
INTERRUPTION_MIN_DURATION_S = 0.3
# 160, not 120: a complete two-to-three sentence Telugu/Hindi answer
# in native script tokenises far denser than English and was being
# truncated mid-thought at 120. This is a ceiling only - the prompt's
# sentence limit governs actual length, so credits do not grow.
LLM_MAX_COMPLETION_TOKENS = 160
LLM_TEMPERATURE = 0.4


def load_vad():
    """Load Silero VAD (imports onnxruntime; ~171ms event-loop block on
    first use in live log, so call from worker setup/prewarm)."""
    from livekit.plugins import silero
    return silero.VAD.load(min_silence_duration=VAD_MIN_SILENCE_S)


def _build_tts(config, cartesia, deepgram):
    """Cartesia Samar voice primary; Deepgram Aura fallback.

    Cartesia free credits exhausted 2026-12-27 (HTTP 402 in live
    session). Aura uses the existing Deepgram credit and is ENGLISH
    ONLY: Telugu/Hindi replies are never fed to it (that garbles
    script) - the runtime speaks a safe English notice instead
    (audit #2 item 5, src/language.py). Cartesia is required for
    spoken Telugu/Hindi.
    """
    if config.tts_provider == "deepgram":
        return deepgram.TTS(model=config.deepgram_tts_model,
                            api_key=config.deepgram_api_key,
                            speed=0.95, mip_opt_out=True)
    return cartesia.TTS(
        model=config.cartesia_model,
        voice=config.cartesia_voice_id,
        # Slightly slower than default reads more human (live
        # feedback 2026-12-27: default voice felt robotic).
        speed=0.95,
        api_key=config.cartesia_api_key,
    )


def _groq_llm_kwargs(config):
    # Groq OpenAI-compatible endpoint; chosen for low TTFT (latency
    # gate). Reasoning models spend tokens before visible text; low
    # effort + headroom avoids empty replies.
    return {"model": config.groq_model,
            "api_key": config.groq_api_key,
            "base_url": "https://api.groq.com/openai/v1",
            "temperature": LLM_TEMPERATURE,
            "max_completion_tokens": 300,
            "extra_body": {"reasoning_effort": "low"}}


def _openrouter_llm_kwargs(config):
    kwargs = {"model": config.llm_model,
              "api_key": config.llm_api_key,
              "temperature": LLM_TEMPERATURE,
              "max_completion_tokens": LLM_MAX_COMPLETION_TOKENS}
    if config.llm_base_url:
        kwargs["base_url"] = config.llm_base_url
        if "openrouter" in config.llm_base_url:
            # Measured 2026-12-27 from Hyderabad VM: default routing
            # TTFT 629-1103ms, sort=latency 566-614ms. Latency gate
            # needs it.
            kwargs["extra_body"] = {"provider": {"sort": "latency"}}
    return kwargs


def _build_llm(config, openai, lk_llm):
    """Primary LLM + quota/timeout/rejection fallback (audit P0/P1).

    Groq free tier hit its 100 requests/day cap mid-session
    2026-12-27 and the session died; whichever provider is primary,
    the other is the automatic fallback when its key is configured,
    instead of dropping the meeting. max_retry_per_llm=0: a quota /
    rejected provider is never retried (no credit burn), the adapter
    fails over; attempt_timeout bounds a hung provider. No fallback
    is invented when the second key is absent.
    """
    if config.llm_provider == "groq":
        primary = openai.LLM(**_groq_llm_kwargs(config))
        fallback = openai.LLM(**_openrouter_llm_kwargs(config)) \
            if config.llm_api_key else None
    else:
        primary = openai.LLM(**_openrouter_llm_kwargs(config))
        fallback = openai.LLM(**_groq_llm_kwargs(config)) \
            if config.groq_api_key else None
    if fallback is None:
        return primary
    return lk_llm.FallbackAdapter(
        [primary, fallback], attempt_timeout=4.0,
        max_retry_per_llm=0, retry_on_chunk_sent=False)


def build_agent_session(config: Config, vad=None):
    """Construct AgentSession + Simli avatar. Requires live keys + SDK.

    ``vad`` may be a prewarmed VAD from the job process userdata; when
    absent it is loaded here (slower first session, same behaviour).
    """
    config.require_live()
    from livekit.agents import AgentSession
    from livekit.agents import llm as lk_llm
    from livekit.plugins import cartesia, deepgram, openai, simli

    llm = _build_llm(config, openai, lk_llm)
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
        # Multilingual Nova-3 with en/hi/te hints. Deepgram docs list
        # Telugu (te) as supported by Nova-3 multilingual streaming and
        # as a valid language_hint under language=multi:
        # https://developers.deepgram.com/docs/nova-3-language-prompting
        # https://developers.deepgram.com/docs/models-languages-overview
        # The pinned livekit-agents 1.8.13 plugin DeepgramLanguages
        # Literal lacks "te", but STT(language=...) accepts str and
        # language_hint is list[str] passed through unchecked (verified
        # in the installed SDK), so hinting "te" works without forking
        # the plugin. language="multi" (not monolingual "te") keeps
        # English/Hindi turns working in the same session.
        stt=deepgram.STT(model=config.deepgram_model,
                         api_key=config.deepgram_api_key,
                         language="multi",
                         language_hint=["en", "hi", "te"],
                         keyterm=STT_KEYTERMS,
                         endpointing_ms=STT_ENDPOINTING_MS,
                         utterance_end_ms=STT_UTTERANCE_END_MS,
                         smart_format=True,
                         filler_words=False,
                         mip_opt_out=True),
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


async def guard_tts_text_stream(chunks, runtime: TwinRuntime):
    """Last TTS guard + single credit-counting point (audit #3).

    Every provider-bound chunk is counted exactly once here, as it is
    yielded to TTS: streamed LLM chunks, canned replies and the
    disclosure greeting all pass through this stream. Suppressed
    chunks are never counted - speech before disclosure confirmation,
    speech during human takeover, and repeated language notices.
    A substituted English notice is counted as the notice text
    actually spoken, not the suppressed script. One stream counts as
    at most one spoken turn, however many chunks it carries.

    Language safety: each sentence chunk whose script the provider
    cannot speak is replaced once by the English notice; further
    such chunks are suppressed.
    """
    credits = getattr(runtime, "credits", None)
    record = getattr(runtime, "record_spoken_chunk", None)
    stream_token = credits.begin_stream() if credits is not None else None
    try:
        async for chunk in chunks:
            suppressed = getattr(runtime, "is_audio_suppressed", None)
            if callable(suppressed) and suppressed() or \
                    getattr(runtime, "takeover_active", False) or \
                    getattr(runtime, "audio_suppressed", False):
                log.warning("Suppressing speech: audio suppressed "
                            "(takeover or consent revoked)")
                continue
            if runtime.conversation_blocked() \
                    and not runtime._disclosure_in_progress:
                log.warning("Suppressing speech before disclosure "
                            "confirmed")
                continue
            spoken, _lang, substituted = safe_tts_text(
                chunk, runtime.reply_language,
                runtime.config.tts_provider,
                runtime.config.deepgram_tts_model)
            if substituted:
                log.warning("TTS provider %s cannot speak %s; "
                            "substituted English notice (never garble "
                            "Telugu/Hindi)",
                            runtime.config.tts_provider,
                            script_language(chunk)
                            or runtime.reply_language)
                if not runtime.consume_tts_notice():
                    continue
                out = spoken + " "
            else:
                out = chunk
            if callable(record):
                record(out, stream_token)
            elif credits is not None:
                credits.record_chunk(out, stream_token)
            yield out
    finally:
        if credits is not None:
            credits.end_stream(stream_token)


def set_tts_language(tts, runtime: TwinRuntime) -> bool:
    """Switch TTS synthesis language only where the provider supports it.

    Cartesia update_options(language=...) exists; Deepgram Aura
    update_options has no language parameter, so it is never called.
    Returns True when the switch was applied. Never raises.
    """
    if runtime.config.tts_provider != "cartesia":
        return False
    update = getattr(tts, "update_options", None)
    if update is None:
        return False
    try:
        import inspect
        if "language" not in inspect.signature(update).parameters:
            return False
    except (TypeError, ValueError):
        return False
    try:
        update(language=runtime.spoken_language())
        return True
    except Exception:
        if not runtime._tts_language_warned:
            runtime._tts_language_warned = True
            log.warning("TTS language switch failed", exc_info=True)
        return False


def make_agent_class(runtime: TwinRuntime):
    """Agent subclass: policy short-circuit per turn + TTS interception."""
    from livekit.agents import Agent

    class TwinAgent(Agent):
        def __init__(self):
            super().__init__(instructions=runtime.system_prompt())

        async def on_enter(self):
            # Disclosure flag only after confirmed playback (item 9);
            # uninterruptible so it cannot be talked over. Failure
            # ends the session fail-closed - no undisclosed meeting.
            confirmed = await runtime.deliver_disclosure(
                lambda text: self.session.say(
                    text, allow_interruptions=False))
            if not confirmed:
                log.warning("Disclosure unconfirmed; ending session")
                aclose = getattr(self.session, "aclose", None)
                if aclose is not None:
                    await aclose()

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

            safe_text = guard_tts_text_stream(
                intercept_text_stream(
                    timed_text(), runtime.config.display_name,
                    runtime.spoken_language()), runtime)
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
            # as garbled English. Deepgram Aura ALSO has update_options
            # but WITHOUT a language parameter (verified SDK 1.8.13) -
            # calling it raised TypeError every turn in the live
            # test 2026-12-27. Guard by provider + signature.
            set_tts_language(getattr(self.session, "tts", None), runtime)

        async def on_user_turn_completed(self, turn_ctx, new_message):
            # Signature + StopResponse verified on livekit-agents 1.8.13.
            text = getattr(new_message, "text_content", "") or ""
            if runtime.is_audio_suppressed():
                # Human has the meeting / consent revoked: no reply,
                # no notes, no LLM.
                log.warning("User turn blocked during human takeover")
                try:
                    from livekit.agents import StopResponse
                    raise StopResponse()
                except ImportError:
                    return
            runtime.begin_turn()
            try:
                canned = runtime.handle_user_text(text)
            except DisclosureError:
                # Blocked until disclosure confirms (item 9) or while
                # a human takeover is active (audit #3):
                # drop this turn, no LLM reply, user repeats after.
                log.warning("User turn blocked before disclosure "
                            "confirmation")
                try:
                    from livekit.agents import StopResponse
                    raise StopResponse()
                except ImportError:
                    return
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
                        content=runtime.reply_instruction())
                except Exception:
                    log.warning("turn language instruction failed",
                                exc_info=True)

    return TwinAgent


def consent_subject_from_participants(participants) -> str:
    """First explicit consent subject from participant metadata, else "".

    Retained for operator/logging use only: session authorisation must
    authenticate EVERY participant via TwinRuntime.verify_participants
    (audit #2 item 2), never this first-match helper alone. Identity/
    name are never treated as consent.
    """
    for participant in participants or []:
        subject = participant_consent_subject(participant)
        if subject:
            return subject
    return ""
