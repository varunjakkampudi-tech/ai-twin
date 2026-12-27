#!/usr/bin/env python3
"""Health check for the AI Twin backend + local data, for timer/cron.

Checks (each ok / warn / critical):
- backend ``GET /health`` (default http://127.0.0.1:8787/health,
  OPS_HEALTH_URL; ``--no-http`` skips it for offline/dry runs). This is
  the only network call and it goes to our own backend, never a
  paid provider.
- sessions + backend data dirs exist (warn if missing: nothing
  recorded yet is not an outage).
- usage ledger parses (critical if corrupt: cost caps fail closed).
- newest backup age (warn > OPS_BACKUP_MAX_AGE_HOURS, default 36;
  critical if no backup at all and --require-backup).
- free disk on the data filesystem (warn < 15%, critical < 5%;
  OPS_DISK_WARN_PCT / OPS_DISK_CRITICAL_PCT).

On warn/critical an alert is recorded (and POSTed to
OPS_ALERT_WEBHOOK_URL if configured). ``--dry-run`` runs every check
but records/sends no alert.

Exit codes: 0 ok, 1 warn, 2 critical or bad config.
"""
from __future__ import annotations

import argparse
import json
import shutil
import sys
import urllib.error
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _ops_common import (backup_dir, backend_data_dir, emit, env, env_float,
                         fail, iso, send_alert, sessions_dir, utcnow)

OK, WARN, CRITICAL = "ok", "warn", "critical"
_RANK = {OK: 0, WARN: 1, CRITICAL: 2}


def check_http(url: str, timeout: float) -> dict:
    try:
        request = urllib.request.Request(url, method="GET")
        with urllib.request.urlopen(request, timeout=timeout) as response:
            body = response.read(65536)
            status = response.status
    except urllib.error.HTTPError as exc:
        return {"name": "backend-health", "status": CRITICAL,
                "detail": f"{url} returned HTTP {exc.code}"}
    except Exception as exc:
        return {"name": "backend-health", "status": CRITICAL,
                "detail": f"{url} unreachable: {type(exc).__name__}: {exc}"}
    detail = f"{url} HTTP {status}"
    try:
        payload = json.loads(body)
        if isinstance(payload, dict) and payload.get("status"):
            detail += f", status={payload['status']}"
    except Exception:
        pass
    return {"name": "backend-health",
            "status": OK if status == 200 else CRITICAL, "detail": detail}


def check_dir(name: str, path: Path) -> dict:
    if path.is_dir():
        return {"name": name, "status": OK, "detail": f"{path} exists"}
    return {"name": name, "status": WARN,
            "detail": f"{path} missing (nothing recorded yet?)"}


def check_ledger(sessions: Path) -> dict:
    ledger = sessions / "usage-ledger.json"
    if not ledger.is_file():
        return {"name": "usage-ledger", "status": OK,
                "detail": "no ledger yet (no sessions recorded)"}
    try:
        data = json.loads(ledger.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            raise ValueError("ledger is not a JSON object")
    except Exception as exc:
        return {"name": "usage-ledger", "status": CRITICAL,
                "detail": f"ledger corrupt/unreadable: {exc} "
                          "(cost caps fail closed; investigate, do not delete)"}
    return {"name": "usage-ledger", "status": OK, "detail": "ledger parses"}


def check_backup(directory: Path, max_age_hours: float, required: bool) -> dict:
    backups = sorted(directory.glob("ai-twin-backup-*.enc")) \
        if directory.is_dir() else []
    if not backups:
        return {"name": "backup-freshness",
                "status": CRITICAL if required else WARN,
                "detail": f"no backups in {directory}"}
    newest = max(backups, key=lambda p: p.stat().st_mtime)
    age_hours = (utcnow().timestamp() - newest.stat().st_mtime) / 3600
    status = OK if age_hours <= max_age_hours else WARN
    return {"name": "backup-freshness", "status": status,
            "detail": f"newest {newest.name} is {age_hours:.1f}h old "
                      f"(limit {max_age_hours:g}h)"}


def check_disk(path: Path, warn_pct: float, critical_pct: float) -> dict:
    probe = path
    while not probe.exists() and probe.parent != probe:
        probe = probe.parent
    usage = shutil.disk_usage(probe)
    free_pct = 100.0 * usage.free / usage.total if usage.total else 0.0
    status = (CRITICAL if free_pct < critical_pct
              else WARN if free_pct < warn_pct else OK)
    return {"name": "disk-free", "status": status,
            "detail": f"{free_pct:.1f}% free on {probe} "
                      f"({usage.free // (1024 ** 3)} GiB)"}


def run(args) -> dict:
    checks = []
    if not args.no_http:
        checks.append(check_http(args.health_url, args.timeout))
    checks.append(check_dir("sessions-dir", Path(args.sessions_dir)))
    checks.append(check_dir("backend-data-dir", Path(args.backend_data_dir)))
    checks.append(check_ledger(Path(args.sessions_dir)))
    checks.append(check_backup(Path(args.backup_dir), args.backup_max_age_hours,
                               args.require_backup))
    checks.append(check_disk(Path(args.backend_data_dir),
                             args.disk_warn_pct, args.disk_critical_pct))
    worst = max((c["status"] for c in checks), key=lambda s: _RANK[s])
    return {"job": "health-check", "at": iso(utcnow()), "status": worst,
            "dry_run": bool(args.dry_run), "checks": checks}


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--health-url", default=None,
                        help="default OPS_HEALTH_URL or http://127.0.0.1:8787/health")
    parser.add_argument("--no-http", action="store_true",
                        help="skip the backend probe (offline/dry runs)")
    parser.add_argument("--timeout", type=float, default=5.0)
    parser.add_argument("--sessions-dir", default=None)
    parser.add_argument("--backend-data-dir", default=None)
    parser.add_argument("--backup-dir", default=None)
    parser.add_argument("--backup-max-age-hours", type=float, default=None)
    parser.add_argument("--require-backup", action="store_true",
                        help="no backup at all is critical, not warn")
    parser.add_argument("--disk-warn-pct", type=float, default=None)
    parser.add_argument("--disk-critical-pct", type=float, default=None)
    parser.add_argument("--dry-run", action="store_true",
                        help="run checks, record/send no alert")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    try:
        args.health_url = args.health_url or env(
            "OPS_HEALTH_URL", "http://127.0.0.1:8787/health")
        args.sessions_dir = args.sessions_dir or str(sessions_dir())
        args.backend_data_dir = args.backend_data_dir or str(backend_data_dir())
        args.backup_dir = args.backup_dir or str(backup_dir())
        if args.backup_max_age_hours is None:
            args.backup_max_age_hours = env_float("OPS_BACKUP_MAX_AGE_HOURS", 36)
        if args.disk_warn_pct is None:
            args.disk_warn_pct = env_float("OPS_DISK_WARN_PCT", 15)
        if args.disk_critical_pct is None:
            args.disk_critical_pct = env_float("OPS_DISK_CRITICAL_PCT", 5)
    except ValueError as exc:
        return fail(str(exc))
    if not 0 <= args.disk_critical_pct < args.disk_warn_pct <= 100:
        return fail("need 0 <= disk-critical-pct < disk-warn-pct <= 100")
    result = run(args)
    lines = [f"[{c['status']}] {c['name']}: {c['detail']}"
             for c in result["checks"]]
    lines.append(f"Health: {result['status']}"
                 + (" [dry run, no alert]" if args.dry_run else ""))
    if result["status"] != OK:
        result["alert"] = send_alert(
            "health-check", result["status"],
            "AI Twin health check: " + "; ".join(
                f"{c['name']}={c['status']}" for c in result["checks"]
                if c["status"] != OK),
            {"checks": result["checks"]}, dry_run=args.dry_run)
    emit(result, args.json, lines)
    return _RANK[result["status"]]


if __name__ == "__main__":
    raise SystemExit(main())
