"""Cartesia credit estimation (credit-light operation, 2026-12-27).

Cartesia Pro: 100,000 credits/month ~= 133 minutes of generated speech,
i.e. roughly 1 credit per spoken character. This is an estimate for
budget awareness only; the provider dashboard is the source of truth.

Counting rule (audit #3): count the actual provider-bound TTS text
exactly once, at the last text stage before synthesis
(``pipeline.guard_tts_text_stream``). Streamed LLM chunks, canned
replies and the disclosure greeting all pass through that stream, so
nothing is counted in ``handle_agent_text`` any more (that double
counted canned/disclosure text and missed streamed LLM text).
Suppressed chunks (disclosure gate, human takeover, repeated
language notice) never reach the provider and are never counted; a
substituted notice is counted as the text actually spoken.

A "turn" is one TTS stream (one ``begin_stream``/``end_stream``
pair) that produced at least one spoken character, never one chunk.
"""
from __future__ import annotations

from contextlib import contextmanager

CREDITS_PER_CHAR = 1.0
MONTHLY_CREDITS = 100_000


def estimate_credits(text: str) -> float:
    """Estimated Cartesia credits to speak ``text`` (0 for empty)."""
    if not text:
        return 0.0
    return len(text.strip()) * CREDITS_PER_CHAR


class CreditMeter:
    """Per-session spoken-text credit estimate with a soft warning."""

    def __init__(self, warn_at: float = 5_000,
                 monthly_credits: float = MONTHLY_CREDITS):
        self.warn_at = warn_at
        # Per-account plan budget (product for all users): default is
        # the current plan, callers on other plans pass their own.
        self.monthly_credits = monthly_credits \
            if monthly_credits and monthly_credits > 0 else MONTHLY_CREDITS
        self.spoken_chars = 0
        self.turns = 0
        self._warned = False
        # Per-stream state keyed by stream token, so interleaved
        # streams (e.g. preemptive TTS overlapping a canned reply)
        # cannot reset each other's turn/whitespace accounting.
        # Whitespace between chunks is provider-bound text too
        # ("Hello " + "world."), but leading/trailing whitespace of
        # the whole stream is not spoken: pending whitespace counts
        # only once a later chunk proves it was internal, and
        # end_stream() discards trailing whitespace.
        self._streams = {}        # token -> [started, counted, pending]
        self._next_token = 0
        self._current_token = None

    # -- stream (chunk) API -------------------------------------------
    def begin_stream(self) -> int:
        """Start one provider-bound TTS stream; returns its token."""
        self._next_token += 1
        token = self._next_token
        self._streams[token] = [False, False, 0]
        self._current_token = token
        return token

    def end_stream(self, token=None) -> None:
        """End a stream (default: current); trailing ws discarded."""
        if token is None:
            token = self._current_token
        self._streams.pop(token, None)
        if self._current_token == token:
            self._current_token = None

    @contextmanager
    def stream(self):
        token = self.begin_stream()
        try:
            yield self
        finally:
            self.end_stream(token)

    def record_chunk(self, text: str, token=None) -> float:
        """Count one provider-bound chunk of a stream.

        Chunks of one stream accumulate into a single turn. Calling
        this without ``begin_stream`` treats the chunk as its own
        one-chunk stream (counted immediately, whitespace trimmed)
        so no caller can silently lose or double-count text.
        """
        if not text:
            return 0.0
        if token is None:
            token = self._current_token
        state = self._streams.get(token) if token is not None else None
        if state is None:
            with self.stream():
                return self.record_chunk(text, self._current_token)
        started, counted_turn, pending_ws = state
        stripped = text.strip()
        if not stripped:
            if started:
                state[2] = pending_ws + len(text)
            return 0.0
        trailing_ws = len(text) - len(text.rstrip())
        leading_ws = len(text) - len(text.lstrip())
        counted = len(stripped)
        if started:
            # Whitespace before this chunk (trailing of the previous
            # chunk, whitespace-only chunks, leading of this chunk)
            # is internal provider-bound text.
            counted += pending_ws + leading_ws
        state[0] = True
        state[2] = trailing_ws
        self.spoken_chars += counted
        if not counted_turn:
            state[1] = True
            self.turns += 1
        return counted * CREDITS_PER_CHAR

    def record(self, text: str) -> float:
        """Count a complete spoken text as one turn (legacy API)."""
        if not text or not text.strip():
            return 0.0
        token = self.begin_stream()
        try:
            return self.record_chunk(text, token)
        finally:
            self.end_stream(token)

    @property
    def estimated_credits(self) -> float:
        return self.spoken_chars * CREDITS_PER_CHAR

    @property
    def estimated_minutes(self) -> float:
        # ~750 spoken chars/minute at natural pace.
        return self.spoken_chars / 750.0

    def should_warn(self) -> bool:
        """True exactly once, when the estimate crosses ``warn_at``."""
        if not self._warned and self.estimated_credits >= self.warn_at:
            self._warned = True
            return True
        return False

    def summary(self) -> dict:
        return {
            "spoken_chars": self.spoken_chars,
            "spoken_turns": self.turns,
            "estimated_credits": round(self.estimated_credits, 1),
            "estimated_speech_minutes": round(self.estimated_minutes, 2),
            "monthly_credit_budget": self.monthly_credits,
            "estimated_budget_pct": round(
                100.0 * self.estimated_credits / self.monthly_credits, 2),
        }
