#!/usr/bin/env python3
"""Usage / credit threshold alerts from local records only.

No provider is ever called: provider dashboards remain the source of
truth for billing. This reads what AI Twin already records locally:

- Minutes: ``usage-ledger.json`` in the sessions dir (v1 flat or v2
  months+reservations, same shapes as agent/src/cost.py). Current
  month used + live reservations vs MAX_MONTHLY_MINUTES
  (default 200). A corrupt ledger is a critical alert, never zero.
- Credits (optional): an operator-supplied estimate via
  ``--credits-used`` / OPS_CREDITS_USED_ESTIMATE vs
  OPS_CREDIT_BUDGET (default 100000, the Cartesia Pro monthly
  allowance in agent/src/credits.py). Nothing is fetched; update the
  estimate from the provider dashboard or session summaries.

Thresholds default to 50/75/90/100% (OPS_USAGE_THRESHOLDS, comma
list). Each threshold alerts once per month per metric; state lives
in OPS_STATE_DIR/usage-alert-state.json. ``--dry-run`` reports what
would alert and writes no state. ``--force`` re-alerts crossed
thresholds.

Exit codes: 0 below all thresholds (or already alerted),
1 a new threshold was crossed, 2 corrupt ledger / bad config.
"""
from __future__ import annotations

import argparse
import json
import math
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _ops_common import (atomic_write, emit, ensure_private_dir, env,
                         env_float, fail, iso, send_alert, sessions_dir,
                         state_dir, utcnow)

_MONTH_RE = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")


class LedgerError(RuntimeError):
    pass


def _number(value, what: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) \
            or not math.isfinite(value) or value < 0:
        raise LedgerError(f"ledger {what} is invalid: {value!r}")
    return float(value)


def read_ledger(path: Path, month: str, now: datetime) -> dict:
    """Current-month used/reserved minutes; missing file = no usage yet."""
    if not path.is_file():
        return {"used_minutes": 0.0, "reserved_minutes": 0.0, "exists": False}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:
        raise LedgerError(f"usage ledger unreadable: {exc}") from exc
    if not isinstance(data, dict):
        raise LedgerError("usage ledger is not a JSON object")
    if data.get("version") == 2:
        months, reservations = data.get("months"), data.get("reservations")
        if not isinstance(months, dict) or not isinstance(reservations, dict):
            raise LedgerError("ledger v2 needs object 'months' and 'reservations'")
    elif "version" in data:
        raise LedgerError(f"unknown ledger version: {data.get('version')!r}")
    else:
        months, reservations = data, {}
    used = 0.0
    for key, value in months.items():
        if not _MONTH_RE.match(str(key)):
            raise LedgerError(f"ledger month key invalid: {key!r}")
        minutes = _number(value, f"month {key}")
        if key == month:
            used = minutes
    reserved = 0.0
    for rid, rec in reservations.items():
        if not isinstance(rec, dict) or not _MONTH_RE.match(str(rec.get("month"))):
            raise LedgerError(f"reservation {rid!r} is invalid")
        minutes = _number(rec.get("minutes"), f"reservation {rid}")
        try:
            expires = datetime.fromisoformat(rec["expires_at"])
        except Exception as exc:
            raise LedgerError(f"reservation {rid!r} expires_at invalid") from exc
        if expires.tzinfo is None:
            raise LedgerError(f"reservation {rid!r} expires_at needs timezone")
        if rec["month"] == month and expires > now:
            reserved += minutes
    return {"used_minutes": used, "reserved_minutes": reserved, "exists": True}


def parse_thresholds(raw: str) -> list[float]:
    try:
        values = sorted({float(part) for part in raw.split(",") if part.strip()})
    except ValueError:
        raise ValueError(f"thresholds must be numbers, got {raw!r}") from None
    if not values or any(not 0 < v <= 100 for v in values):
        raise ValueError("thresholds must be percentages in (0, 100]")
    return values


def crossed(pct: float, thresholds: list[float]) -> list[float]:
    return [t for t in thresholds if pct >= t]


def load_state(path: Path) -> dict:
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:
        raise LedgerError(f"alert state unreadable: {exc}") from exc
    if not isinstance(data, dict):
        raise LedgerError("alert state is not a JSON object")
    return data


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sessions-dir", default=None)
    parser.add_argument("--ledger", default=None,
                        help="default: <sessions-dir>/usage-ledger.json")
    parser.add_argument("--monthly-minutes", type=float, default=None,
                        help="default MAX_MONTHLY_MINUTES or 200")
    parser.add_argument("--credits-used", type=float, default=None,
                        help="operator estimate; default OPS_CREDITS_USED_ESTIMATE")
    parser.add_argument("--credit-budget", type=float, default=None,
                        help="default OPS_CREDIT_BUDGET or 100000")
    parser.add_argument("--thresholds", default=None,
                        help="comma percentages, default OPS_USAGE_THRESHOLDS or 50,75,90,100")
    parser.add_argument("--state-file", default=None)
    parser.add_argument("--month", default=None,
                        help="YYYY-MM override (testing/backfill)")
    parser.add_argument("--force", action="store_true",
                        help="re-alert crossed thresholds")
    parser.add_argument("--dry-run", action="store_true",
                        help="report only; no state write, no alert sent")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    now = utcnow()
    month = args.month or now.strftime("%Y-%m")
    if not _MONTH_RE.match(month):
        return fail("--month must be YYYY-MM")
    try:
        monthly_minutes = args.monthly_minutes if args.monthly_minutes is not None \
            else env_float("MAX_MONTHLY_MINUTES", 200)
        credit_budget = args.credit_budget if args.credit_budget is not None \
            else env_float("OPS_CREDIT_BUDGET", 100_000)
        credits_used = args.credits_used
        if credits_used is None and env("OPS_CREDITS_USED_ESTIMATE"):
            credits_used = env_float("OPS_CREDITS_USED_ESTIMATE", 0)
        thresholds = parse_thresholds(
            args.thresholds or env("OPS_USAGE_THRESHOLDS", "50,75,90,100"))
    except ValueError as exc:
        return fail(str(exc))
    if monthly_minutes <= 0 or credit_budget <= 0:
        return fail("monthly minutes and credit budget must be positive")
    if credits_used is not None and credits_used < 0:
        return fail("credits used cannot be negative")

    sessions = Path(args.sessions_dir) if args.sessions_dir else sessions_dir()
    ledger_path = Path(args.ledger) if args.ledger else sessions / "usage-ledger.json"
    state_path = Path(args.state_file) if args.state_file else \
        state_dir() / "usage-alert-state.json"
    try:
        ledger = read_ledger(ledger_path, month, now)
        state = load_state(state_path)
    except LedgerError as exc:
        send_alert("usage-alert", "critical", str(exc),
                   {"ledger": str(ledger_path)}, dry_run=args.dry_run)
        return fail(str(exc))

    committed = ledger["used_minutes"] + ledger["reserved_minutes"]
    metrics = [{
        "metric": "minutes", "used": round(committed, 3),
        "budget": monthly_minutes,
        "pct": round(100.0 * committed / monthly_minutes, 2),
        "detail": f"{ledger['used_minutes']:g} used + "
                  f"{ledger['reserved_minutes']:g} reserved of "
                  f"{monthly_minutes:g} monthly minutes",
    }]
    if credits_used is not None:
        metrics.append({
            "metric": "credits-estimate", "used": credits_used,
            "budget": credit_budget,
            "pct": round(100.0 * credits_used / credit_budget, 2),
            "detail": f"{credits_used:g} of {credit_budget:g} credits "
                      "(operator estimate, provider dashboard is truth)",
        })

    alerted_before = state.get(month, {}) if isinstance(state.get(month), dict) else {}
    new_alerts = []
    for metric in metrics:
        already = set(alerted_before.get(metric["metric"], []))
        for threshold in crossed(metric["pct"], thresholds):
            if args.force or threshold not in already:
                new_alerts.append({**metric, "threshold": threshold})
    result = {
        "job": "usage-alert", "at": iso(now), "month": month,
        "dry_run": bool(args.dry_run), "ledger": str(ledger_path),
        "ledger_exists": ledger["exists"], "thresholds": thresholds,
        "metrics": metrics, "new_alerts": new_alerts,
    }
    lines = [f"{m['metric']}: {m['pct']:g}% ({m['detail']})" for m in metrics]
    for alert in new_alerts:
        lines.append(f"ALERT {alert['metric']} crossed {alert['threshold']:g}% "
                     f"for {month} ({alert['pct']:g}%)")
    if not new_alerts:
        lines.append("No new threshold crossed.")
    if args.dry_run:
        lines.append("[dry run] no alert sent, no state written")
    elif new_alerts:
        worst = max(a["threshold"] for a in new_alerts)
        result["alert"] = send_alert(
            "usage-alert", "critical" if worst >= 90 else "warn",
            f"AI Twin usage for {month}: " + "; ".join(
                f"{a['metric']} {a['pct']:g}% (threshold {a['threshold']:g}%)"
                for a in new_alerts),
            {"month": month, "metrics": metrics})
        month_state = dict(alerted_before)
        for metric in metrics:
            month_state[metric["metric"]] = sorted(
                set(month_state.get(metric["metric"], []))
                | set(crossed(metric["pct"], thresholds)))
        # Keep only the current and previous month of dedupe state.
        state = {k: v for k, v in state.items() if k >= month[:4]}
        state[month] = month_state
        ensure_private_dir(state_path.parent)
        atomic_write(state_path,
                     json.dumps(state, indent=2, sort_keys=True).encode())
    emit(result, args.json, lines)
    return 1 if new_alerts else 0


if __name__ == "__main__":
    raise SystemExit(main())
