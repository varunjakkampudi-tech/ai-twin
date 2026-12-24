#!/usr/bin/env python3
"""Operator CLI for server-side consent records (grant / revoke / check).

Usage:
  python3 scripts/consent_admin.py grant  --subject client@example.com --scope meeting --method signed-form
  python3 scripts/consent_admin.py revoke --subject client@example.com [--scope meeting]
  python3 scripts/consent_admin.py check  --subject client@example.com --scope meeting

Subjects are stored only as SHA-256 hashes. Store path: --store or
CONSENT_STORE_PATH (default sessions/consent.json, gitignored).
"""
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

AGENT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(AGENT_DIR))

from src.consent import SCOPES, ConsentError, ConsentStore  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["grant", "revoke", "check"])
    parser.add_argument("--subject", required=True,
                        help="participant/client identifier (stored hashed)")
    parser.add_argument("--scope", choices=list(SCOPES), default="meeting")
    parser.add_argument("--method", default="operator-cli")
    parser.add_argument("--ttl-hours", type=float, default=24 * 30)
    parser.add_argument("--store", default=os.environ.get(
        "CONSENT_STORE_PATH", str(AGENT_DIR / "sessions" / "consent.json")))
    args = parser.parse_args()
    store = ConsentStore(args.store)
    try:
        if args.action == "grant":
            rec = store.grant(args.subject, args.scope,
                              ttl_hours=args.ttl_hours, method=args.method)
            print(f"Granted {rec.scope} consent until {rec.expires_at} "
                  f"(policy {rec.policy_version})")
        elif args.action == "revoke":
            count = store.revoke(args.subject, args.scope)
            print(f"Revoked {count} {args.scope} consent record(s); "
                  "effective immediately, including live sessions")
        else:
            rec = store.require(args.subject, args.scope)
            print(f"Active {rec.scope} consent until {rec.expires_at}")
    except ConsentError as exc:
        print(f"CONSENT DENIED: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
