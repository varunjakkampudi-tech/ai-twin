#!/usr/bin/env bash
# Deploy AI Twin backend + agent on the Oracle VM from the main branch.
# Run ON the VM as the service user. Idempotent; preserves .env files,
# sessions and backend-data. Never touches other projects on the VM.
# Usage: ops/deploy-oracle.sh [--dry-run]
set -euo pipefail

REPO_URL="${AI_TWIN_REPO_URL:-https://github.com/varunjakkampudi-tech/ai-twin.git}"
BRANCH="${AI_TWIN_BRANCH:-main}"
REF="${AI_TWIN_REF:-}"
SRC="${AI_TWIN_SRC:-$HOME/ai-twin-src}"
APP="${AI_TWIN_APP:-$HOME/ai-twin}"
HEALTH_URL="${AI_TWIN_HEALTH_URL:-http://127.0.0.1:18787/health}"
DRY_RUN=0
[ "${1:-}" = "--dry-run" ] && DRY_RUN=1

log() { printf '[deploy] %s\n' "$*"; }

if [ ! -d "$SRC/.git" ]; then
  log "cloning $REPO_URL ($BRANCH) -> $SRC"
  [ "$DRY_RUN" = 1 ] || git clone --branch "$BRANCH" --depth 1 "$REPO_URL" "$SRC"
else
  log "fetching $BRANCH in $SRC"
  if [ "$DRY_RUN" = 0 ]; then
    if [ -n "$REF" ]; then
      git -C "$SRC" fetch --depth 1 origin "$REF"
      git -C "$SRC" checkout --detach FETCH_HEAD
    else
      git -C "$SRC" fetch --depth 1 origin "$BRANCH"
      git -C "$SRC" checkout -B "$BRANCH" "origin/$BRANCH"
    fi
  fi
fi
[ "$DRY_RUN" = 0 ] && log "deploying commit $(git -C "$SRC" rev-parse --short HEAD)"

# Sync code only; secrets/data/logs on the VM are never overwritten.
for dir in backend agent ops scripts assets docs; do
  log "sync $dir/"
  if [ "$DRY_RUN" = 0 ]; then
    mkdir -p "$APP/$dir"
    rsync -a --delete \
      --exclude '.env' --exclude 'sessions/' --exclude '.venv/' --exclude '__pycache__/' \
      --exclude '.venv/' --exclude 'venv/' \
      --exclude '*.log' --exclude 'backend-data/' \
      "$SRC/$dir/" "$APP/$dir/"
  fi
done
if [ "$DRY_RUN" = 0 ]; then
  for f in index.html sw.js manifest.webmanifest; do
    test -f "$SRC/$f" || { log "missing static asset $f"; exit 1; }
    cp "$SRC/$f" "$APP/$f"
  done
fi

if [ "$DRY_RUN" = 1 ]; then log "dry-run complete, nothing changed"; exit 0; fi

DEPLOY_SHA="$(git -C "$SRC" rev-parse HEAD)"
# Bind running backend to exact deployed SHA (health/system report it).
if [ -f "$APP/backend/.env" ]; then
  grep -v '^AI_TWIN_DEPLOY_SHA=' "$APP/backend/.env" > "$APP/backend/.env.tmp" || true
  printf 'AI_TWIN_DEPLOY_SHA=%s\n' "$DEPLOY_SHA" >> "$APP/backend/.env.tmp"
  chmod 600 "$APP/backend/.env.tmp" && mv "$APP/backend/.env.tmp" "$APP/backend/.env"
fi
log "restarting services"
systemctl --user restart ai-twin-backend ai-twin-agent
sleep 3
systemctl --user is-active ai-twin-backend ai-twin-agent

log "health check $HEALTH_URL"
curl -fsS -m 10 "$HEALTH_URL" | grep -q "$DEPLOY_SHA" || { log "health deploy_sha mismatch"; exit 1; }
curl -fsS -m 10 "$HEALTH_URL"
echo
# Only a healthy deploy becomes the rollback target.
git -C "$SRC" rev-parse HEAD > "$APP/.known-good-sha"
log "deploy complete; known-good $(cat "$APP/.known-good-sha")"
