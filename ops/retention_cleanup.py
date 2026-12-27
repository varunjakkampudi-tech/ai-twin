#!/usr/bin/env python3
"""Retention cleanup for AI Twin session notes + backend records.

Independent of any live session (run from the systemd timer / cron):

- Agent notes: deletes note-shaped files (``*.json`` / ``*.md`` /
  ``*.enc``) under the sessions dir older than the retention window.
  ``usage-ledger.json`` and ``consent.json`` are never touched. This
  mirrors ``agent/src/notes.py:cleanup_retention`` without importing
  agent code.
- Backend records: deletes ``*.json.enc`` records under the backend
  data dir (every owner, every kind) whose envelope ``created_at`` is
  older than the window, mirroring ``backend`` ``cleanup_expired``.
  Records that cannot be dated are never deleted.

Symlinks are never followed or deleted. ``--dry-run`` lists only.

Exit codes: 0 ok, 2 bad config / lock held / delete failure.
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _ops_common import (backend_data_dir, emit, env_int, fail, file_lock,
                         iso, send_alert, sessions_dir, utcnow)

RETAINED_STORES = ("usage-ledger.json", "consent.json")
NOTE_SUFFIXES = (".json", ".md", ".enc")


def plan_sessions(directory: Path, cutoff_ts: float) -> dict:
    expired, kept = [], 0
    if directory.is_dir():
        for path in sorted(directory.rglob("*")):
            if path.is_symlink() or not path.is_file():
                continue
            if path.suffix not in NOTE_SUFFIXES or path.name in RETAINED_STORES:
                continue
            if path.stat().st_mtime < cutoff_ts:
                expired.append(path)
            else:
                kept += 1
    return {"expired": expired, "kept": kept}


def plan_backend(directory: Path, cutoff: datetime) -> dict:
    expired, kept, undatable = [], 0, 0
    if directory.is_dir():
        for path in sorted(directory.rglob("*.json.enc")):
            if path.is_symlink() or not path.is_file():
                continue
            try:
                envelope = json.loads(path.read_text(encoding="utf-8"))
                created = datetime.fromisoformat(envelope["created_at"])
                if created.tzinfo is None:
                    created = created.replace(tzinfo=timezone.utc)
            except Exception:
                undatable += 1  # never delete what we cannot date
                continue
            if created < cutoff:
                expired.append(path)
            else:
                kept += 1
    return {"expired": expired, "kept": kept, "undatable": undatable}


def run(args, now: datetime | None = None) -> dict:
    now = now or utcnow()
    cutoff = now - timedelta(days=args.retention_days)
    sessions = plan_sessions(Path(args.sessions_dir), cutoff.timestamp())
    backend = (plan_backend(Path(args.backend_data_dir), cutoff)
               if args.backend_data_dir else
               {"expired": [], "kept": 0, "undatable": 0})
    deleted, errors = [], []
    for path in sessions["expired"] + backend["expired"]:
        if args.dry_run:
            deleted.append(str(path))
            continue
        try:
            path.unlink()
            deleted.append(str(path))
        except OSError as exc:
            errors.append(f"{path}: {exc}")
    return {
        "job": "retention-cleanup",
        "at": iso(now),
        "dry_run": bool(args.dry_run),
        "retention_days": args.retention_days,
        "cutoff": iso(cutoff),
        "sessions_dir": str(args.sessions_dir),
        "backend_data_dir": str(args.backend_data_dir or ""),
        "expired_sessions": len(sessions["expired"]),
        "expired_backend": len(backend["expired"]),
        "kept_sessions": sessions["kept"],
        "kept_backend": backend["kept"],
        "undatable_backend": backend["undatable"],
        "deleted": deleted,
        "errors": errors,
    }


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sessions-dir", default=None,
                        help="default: OPS_SESSIONS_DIR/SESSIONS_DIR or agent/sessions")
    parser.add_argument("--backend-data-dir", default=None,
                        help="default: OPS_BACKEND_DATA_DIR/BACKEND_DATA_DIR or backend-data; "
                             "pass '' to skip backend records")
    parser.add_argument("--retention-days", type=int, default=None,
                        help="default: OPS_RETENTION_DAYS or NOTES_RETENTION_DAYS or 30")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    try:
        if args.retention_days is None:
            args.retention_days = env_int(
                "OPS_RETENTION_DAYS", env_int("NOTES_RETENTION_DAYS", 30))
    except ValueError as exc:
        return fail(str(exc))
    if not 1 <= args.retention_days <= 365:
        return fail("retention days must be 1..365")
    args.sessions_dir = args.sessions_dir or str(sessions_dir())
    if args.backend_data_dir is None:
        args.backend_data_dir = str(backend_data_dir())
    try:
        if args.dry_run:
            result = run(args)
        else:
            with file_lock("retention-cleanup"):
                result = run(args)
    except RuntimeError as exc:
        return fail(str(exc))
    verb = "Would delete" if args.dry_run else "Deleted"
    lines = [f"{verb}: {path}" for path in result["deleted"]]
    lines.append(
        f"Retention cleanup ({result['retention_days']}d, cutoff {result['cutoff']}): "
        f"{len(result['deleted'])} expired "
        f"({result['expired_sessions']} session, {result['expired_backend']} backend), "
        f"{result['kept_sessions'] + result['kept_backend']} kept, "
        f"{result['undatable_backend']} undatable kept"
        + (" [dry run]" if args.dry_run else ""))
    emit(result, args.json, lines)
    if result["errors"]:
        send_alert("retention-cleanup", "critical",
                   "Retention cleanup could not delete some expired files",
                   {"errors": result["errors"]}, dry_run=args.dry_run)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
