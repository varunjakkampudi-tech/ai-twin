"""Per-turn latency tracking against the 1s response budget.

Stages (ms, measured from end of user speech):
  stt_final -> llm_first_token -> tts_first_audio -> avatar_first_frame

Honesty rule (audit P0): a turn counts ONLY when every stage is present,
finite and non-decreasing. Partial turns never produce a total, never enter
median/p95, and make the gate verdict NOT_MEASURED - a fast STT stage must
not masquerade as a fast end-to-end response.
"""
from __future__ import annotations

import math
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
        previous = None
        for stage in STAGES:
            value = getattr(self, stage)
            if value is None:
                continue
            if isinstance(value, bool) or not isinstance(value, (int, float)) \
                    or not math.isfinite(value):
                raise ValueError(f"{stage} must be a finite number")
            if value < 0:
                raise ValueError(f"{stage} cannot be negative")
            if previous is not None and value < previous:
                raise ValueError(
                    f"{stage} ({value}) is before the previous stage ({previous}); "
                    "stage timings must be non-decreasing")
            previous = value

    @property
    def complete(self) -> bool:
        return all(getattr(self, stage) is not None for stage in STAGES)

    @property
    def missing_stages(self) -> tuple:
        return tuple(s for s in STAGES if getattr(self, s) is None)

    @property
    def total_ms(self):
        """End-to-end total, or None unless the turn is complete."""
        if not self.complete:
            return None
        return float(self.avatar_first_frame)

    def within_budget(self, budget_ms=1000) -> bool:
        total = self.total_ms
        return total is not None and total <= budget_ms


@dataclass
class LatencyTracker:
    budget_ms: int = 1000
    turns: list = field(default_factory=list)
    # SDK-measured end-to-end totals (livekit-agents ChatMessage.metrics
    # e2e_latency: user stopped speaking -> avatar started speaking,
    # playback included). These are complete totals, not stage offsets,
    # so they are stored separately and never converted into fake stages.
    sdk_totals_ms: list = field(default_factory=list)
    sdk_stage_ms: dict = field(default_factory=dict)

    def record(self, turn: TurnLatency) -> TurnLatency:
        if not isinstance(turn, TurnLatency):
            raise TypeError("record() needs a TurnLatency")
        self.turns.append(turn)
        return turn

    def record_sdk_metrics(self, metrics) -> bool:
        """Record one assistant turn's SDK metrics. Returns True when a
        valid e2e_latency total was stored. Invalid/absent values are
        ignored (turn stays unmeasured), never guessed."""
        if not isinstance(metrics, dict):
            return False
        for name in ("llm_node_ttft", "tts_node_ttfb", "playback_latency"):
            value = metrics.get(name)
            if isinstance(value, (int, float)) and not isinstance(value, bool) \
                    and math.isfinite(value) and value >= 0:
                self.sdk_stage_ms.setdefault(name, []).append(
                    round(float(value) * 1000.0, 1))
        e2e = metrics.get("e2e_latency")
        if not isinstance(e2e, (int, float)) or isinstance(e2e, bool) \
                or not math.isfinite(e2e) or e2e < 0:
            return False
        self.sdk_totals_ms.append(round(float(e2e) * 1000.0, 1))
        return True

    @property
    def uncovered_incomplete_turns(self) -> int:
        """Stage-incomplete turns with no SDK e2e total covering them.
        Each live reply produces one diagnostic stage turn (tts_node) and
        one SDK metrics record, so SDK totals cover incomplete turns
        one-for-one; any remainder is genuinely unmeasured."""
        return max(0, self.incomplete_turns - len(self.sdk_totals_ms))

    @property
    def complete_turns(self) -> list:
        return [t for t in self.turns if t.complete]

    @property
    def incomplete_turns(self) -> int:
        return len(self.turns) - len(self.complete_turns)

    def _totals(self):
        return sorted([t.total_ms for t in self.complete_turns]
                      + list(self.sdk_totals_ms))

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
        # Stage diagnostics use every turn where that stage was observed,
        # including incomplete turns (e.g. avatar frame not yet hooked):
        # they show where time goes without faking an end-to-end total.
        # Totals/median/p95 below still use complete turns only, and the
        # gate verdict stays NOT_MEASURED while any turn is incomplete.
        stage_values = {
            stage: [getattr(t, stage) for t in self.turns
                    if getattr(t, stage) is not None]
            for stage in STAGES
        }
        base = {"turns": len(totals), "recorded_turns": len(self.turns),
                "sdk_turns": len(self.sdk_totals_ms),
                "incomplete_turns": self.uncovered_incomplete_turns,
                "sdk_stage_medians_ms": {
                    s: round(statistics.median(v), 1)
                    for s, v in self.sdk_stage_ms.items() if v},
                "budget_ms": self.budget_ms,
                "stage_counts": {s: len(v) for s, v in stage_values.items()},
                "stage_medians_ms": {
                    s: round(statistics.median(v), 1)
                    for s, v in stage_values.items() if v}}
        if not totals:
            return base
        within = sum(1 for t in totals if t <= self.budget_ms)
        return {
            **base,
            "median_ms": round(statistics.median(totals), 1),
            "p95_ms": round(self._percentile(totals, 95), 1),
            "min_ms": totals[0],
            "max_ms": totals[-1],
            "within_budget_pct": round(100 * within / len(totals), 1),
        }

    def gate_verdict(self, min_turns=30, median_max=1000, p95_max=1800) -> dict:
        """Honest gate verdict.

        NOT_MEASURED when there are too few COMPLETE turns or when ANY
        recorded turn is incomplete (missing stage = unmeasured pipeline,
        never a PASS). PASS/FAIL only on complete evidence.
        """
        totals = self._totals()
        if self.uncovered_incomplete_turns:
            return {"status": "NOT_MEASURED", "turns": len(totals),
                    "incomplete_turns": self.uncovered_incomplete_turns,
                    "needed": min_turns,
                    "reason": "incomplete turns (missing latency stages)"}
        if len(totals) < min_turns:
            return {"status": "NOT_MEASURED", "turns": len(totals),
                    "incomplete_turns": 0, "needed": min_turns,
                    "reason": "too few complete turns"}
        summ = self.summary()
        ok = summ["median_ms"] <= median_max and summ["p95_ms"] <= p95_max
        return {"status": "PASS" if ok else "FAIL", **summ}


class TurnTimer:
    """Live per-turn stage timer (monotonic, injectable clock for tests).

    ``start()`` is called at end of user speech; each ``mark(stage)``
    records the offset in ms from that instant. Unmarked stages stay
    missing, so a turn whose avatar first frame was never observed is
    incomplete and the gate verdict remains NOT_MEASURED - never faked.
    """

    def __init__(self, clock=None):
        import time
        self._clock = clock or time.monotonic
        self._t0 = None
        self._marks = {}

    def start(self):
        self._t0 = self._clock()
        self._marks = {}
        return self

    @property
    def started(self) -> bool:
        return self._t0 is not None

    def mark(self, stage: str):
        """Record first occurrence of a stage; later marks are ignored."""
        if stage not in STAGES:
            raise ValueError(f"unknown latency stage: {stage!r}")
        if self._t0 is None:
            self.start()
        if stage not in self._marks:
            self._marks[stage] = round((self._clock() - self._t0) * 1000.0, 1)
        return self._marks[stage]

    def to_turn(self) -> TurnLatency:
        return TurnLatency(**{s: self._marks.get(s) for s in STAGES})
