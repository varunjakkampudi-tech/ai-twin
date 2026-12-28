#!/usr/bin/env python3
"""Standalone retention cleanup for expired session notes (audit #2 #16).

Retention must not depend on a future session finishing, so run this on
a schedule independent of the agent, e.g. daily cron:

  15 3 * * *  cd ~/ai-twin/agent && .venv/bin/python scripts/retention_cleanup.py

or a systemd timer invoking the same command. Deletes note files older
than NOTES_RETENTION_DAYS (default 30) under SESSIONS_DIR (default
agent/sessions); the usage ledger and consent store are never touched.
Only those two non-secret settings are read from the environment/.env -
no secret value is read or printed.

Usage: retention_cleanup.py [--sessions-dir DIR] [--retention-days N]
                            [--dry-run]
Exit code 0 on success (including nothing to delete), 1 on bad config.
"""
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

AGENT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(AGENT_DIR))

from src.notes import NotesError, cleanup_retention  # noqa: E402


def _setting(name: str, default: str) -> str:
    value = (os.environ.get(name) or "").strip()
    if value:
        return value
    try:
        from dotenv import dotenv_values
        file_value = (dotenv_values(AGENT_DIR / ".env") or {}).get(name)
        if file_value and str(file_value).strip():
            return str(file_value).strip()
    except ImportError:
        pass
    return default


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sessions-dir", default=None,
                        help="default: SESSIONS_DIR or agent/sessions")
    parser.add_argument("--retention-days", type=int, default=None,
                        help="default: NOTES_RETENTION_DAYS or 30")
    parser.add_argument("--dry-run", action="store_true",
                        help="list expired files without deleting")
    args = parser.parse_args(argv)

    sessions_dir = args.sessions_dir or _setting(
        "SESSIONS_DIR", str(AGENT_DIR / "sessions"))
    if not Path(sessions_dir).is_absolute():
        sessions_dir = str(AGENT_DIR / sessions_dir)
    if args.retention_days is not None:
        retention_days = args.retention_days
    else:
        raw = _setting("NOTES_RETENTION_DAYS", "30")
        try:
            retention_days = int(raw)
        except ValueError:
            print(f"NOTES_RETENTION_DAYS must be an integer, got {raw!r}",
                  file=sys.stderr)
            return 1
    try:
        result = cleanup_retention(sessions_dir, retention_days,
                                   dry_run=args.dry_run)
    except NotesError as exc:
        print(f"Retention cleanup refused: {exc}", file=sys.stderr)
        return 1
    verb = "Would delete" if args.dry_run else "Deleted"
    for path in result["deleted"]:
        print(f"{verb}: {path}")
    print(f"Retention cleanup: {len(result['deleted'])} expired file(s) "
          f"{'listed (dry run)' if args.dry_run else 'deleted'}, "
          f"{result['kept']} kept (retention {retention_days} days, "
          f"dir {sessions_dir})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
