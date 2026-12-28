#!/usr/bin/env bash
# AI Twin Postgres backup — pg_dump (custom format) via Docker Compose.
#
# Dry-run by default: prints the plan and writes nothing.
#   ops/postgres/backup.sh            # dry run
#   ops/postgres/backup.sh --apply    # write archive + sha256, verify, prune
#
# Configuration comes from ops/postgres/.env (host-only, mode 0600, never
# committed; see .env.example) or the process environment, which wins.
# Only whitelisted keys are read from the file; it is never sourced, so a
# stray line in .env cannot execute code. No password is ever printed or
# passed on a command line: pg_dump runs inside the container, where the
# role is already authenticated over the local socket.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
COMPOSE_FILE="$SCRIPT_DIR/docker-compose.yml"
ENV_FILE="${AI_TWIN_PG_ENV_FILE:-$SCRIPT_DIR/.env}"
APPLY=0

usage() {
  echo "usage: $0 [--apply]" >&2
  echo "  (no flag)  dry run: print plan, write nothing" >&2
  echo "  --apply    create + verify the backup archive, then prune" >&2
}

for arg in "$@"; do
  case "$arg" in
    --apply) APPLY=1 ;;
    -h|--help) usage; exit 0 ;;
    *) echo "error: unknown argument: $arg" >&2; usage; exit 2 ;;
  esac
done

# --- read whitelisted KEY=VALUE pairs from .env without sourcing it -------
read_env_file() {
  local key value
  [ -f "$ENV_FILE" ] || return 0
  while IFS='=' read -r key value || [ -n "$key" ]; do
    case "$key" in
      POSTGRES_DB|POSTGRES_USER|POSTGRES_PASSWORD|POSTGRES_PORT|\
      AI_TWIN_PG_BACKUP_DIR|AI_TWIN_PG_BACKUP_KEEP)
        # Environment wins over the file. Normalise like Compose
        # does: strip a trailing CR (CRLF-edited .env) and one pair
        # of surrounding quotes, so the values checked here match
        # the values the container actually started with.
        value="${value%$'\r'}"
        case "$value" in
          '""'|"''") value="" ;;
          \"?*\") value="${value:1:${#value}-2}" ;;
          \'?*\') value="${value:1:${#value}-2}" ;;
        esac
        if [ -z "${!key:-}" ]; then
          printf -v "$key" '%s' "$value"
        fi
        ;;
    esac
  done < "$ENV_FILE"
}
read_env_file

POSTGRES_DB="${POSTGRES_DB:-ai_twin}"
POSTGRES_USER="${POSTGRES_USER:-ai_twin_app}"
BACKUP_DIR="${AI_TWIN_PG_BACKUP_DIR:-/var/backups/ai-twin-postgres}"
KEEP="${AI_TWIN_PG_BACKUP_KEEP:-14}"

# --- guards -----------------------------------------------------------------
case "$KEEP" in
  ''|*[!0-9]*) echo "error: AI_TWIN_PG_BACKUP_KEEP must be a positive integer" >&2; exit 2 ;;
esac
[ "$KEEP" -ge 1 ] || { echo "error: AI_TWIN_PG_BACKUP_KEEP must be >= 1" >&2; exit 2; }

if [ -z "${POSTGRES_PASSWORD:-}" ] || \
   [ "$POSTGRES_PASSWORD" = "CHANGE_ME_PLACEHOLDER_NOT_A_REAL_PASSWORD" ]; then
  if [ "$APPLY" = "1" ]; then
    echo "error: POSTGRES_PASSWORD is unset or still the placeholder." >&2
    echo "       Set a real generated password in $ENV_FILE (mode 0600)." >&2
    exit 2
  fi
  echo "warning: POSTGRES_PASSWORD unset/placeholder; --apply will refuse" >&2
  echo "         until a real password is set in $ENV_FILE (mode 0600)." >&2
fi

# Database/role names go into container commands; keep them identifier-safe.
for ident in "$POSTGRES_DB" "$POSTGRES_USER"; do
  case "$ident" in
    ''|*[!A-Za-z0-9_]*)
      echo "error: unsafe identifier '$ident' (letters, digits, _ only)" >&2
      exit 2 ;;
  esac
done

STAMP="$(date -u +%Y%m%dT%H%M%SZ)"
ARCHIVE="$BACKUP_DIR/ai-twin-${POSTGRES_DB}-${STAMP}.dump"

echo "database : $POSTGRES_DB (role $POSTGRES_USER)"
echo "archive  : $ARCHIVE"
echo "keep     : newest $KEEP archive(s) in $BACKUP_DIR"
echo "compose  : $COMPOSE_FILE"

if [ "$APPLY" != "1" ]; then
  echo
  echo "Dry run only — nothing written. Re-run with --apply to back up."
  echo "Would run: docker compose exec -T postgres pg_dump -U $POSTGRES_USER -d $POSTGRES_DB -Fc"
  exit 0
fi

command -v docker >/dev/null 2>&1 || {
  echo "error: docker not found on PATH" >&2; exit 2; }

# Container must be running and healthy before we trust a dump from it.
if ! docker compose -f "$COMPOSE_FILE" exec -T postgres \
      pg_isready -U "$POSTGRES_USER" -d "$POSTGRES_DB" >/dev/null 2>&1; then
  echo "error: Postgres container is not ready (docker compose ps / logs)." >&2
  exit 1
fi

mkdir -p "$BACKUP_DIR"
chmod 700 "$BACKUP_DIR" 2>/dev/null || true

TMP_ARCHIVE="$ARCHIVE.partial"
# Never leave a partial archive looking like a finished backup.
trap 'rm -f "$TMP_ARCHIVE"' EXIT

docker compose -f "$COMPOSE_FILE" exec -T postgres \
  pg_dump -U "$POSTGRES_USER" -d "$POSTGRES_DB" -Fc > "$TMP_ARCHIVE"
chmod 600 "$TMP_ARCHIVE"

# Verify the archive is listable before calling it a backup.
if ! docker compose -f "$COMPOSE_FILE" exec -T postgres \
      pg_restore --list < "$TMP_ARCHIVE" >/dev/null; then
  echo "error: pg_restore --list failed; archive discarded." >&2
  exit 1
fi

mv "$TMP_ARCHIVE" "$ARCHIVE"
trap - EXIT
chmod 600 "$ARCHIVE"

# Checksum sidecar (restore.sh verifies it when present).
if command -v sha256sum >/dev/null 2>&1; then
  (cd "$BACKUP_DIR" && sha256sum "$(basename "$ARCHIVE")" > "$(basename "$ARCHIVE").sha256")
  chmod 600 "$ARCHIVE.sha256"
else
  echo "warning: sha256sum not found; no checksum sidecar written" >&2
fi

echo "backup written: $ARCHIVE ($(du -h "$ARCHIVE" | cut -f1))"
echo "reminder: copy this archive off the host; same-disk copies do not"
echo "          survive disk/host loss. See ops/postgres/restore-drill.md."

# --- prune: keep the newest $KEEP archives for this database ---------------
# Only files matching our own naming pattern are ever removed.
mapfile -t OLD < <(
  ls -1t "$BACKUP_DIR"/ai-twin-"$POSTGRES_DB"-*.dump 2>/dev/null | tail -n +"$((KEEP + 1))"
)
for f in "${OLD[@]:-}"; do
  [ -n "$f" ] || continue
  echo "pruning old backup: $f"
  rm -f "$f" "$f.sha256"
done
