"""Cartesia credit estimation (credit-light operation, 2026-12-27).

Cartesia Pro: 100,000 credits/month ~= 133 minutes of generated speech,
i.e. roughly 1 credit per spoken character. This is an estimate for
budget awareness only; the provider dashboard is the source of truth.
"""
from __future__ import annotations

CREDITS_PER_CHAR = 1.0
MONTHLY_CREDITS = 100_000


def estimate_credits(text: str) -> float:
    """Estimated Cartesia credits to speak ``text`` (0 for empty)."""
    if not text:
        return 0.0
    return len(text.strip()) * CREDITS_PER_CHAR


class CreditMeter:
    """Per-session spoken-text credit estimate with a soft warning."""

    def __init__(self, warn_at: float = 5_000):
        self.warn_at = warn_at
        self.spoken_chars = 0
        self.turns = 0
        self._warned = False

    def record(self, text: str) -> float:
        credits = estimate_credits(text)
        if credits:
            self.spoken_chars += len(text.strip())
            self.turns += 1
        return credits

    @property
    def estimated_credits(self) -> float:
        return self.spoken_chars * CREDITS_PER_CHAR

    @property
    def estimated_minutes(self) -> float:
        # ~750 spoken chars/minute at natural pace.
        return self.spoken_chars / 750.0

    def should_warn(self) -> bool:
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
            "monthly_credit_budget": MONTHLY_CREDITS,
            "estimated_budget_pct": round(
                100.0 * self.estimated_credits / MONTHLY_CREDITS, 2),
        }
