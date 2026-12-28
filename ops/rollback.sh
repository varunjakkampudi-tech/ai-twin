#!/usr/bin/env bash
# Rollback to the last known-good SHA recorded by a healthy deploy.
# Dry-run by default; --execute requires owner approval.
set -euo pipefail
MODE="${1:---dry-run}"
APP="${AI_TWIN_APP:-$HOME/ai-twin}"
KNOWN="$APP/.known-good-sha"
if [ ! -s "$KNOWN" ]; then echo "rollback refused: no known-good SHA recorded" >&2; exit 1; fi
SHA="$(tr -cd '0-9a-f' < "$KNOWN")"
if [ "${#SHA}" -lt 7 ]; then echo "rollback refused: invalid known-good SHA" >&2; exit 1; fi
echo "rollback mode: $MODE target known-good: $SHA"
if [ "$MODE" != "--execute" ]; then echo "dry-run only: would redeploy $SHA, restart, health-check"; exit 0; fi
# DB compatibility: snapshot current DB (WAL-safe via backup.py) before
# rolling code back; refuse if snapshot fails.
python3 "$(dirname "$0")/backup.py" --app "$APP" || { echo "rollback refused: pre-rollback DB snapshot failed" >&2; exit 1; }
AI_TWIN_REF="$SHA" bash "$(dirname "$0")/deploy-oracle.sh"
curl -fsS -m 10 http://127.0.0.1:18787/health | grep -q "$SHA" || { echo "rollback health/SHA mismatch" >&2; exit 1; }
curl -fsS -m 10 http://127.0.0.1:18787/health
