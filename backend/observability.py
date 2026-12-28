"""Observability: alert evaluation + rollback decision (audit loop).

Pure functions over admin metrics so alerting is testable offline.
Thresholds: error rate >=0.5% (min 20 req), p95 >300ms CRUD target,
signin failures >=10/24h. Rollback is a *recommendation* only —
executing it needs owner approval (ops/rollback.sh --dry-run default).
"""
from __future__ import annotations
import math

ERROR_RATE_TARGET_PCT = 0.5
P95_TARGET_MS = 300


def evaluate_alerts(metrics: dict) -> list:
    out = []
    total = metrics.get("total_requests") or 0
    if isinstance(total,bool) or not isinstance(total,(int,float)) or not math.isfinite(total):
        total=0
    rate = metrics.get("error_rate_pct")
    if isinstance(rate,bool) or not isinstance(rate,(int,float)) or not math.isfinite(rate):
        rate=None
    if total >= 20 and rate is not None and rate >= ERROR_RATE_TARGET_PCT:
        out.append({"level": "critical", "kind": "error_rate",
                    "message": f"Error rate {rate}% >= 0.5% target",
                    "rollback_recommended": rate >= 5})
    p95 = (metrics.get("latency_ms") or {}).get("p95")
    if isinstance(p95,bool) or not isinstance(p95,(int,float)) or not math.isfinite(p95):
        p95=None
    if p95 is not None and p95 > P95_TARGET_MS:
        out.append({"level": "warning", "kind": "latency_p95",
                    "message": f"API p95 {p95}ms > {P95_TARGET_MS}ms"})
    failed = (metrics.get("signin") or {}).get("failed", 0)
    if isinstance(failed,bool) or not isinstance(failed,(int,float)) or not math.isfinite(failed):
        failed=0
    if failed >= 10:
        out.append({"level": "warning", "kind": "signin_failures",
                    "message": f"{failed} failed sign-ins in window"})
    return out


def rollback_plan(current_sha: str, previous_sha: str) -> dict:
    return {"action": "rollback", "from": current_sha, "to": previous_sha,
            "requires_owner_approval": True,
            "steps": ["ops/rollback.sh --dry-run",
                      "verify health + error rate <0.5%",
                      "ops/rollback.sh --execute (owner approved)"]}
