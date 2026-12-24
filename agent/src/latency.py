"""Per-turn latency tracking against the 1s response budget.

Stages (ms, measured from end of user speech):
  stt_final -> llm_first_token -> tts_first_audio -> avatar_first_frame
Total is avatar_first_frame when present, else the latest stage seen.
"""
from __future__ import annotations

import statistics
from dataclasses import dataclass, field

STAGES = ("stt_final", "llm_first_token", "tts_first_audio", "avatar_first_frame")


@dataclass
class TurnLatency:
    stt_final: float = None
    llm_first_token: float = None
    tts_first_audio: float = None
    avatar_first_frame: float = None

    def __post_init__(self):
        for stage in STAGES:
            value = getattr(self, stage)
            if value is not None and value < 0:
                raise ValueError(f"{stage} cannot be negative")

    @property
    def total_ms(self):
        for stage in reversed(STAGES):
            value = getattr(self, stage)
            if value is not None:
                return float(value)
        return None

    def within_budget(self, budget_ms=1000) -> bool:
        total = self.total_ms
        return total is not None and total <= budget_ms


@dataclass
class LatencyTracker:
    budget_ms: int = 1000
    turns: list = field(default_factory=list)

    def record(self, turn: TurnLatency) -> TurnLatency:
        self.turns.append(turn)
        return turn

    def _totals(self):
        return sorted(t.total_ms for t in self.turns if t.total_ms is not None)

    @staticmethod
    def _percentile(sorted_values, pct):
        if not sorted_values:
            return None
        if len(sorted_values) == 1:
            return sorted_values[0]
        rank = (pct / 100) * (len(sorted_values) - 1)
        low = int(rank)
        high = min(low + 1, len(sorted_values) - 1)
        frac = rank - low
        return sorted_values[low] + (sorted_values[high] - sorted_values[low]) * frac

    def summary(self) -> dict:
        totals = self._totals()
        if not totals:
            return {"turns": 0, "budget_ms": self.budget_ms}
        within = sum(1 for t in totals if t <= self.budget_ms)
        stage_medians = {}
        for stage in STAGES:
            values = [getattr(t, stage) for t in self.turns if getattr(t, stage) is not None]
            if values:
                stage_medians[stage] = round(statistics.median(values), 1)
        return {
            "turns": len(totals),
            "budget_ms": self.budget_ms,
            "median_ms": round(statistics.median(totals), 1),
            "p95_ms": round(self._percentile(totals, 95), 1),
            "min_ms": totals[0],
            "max_ms": totals[-1],
            "within_budget_pct": round(100 * within / len(totals), 1),
            "stage_medians_ms": stage_medians,
        }


    def gate_verdict(self, min_turns=30, median_max=1000, p95_max=1800) -> dict:
        """Honest gate verdict: too few turns = NOT_MEASURED, never PASS."""
        totals = self._totals()
        if len(totals) < min_turns:
            return {"status": "NOT_MEASURED", "turns": len(totals),
                    "needed": min_turns}
        summ = self.summary()
        ok = summ["median_ms"] <= median_max and summ["p95_ms"] <= p95_max
        return {"status": "PASS" if ok else "FAIL", **summ}
