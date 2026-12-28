#!/usr/bin/env python3
"""Offline load / concurrency harness for the multi-user SaaS layer.

Runs concurrent simulated tenants and sessions against a single shared
in-process ``backend.saas.SaaSService`` backed by in-memory SQLite --
the same shape ``backend/app.py`` serves from a ``ThreadingHTTPServer``
(one service instance, many request threads). No network, no provider
calls, no credits: email/billing stay fail-closed and OTP codes come
from the service's test hook only.

Phases (sequential phases, concurrency inside each phase):
  1. load        mixed dispatch/list/members/analytics/usage/config ops
  2. isolation   every tenant attempts cross-tenant access (expect 403)
  3. duplicates  parallel duplicate metering events (idempotency)
  4. cap         parallel usage against the trial-plan minute cap
  5. sequential  single-threaded re-verification of config/isolation

The workload plan is deterministic for a given ``--seed`` (tenant
emails, op rotation, idempotency keys, markers, submission order);
thread interleaving is not, so correctness checks are written as
invariants that must hold under any interleaving. Sizes are bounded
by validation so a run cannot accidentally become an unbounded soak.

Exit codes: 0 = every check/threshold passed, 1 = a check or
threshold failed, 2 = invalid arguments/configuration.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import pathlib
import sys
import time
from collections import Counter
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import asdict, dataclass, field
from typing import Any

ROOT = pathlib.Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.saas import PLANS, SaaSService  # noqa: E402

TRIAL_MINUTES = float(PLANS["trial"]["minutes"])
EPS = 1e-6
OPS = ("dispatch", "list_workspaces", "members", "analytics",
       "record_usage", "put_config")
EXPECTED_STATUS = {
    "dispatch": {200}, "list_workspaces": {200}, "members": {200},
    "analytics": {200}, "record_usage": {201}, "put_config": {200},
}
MAX_TOTAL_OPS = 50_000


@dataclass(frozen=True)
class LoadConfig:
    tenants: int = 8
    sessions_per_tenant: int = 2
    ops_per_tenant: int = 25
    workers: int = 8
    seed: int = 20261228
    minutes_per_event: float = 0.01
    duplicate_attempts: int = 16
    duplicate_minutes: float = 0.25
    cap_tenants: int = 2
    cap_attempts: int = 10
    cap_minutes: float = 3.0
    max_error_rate: float = 0.0
    max_p50_ms: float | None = None
    max_p95_ms: float = 500.0
    min_throughput_ops: float | None = None

    def validate(self) -> None:
        bounds = {
            "tenants": (self.tenants, 2, 128),
            "sessions_per_tenant": (self.sessions_per_tenant, 1, 8),
            "ops_per_tenant": (self.ops_per_tenant, 1, 500),
            "workers": (self.workers, 1, 64),
            "duplicate_attempts": (self.duplicate_attempts, 2, 64),
            "cap_tenants": (self.cap_tenants, 1, 32),
            "cap_attempts": (self.cap_attempts, 1, 200),
        }
        for name, (value, low, high) in bounds.items():
            if not low <= value <= high:
                raise ValueError(f"{name} must be between {low} and {high}")
        for minutes_name, minutes in (
                ("minutes_per_event", self.minutes_per_event),
                ("duplicate_minutes", self.duplicate_minutes),
                ("cap_minutes", self.cap_minutes)):
            if minutes <= 0 or abs(minutes * 100 - round(minutes * 100)) > 1e-9:
                raise ValueError(
                    f"{minutes_name} must be a positive multiple of 0.01")
        if self.cap_minutes > TRIAL_MINUTES:
            raise ValueError("cap_minutes must not exceed the trial plan cap")
        if not 0.0 <= self.max_error_rate <= 1.0:
            raise ValueError("max_error_rate must be between 0 and 1")
        for limit_name, limit in (("max_p50_ms", self.max_p50_ms),
                                  ("max_p95_ms", self.max_p95_ms),
                                  ("min_throughput_ops",
                                   self.min_throughput_ops)):
            if limit is not None and limit <= 0:
                raise ValueError(f"{limit_name} must be positive")
        # The load + duplicate phases must fit inside the trial cap with
        # headroom, otherwise 402s would pollute the error rate.
        worst_usage_ops = max(
            sum(1 for op in range(self.ops_per_tenant)
                if OPS[(tenant + op) % len(OPS)] == "record_usage")
            for tenant in range(self.tenants))
        planned = worst_usage_ops * self.minutes_per_event \
            + self.duplicate_minutes
        if planned >= TRIAL_MINUTES:
            raise ValueError(
                f"planned per-tenant minutes {planned:.2f} must stay below "
                f"the trial cap {TRIAL_MINUTES:.0f}; reduce ops/minutes")
        total = (self.tenants * self.ops_per_tenant
                 + self.tenants * 5
                 + self.tenants * self.duplicate_attempts
                 + self.cap_tenants * self.cap_attempts)
        if total > MAX_TOTAL_OPS:
            raise ValueError(
                f"total planned ops {total} exceeds bound {MAX_TOTAL_OPS}")


@dataclass
class Tenant:
    index: int
    email: str
    tokens: list[str]
    workspace_id: str
    marker: dict[str, Any]


@dataclass
class TaskResult:
    phase: str
    op: str
    tenant: int
    status: int | None
    latency_ms: float
    error: str | None = None
    violation: bool = False
    deduplicated: bool = False


@dataclass
class PhaseResults:
    results: list[TaskResult] = field(default_factory=list)
    wall_s: float = 0.0

    @property
    def errors(self) -> list[TaskResult]:
        return [r for r in self.results if r.error is not None]

    @property
    def violations(self) -> int:
        return sum(1 for r in self.results if r.violation)

    def summary(self) -> dict[str, Any]:
        total = len(self.results)
        return {
            "ops": total,
            "errors": len(self.errors),
            "error_rate": round(len(self.errors) / total, 6) if total else 0.0,
            "violations": self.violations,
            "status_counts": dict(sorted(Counter(
                str(r.status) if r.status is not None else "exception"
                for r in self.results).items())),
            "latency_ms": latency_stats([r.latency_ms for r in self.results]),
            "wall_s": round(self.wall_s, 4),
            "throughput_ops_s": round(total / self.wall_s, 2)
            if self.wall_s > 0 else 0.0,
            "error_samples": [
                {"op": r.op, "tenant": r.tenant, "status": r.status,
                 "error": r.error} for r in self.errors[:20]],
        }


def percentile(values: list[float], pct: float) -> float:
    """Nearest-rank percentile; deterministic for a given sample."""
    if not 0 < pct <= 100:
        raise ValueError("pct must be in (0, 100]")
    if not values:
        return 0.0
    ordered = sorted(values)
    rank = max(1, math.ceil(pct / 100 * len(ordered)))
    return ordered[rank - 1]


def latency_stats(values: list[float]) -> dict[str, Any]:
    if not values:
        return {"count": 0, "min": 0.0, "mean": 0.0, "p50": 0.0,
                "p95": 0.0, "p99": 0.0, "max": 0.0}
    return {
        "count": len(values),
        "min": round(min(values), 3),
        "mean": round(sum(values) / len(values), 3),
        "p50": round(percentile(values, 50), 3),
        "p95": round(percentile(values, 95), 3),
        "p99": round(percentile(values, 99), 3),
        "max": round(max(values), 3),
    }


def _timed(phase: str, op: str, tenant: int, expected: set[int],
           call: Callable[[], tuple[int, dict[str, Any], bool]]) -> TaskResult:
    start = time.perf_counter()
    try:
        status, payload, violation = call()
    except Exception as exc:  # service raised instead of returning a status
        return TaskResult(phase, op, tenant, None,
                          (time.perf_counter() - start) * 1000,
                          error=f"{type(exc).__name__}: {exc}"[:200])
    latency = (time.perf_counter() - start) * 1000
    error = None
    if status not in expected:
        detail = payload.get("error", "") if isinstance(payload, dict) else ""
        error = f"unexpected status {status} {detail}".strip()[:200]
    return TaskResult(
        phase, op, tenant, status, latency, error=error,
        violation=violation,
        deduplicated=bool(isinstance(payload, dict)
                          and payload.get("deduplicated")))


def _run(tasks: list[Callable[[], TaskResult]], workers: int,
         seed: int) -> PhaseResults:
    # Deterministic submission order for a given seed, derived from a
    # hash of (seed, index) -- no pseudo-random generator needed for a
    # workload shuffle, and none is used (SAST S311).
    order = [task for _, task in sorted(
        enumerate(tasks),
        key=lambda pair: hashlib.sha256(
            f"{seed}:{pair[0]}".encode()).hexdigest())]
    start = time.perf_counter()
    results: list[TaskResult] = []
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = [pool.submit(task) for task in order]
        for future in as_completed(futures):
            results.append(future.result())
    return PhaseResults(results=results, wall_s=time.perf_counter() - start)


def _login(svc: SaaSService, email: str) -> str:
    _, out = svc.request_otp(email)
    status, out = svc.verify_otp(email, out["_test_code"])
    if status != 200:
        raise RuntimeError(f"setup login failed for {email}: {status} {out}")
    return str(out["token"])


def _setup_tenants(svc: SaaSService, count: int, prefix: str,
                   sessions: int, seed: int) -> list[Tenant]:
    tenants = []
    for index in range(count):
        email = f"{prefix}-{index}@example.com"
        tokens = [_login(svc, email) for _ in range(sessions)]
        status, out = svc.list_workspaces(tokens[0])
        if status != 200 or not out["workspaces"]:
            raise RuntimeError(f"setup workspace failed for {email}")
        workspace_id = str(out["workspaces"][0]["id"])
        marker = {"tenant_marker": index, "seed": seed}
        status, out = svc.put_tenant_config(tokens[0], workspace_id, marker)
        if status != 200:
            raise RuntimeError(f"setup config failed for {email}: {out}")
        tenants.append(Tenant(index, email, tokens, workspace_id, marker))
    return tenants


def _load_call(svc: SaaSService, tenant: Tenant, op: str, op_index: int,
               config: LoadConfig) -> tuple[int, dict[str, Any], bool]:
    token = tenant.tokens[op_index % len(tenant.tokens)]
    wid = tenant.workspace_id
    if op == "dispatch":
        status, out = svc.dispatch_config(token, wid)
        violation = status == 200 and (
            out.get("workspace_id") != wid
            or out.get("config") != tenant.marker
            or out.get("knowledge_scope") != f"workspace:{wid}")
        return status, out, violation
    if op == "list_workspaces":
        status, out = svc.list_workspaces(token)
        violation = status == 200 and (
            {w["id"] for w in out["workspaces"]} != {wid})
        return status, out, violation
    if op == "members":
        status, out = svc.members(token, wid)
        violation = status == 200 and any(
            m["email"] != tenant.email for m in out["members"])
        return status, out, violation
    if op == "analytics":
        status, out = svc.admin_analytics(token, wid)
        return status, out, status == 200 and out.get("workspace_id") != wid
    if op == "record_usage":
        status, out = svc.record_usage(
            token, wid, config.minutes_per_event,
            idempotency_key=f"load-{config.seed}-{tenant.index}-{op_index}")
        return status, out, False
    status, out = svc.put_tenant_config(token, wid, tenant.marker)
    return status, out, False


def _cross_call(svc: SaaSService, tenant: Tenant, other: Tenant, op: str,
                config: LoadConfig) -> tuple[int, dict[str, Any], bool]:
    token, wid = tenant.tokens[0], other.workspace_id
    if op == "members":
        status, out = svc.members(token, wid)
    elif op == "dispatch":
        status, out = svc.dispatch_config(token, wid)
    elif op == "analytics":
        status, out = svc.admin_analytics(token, wid)
    elif op == "put_config":
        status, out = svc.put_tenant_config(
            token, wid, {"tenant_marker": "cross-tenant-write"})
    else:  # record_usage
        status, out = svc.record_usage(
            token, wid, config.minutes_per_event,
            idempotency_key=f"cross-{config.seed}-{tenant.index}")
    # Any 2xx here means one tenant reached another tenant's workspace.
    return status, out, 200 <= status < 300


def _expected_cap_successes(config: LoadConfig) -> int:
    used, successes = 0.0, 0
    while successes < config.cap_attempts \
            and used + config.cap_minutes <= TRIAL_MINUTES + EPS:
        used += config.cap_minutes
        successes += 1
    return successes


def _usage_call(svc: SaaSService, tenant: Tenant, minutes: float,
                key: str) -> tuple[int, dict[str, Any], bool]:
    status, payload = svc.record_usage(
        tenant.tokens[0], tenant.workspace_id, minutes,
        idempotency_key=key)
    return int(status), dict(payload), False


def _load_task(svc: SaaSService, tenant: Tenant, op_index: int,
               config: LoadConfig) -> Callable[[], TaskResult]:
    op = OPS[(tenant.index + op_index) % len(OPS)]

    def run() -> TaskResult:
        return _timed("load", op, tenant.index, EXPECTED_STATUS[op],
                      lambda: _load_call(svc, tenant, op, op_index, config))
    return run


def _isolation_task(svc: SaaSService, tenant: Tenant, other: Tenant,
                    op: str,
                    config: LoadConfig) -> Callable[[], TaskResult]:
    def run() -> TaskResult:
        return _timed("isolation", op, tenant.index, {403},
                      lambda: _cross_call(svc, tenant, other, op, config))
    return run


def _usage_task(phase: str, svc: SaaSService, tenant: Tenant,
                minutes: float, key: str,
                expected: set[int]) -> Callable[[], TaskResult]:
    def run() -> TaskResult:
        return _timed(phase, "record_usage", tenant.index, expected,
                      lambda: _usage_call(svc, tenant, minutes, key))
    return run


def run_load_test(config: LoadConfig) -> dict[str, Any]:
    """Run all phases against a fresh in-memory service; return report."""
    config.validate()
    started = time.perf_counter()
    svc = SaaSService(expose_otp_for_tests=True)  # in-memory, fail-closed
    tenants = _setup_tenants(svc, config.tenants, "load-tenant",
                             config.sessions_per_tenant, config.seed)

    # Phase 1: mixed concurrent load.
    load_tasks = [
        _load_task(svc, tenant, op_index, config)
        for tenant in tenants for op_index in range(config.ops_per_tenant)]
    load = _run(load_tasks, config.workers, config.seed)
    per_op = {op: latency_stats([r.latency_ms for r in load.results
                                 if r.op == op]) for op in OPS}

    # Phase 2: concurrent cross-tenant access attempts.
    cross_ops = ("members", "dispatch", "analytics", "put_config",
                 "record_usage")
    isolation_tasks = [
        _isolation_task(
            svc, tenant, tenants[(tenant.index + 1) % len(tenants)],
            op, config)
        for tenant in tenants for op in cross_ops]
    isolation = _run(isolation_tasks, config.workers, config.seed + 1)

    # Metering exactness after load + isolation (before duplicates).
    metering = []
    for tenant in tenants:
        usage_ops = sum(1 for o in range(config.ops_per_tenant)
                        if OPS[(tenant.index + o) % len(OPS)]
                        == "record_usage")
        expected = round(usage_ops * config.minutes_per_event, 6)
        actual = svc.usage_summary(tenant.workspace_id)["used_minutes"]
        metering.append({"tenant": tenant.index, "expected_minutes": expected,
                         "actual_minutes": round(actual, 6)})

    # Phase 3: parallel duplicate metering events, one tenant at a time.
    duplicate_results: list[TaskResult] = []
    duplicate_detail = []
    duplicate_wall = 0.0
    for tenant in tenants:
        before = svc.usage_summary(tenant.workspace_id)["used_minutes"]
        key = f"dup-{config.seed}-{tenant.index}"
        tasks = [
            _usage_task("duplicates", svc, tenant,
                        config.duplicate_minutes, key, {200, 201})
            for _ in range(config.duplicate_attempts)]
        phase = _run(tasks, config.workers, config.seed + 2 + tenant.index)
        duplicate_results.extend(phase.results)
        duplicate_wall += phase.wall_s
        created = sum(1 for r in phase.results if r.status == 201)
        deduped = sum(1 for r in phase.results
                      if r.status == 200 and r.deduplicated)
        # Sequential reconciliation: guarantees the charged-once invariant
        # is measurable even if every parallel response errored.
        reconcile_status, _ = svc.record_usage(
            tenant.tokens[0], tenant.workspace_id, config.duplicate_minutes,
            idempotency_key=key)
        after = svc.usage_summary(tenant.workspace_id)["used_minutes"]
        duplicate_detail.append({
            "tenant": tenant.index, "attempts": config.duplicate_attempts,
            "created_201": created, "deduplicated_200": deduped,
            "errors": len(phase.errors),
            "reconcile_status": reconcile_status,
            "charged_minutes": round(after - before, 6)})
    duplicates = PhaseResults(duplicate_results, duplicate_wall)

    # Phase 4: parallel usage against the plan cap, fresh tenants.
    cap_tenants = _setup_tenants(svc, config.cap_tenants, "cap-tenant", 1,
                                 config.seed)
    cap_results: list[TaskResult] = []
    cap_detail = []
    cap_wall = 0.0
    expected_successes = _expected_cap_successes(config)
    for tenant in cap_tenants:
        tasks = [
            _usage_task("cap", svc, tenant, config.cap_minutes,
                        f"cap-{config.seed}-{tenant.index}-{attempt}",
                        {201, 402})
            for attempt in range(config.cap_attempts)]
        phase = _run(tasks, config.workers, config.seed + 3 + tenant.index)
        cap_results.extend(phase.results)
        cap_wall += phase.wall_s
        used_parallel = svc.usage_summary(
            tenant.workspace_id)["used_minutes"]
        # Sequential fill to the cap, then one event too many.
        remaining = round(TRIAL_MINUTES - used_parallel, 6)
        fill_status = None
        if remaining > EPS:
            fill_status, _ = svc.record_usage(
                tenant.tokens[0], tenant.workspace_id, remaining,
                idempotency_key=f"cap-fill-{config.seed}-{tenant.index}")
        over_status, _ = svc.record_usage(
            tenant.tokens[0], tenant.workspace_id, 0.01,
            idempotency_key=f"cap-over-{config.seed}-{tenant.index}")
        dispatch_status, dispatch = svc.dispatch_config(
            tenant.tokens[0], tenant.workspace_id)
        final = svc.usage_summary(tenant.workspace_id)
        cap_detail.append({
            "tenant": tenant.index, "attempts": config.cap_attempts,
            "successes_201": sum(1 for r in phase.results
                                 if r.status == 201),
            "rejected_402": sum(1 for r in phase.results
                                if r.status == 402),
            "errors": len(phase.errors),
            "expected_successes": expected_successes,
            "used_after_parallel": round(used_parallel, 6),
            "fill_status": fill_status, "over_cap_status": over_status,
            "dispatch_status": dispatch_status,
            "dispatch_allowed": dispatch.get("dispatch_allowed")
            if dispatch_status == 200 else None,
            "final_used_minutes": round(final["used_minutes"], 6),
            "final_remaining_minutes": round(final["remaining_minutes"], 6)})
    cap = PhaseResults(cap_results, cap_wall)

    # Phase 5: sequential re-verification (no concurrency).
    sequential_detail = []
    for tenant in tenants:
        other = tenants[(tenant.index + 1) % len(tenants)]
        own_status, own = svc.dispatch_config(
            tenant.tokens[0], tenant.workspace_id)
        cross_members, _ = svc.members(tenant.tokens[0],
                                       other.workspace_id)
        cross_dispatch, _ = svc.dispatch_config(tenant.tokens[0],
                                                other.workspace_id)
        sequential_detail.append({
            "tenant": tenant.index, "own_dispatch_status": own_status,
            "own_marker_ok": own_status == 200
            and own.get("config") == tenant.marker,
            "cross_members_status": cross_members,
            "cross_dispatch_status": cross_dispatch})

    load_summary = load.summary()
    checks: list[dict[str, Any]] = []

    def check(name: str, passed: bool, detail: str) -> None:
        checks.append({"name": name, "passed": bool(passed),
                       "detail": detail})

    check("load_error_rate", load_summary["error_rate"]
          <= config.max_error_rate,
          f"{load_summary['error_rate']:.4f} <= {config.max_error_rate}")
    if config.max_p50_ms is not None:
        check("load_p50_ms",
              load_summary["latency_ms"]["p50"] <= config.max_p50_ms,
              f"p50 {load_summary['latency_ms']['p50']}ms "
              f"<= {config.max_p50_ms}ms")
    check("load_p95_ms",
          load_summary["latency_ms"]["p95"] <= config.max_p95_ms,
          f"p95 {load_summary['latency_ms']['p95']}ms "
          f"<= {config.max_p95_ms}ms")
    if config.min_throughput_ops is not None:
        check("load_throughput",
              load_summary["throughput_ops_s"] >= config.min_throughput_ops,
              f"{load_summary['throughput_ops_s']} ops/s "
              f">= {config.min_throughput_ops}")
    check("tenant_isolation_concurrent",
          isolation.violations == 0 and load.violations == 0,
          f"cross-tenant 2xx={isolation.violations}, "
          f"wrong-tenant payloads in load={load.violations}")
    check("metering_exact_under_load",
          all(abs(m["actual_minutes"] - m["expected_minutes"]) <= EPS
              for m in metering),
          "; ".join(f"t{m['tenant']} {m['actual_minutes']}/"
                    f"{m['expected_minutes']}min" for m in metering))
    check("duplicate_idempotency_parallel",
          all(d["created_201"] == 1
              and d["deduplicated_200"] == config.duplicate_attempts - 1
              and d["errors"] == 0 for d in duplicate_detail),
          "; ".join(f"t{d['tenant']} 201x{d['created_201']} "
                    f"dedup x{d['deduplicated_200']} "
                    f"errors {d['errors']}" for d in duplicate_detail))
    check("duplicate_charged_once",
          all(abs(d["charged_minutes"] - config.duplicate_minutes) <= EPS
              for d in duplicate_detail),
          "; ".join(f"t{d['tenant']} charged {d['charged_minutes']}min"
                    for d in duplicate_detail))
    check("cap_parallel_exact",
          all(d["successes_201"] == expected_successes
              and d["rejected_402"]
              == config.cap_attempts - expected_successes
              and d["errors"] == 0 for d in cap_detail),
          "; ".join(f"t{d['tenant']} 201x{d['successes_201']}/"
                    f"{expected_successes} 402x{d['rejected_402']} "
                    f"errors {d['errors']}" for d in cap_detail))
    check("cap_never_exceeded",
          all(d["used_after_parallel"] <= TRIAL_MINUTES + EPS
              and d["final_used_minutes"] <= TRIAL_MINUTES + EPS
              for d in cap_detail)
          and all(m["actual_minutes"] <= TRIAL_MINUTES + EPS
                  for m in metering),
          f"trial cap {TRIAL_MINUTES:.0f}min; cap tenants final "
          + ", ".join(str(d["final_used_minutes"]) for d in cap_detail))
    check("cap_sequential_fill",
          all(d["over_cap_status"] == 402
              and d["final_remaining_minutes"] < 0.005
              and (d["dispatch_allowed"] is False
                   or d["final_remaining_minutes"] < 0.005)
              for d in cap_detail),
          "; ".join(f"t{d['tenant']} over-cap {d['over_cap_status']} "
                    f"remaining {d['final_remaining_minutes']}"
                    for d in cap_detail))
    check("sequential_isolation_and_config",
          all(d["own_marker_ok"] and d["cross_members_status"] == 403
              and d["cross_dispatch_status"] == 403
              for d in sequential_detail),
          "; ".join(f"t{d['tenant']} marker_ok={d['own_marker_ok']} "
                    f"cross {d['cross_members_status']}/"
                    f"{d['cross_dispatch_status']}"
                    for d in sequential_detail))

    return {
        "schema_version": 1,
        "tool": "scripts/load_test.py",
        "offline": True,
        "network_calls": 0,
        "provider_credits_used": 0,
        "service": "backend.saas.SaaSService, single shared instance, "
                   "in-memory SQLite",
        "config": asdict(config),
        "plan": {"name": "trial", "included_minutes": TRIAL_MINUTES},
        "phases": {
            "load": {**load_summary, "per_op_latency_ms": per_op},
            "isolation": isolation.summary(),
            "duplicates": {**duplicates.summary(),
                           "per_tenant": duplicate_detail},
            "cap": {**cap.summary(), "per_tenant": cap_detail},
            "sequential": {"per_tenant": sequential_detail},
        },
        "metering": metering,
        "thresholds": {
            "max_error_rate": config.max_error_rate,
            "max_p50_ms": config.max_p50_ms,
            "max_p95_ms": config.max_p95_ms,
            "min_throughput_ops": config.min_throughput_ops,
        },
        "checks": checks,
        "passed": all(c["passed"] for c in checks),
        "duration_s": round(time.perf_counter() - started, 4),
    }


def _print_summary(report: dict[str, Any]) -> None:
    phases = report["phases"]
    for name in ("load", "isolation", "duplicates", "cap"):
        phase = phases[name]
        lat = phase["latency_ms"]
        print(f"{name:11s} ops={phase['ops']:5d} errors={phase['errors']:4d} "
              f"error_rate={phase['error_rate']:.4f} "
              f"violations={phase['violations']} "
              f"p50={lat['p50']}ms p95={lat['p95']}ms "
              f"throughput={phase['throughput_ops_s']} ops/s "
              f"status={phase['status_counts']}")
    for entry in report["checks"]:
        print(f"{'PASS' if entry['passed'] else 'FAIL'}  {entry['name']}: "
              f"{entry['detail']}")
    print(f"OVERALL {'PASS' if report['passed'] else 'FAIL'} "
          f"in {report['duration_s']}s (offline, no provider credits)")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Offline concurrent load test for backend.saas "
                    "(in-process, in-memory, no network or credits).")
    parser.add_argument("--tenants", type=int, default=8)
    parser.add_argument("--sessions-per-tenant", type=int, default=2)
    parser.add_argument("--ops-per-tenant", type=int, default=25)
    parser.add_argument("--workers", type=int, default=8,
                        help="concurrent threads (1 = sequential baseline)")
    parser.add_argument("--seed", type=int, default=20261228)
    parser.add_argument("--minutes-per-event", type=float, default=0.01)
    parser.add_argument("--duplicate-attempts", type=int, default=16)
    parser.add_argument("--duplicate-minutes", type=float, default=0.25)
    parser.add_argument("--cap-tenants", type=int, default=2)
    parser.add_argument("--cap-attempts", type=int, default=10)
    parser.add_argument("--cap-minutes", type=float, default=3.0)
    parser.add_argument("--max-error-rate", type=float, default=0.0)
    parser.add_argument("--max-p50-ms", type=float, default=None)
    parser.add_argument("--max-p95-ms", type=float, default=500.0)
    parser.add_argument("--min-throughput-ops", type=float, default=None)
    parser.add_argument("--json", action="store_true",
                        help="print the JSON report instead of a summary")
    parser.add_argument("--output", type=pathlib.Path, default=None,
                        help="also write the JSON report to this path")
    args = parser.parse_args(argv)
    config = LoadConfig(
        tenants=args.tenants, sessions_per_tenant=args.sessions_per_tenant,
        ops_per_tenant=args.ops_per_tenant, workers=args.workers,
        seed=args.seed, minutes_per_event=args.minutes_per_event,
        duplicate_attempts=args.duplicate_attempts,
        duplicate_minutes=args.duplicate_minutes,
        cap_tenants=args.cap_tenants, cap_attempts=args.cap_attempts,
        cap_minutes=args.cap_minutes, max_error_rate=args.max_error_rate,
        max_p50_ms=args.max_p50_ms, max_p95_ms=args.max_p95_ms,
        min_throughput_ops=args.min_throughput_ops)
    try:
        config.validate()
    except ValueError as exc:
        parser.error(str(exc))
    report = run_load_test(config)
    if args.output is not None:
        try:
            args.output.write_text(json.dumps(report, indent=2) + "\n",
                                   encoding="utf-8")
        except OSError as exc:
            print(f"cannot write report: {exc}", file=sys.stderr)
            return 2
    if args.json:
        print(json.dumps(report, indent=2))
    else:
        _print_summary(report)
        if args.output is not None:
            print(f"JSON report written to {args.output}")
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
