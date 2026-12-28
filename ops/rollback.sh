#!/usr/bin/env bash
# Rollback to the last known-good SHA recorded by a healthy deploy.
# Dry-run by default; --execute requires owner approval.
set -euo pipefail
if [ "$#" -gt 1 ]; then
  echo "usage: $0 [--dry-run|--execute]" >&2; exit 2
fi
MODE="${1:---dry-run}"
case "$MODE" in
  --dry-run|--execute) ;;
  *) echo "rollback refused: unknown mode '$MODE' (use --dry-run or --execute)" >&2; exit 2 ;;
esac
APP="${AI_TWIN_APP:-$HOME/ai-twin}"
SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
KNOWN="$APP/.known-good-sha"
if [ ! -s "$KNOWN" ]; then echo "rollback refused: no known-good SHA recorded" >&2; exit 1; fi
# Whole-file validation: extracting hex characters from arbitrary
# content could fabricate a SHA that was never recorded.
SHA="$(tr -d '[:space:]' < "$KNOWN" | tr 'A-F' 'a-f')"
case "$SHA" in
  *[!0-9a-f]*|'') echo "rollback refused: invalid known-good SHA" >&2; exit 1 ;;
esac
if [ "${#SHA}" -lt 7 ] || [ "${#SHA}" -gt 40 ]; then
  echo "rollback refused: invalid known-good SHA" >&2; exit 1
fi
echo "rollback mode: $MODE target known-good: $SHA"
if [ "$MODE" != "--execute" ]; then echo "dry-run only: would redeploy $SHA, restart, health-check"; exit 0; fi
# DB compatibility: snapshot current data (WAL-safe via backup.py)
# before rolling code back; refuse if the snapshot fails.
# backup.py has no --app flag: it takes --sessions-dir /
# --backend-data-dir, defaulting to $OPS_SESSIONS_DIR /
# $OPS_BACKEND_DATA_DIR (or the SESSIONS_DIR / BACKEND_DATA_DIR
# aliases) and then to paths relative to its own location. Only
# pass explicit dirs when no env override is configured, so an
# operator-configured location is never silently replaced by the
# $APP defaults (which could snapshot the wrong/empty tree).
BACKUP_ARGS=(create)
if [ -z "${OPS_SESSIONS_DIR:-}${SESSIONS_DIR:-}" ]; then
  BACKUP_ARGS+=(--sessions-dir "$APP/agent/sessions")
fi
if [ -z "${OPS_BACKEND_DATA_DIR:-}${BACKEND_DATA_DIR:-}" ]; then
  BACKUP_ARGS+=(--backend-data-dir "$APP/backend-data")
fi
python3 "$SCRIPT_DIR/backup.py" "${BACKUP_ARGS[@]}" || { echo "rollback refused: pre-rollback DB snapshot failed" >&2; exit 1; }
AI_TWIN_APP="$APP" AI_TWIN_REF="$SHA" bash "$SCRIPT_DIR/deploy-oracle.sh"
HEALTH_URL="${AI_TWIN_HEALTH_URL:-http://127.0.0.1:18787/health}"
curl -fsS -m 10 "$HEALTH_URL" | grep -qF "$SHA" || { echo "rollback health/SHA mismatch" >&2; exit 1; }
curl -fsS -m 10 "$HEALTH_URL"
