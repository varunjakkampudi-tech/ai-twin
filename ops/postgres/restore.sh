#!/usr/bin/env bash
# AI Twin Postgres restore — pg_restore into an explicit target database.
#
# Dry-run by default: validates inputs and prints the plan, changes nothing.
#   ops/postgres/restore.sh --file <archive.dump> --target-db ai_twin_drill
#   ops/postgres/restore.sh --file <archive.dump> --target-db ai_twin_drill \
#       --apply --confirm RESTORE-ai_twin_drill
#
# Safety guards (all enforced, none optional):
#   * --file and --target-db are always required; there is no default target.
#   * Real restore needs --apply AND --confirm RESTORE-<target-db> typed out.
#   * Target must end in _drill or _restore, unless
#     --allow-production-target is given (production overwrite path).
#   * Restoring over the production database name (POSTGRES_DB) is refused
#     without --allow-production-target, even with --apply/--confirm.
#   * If a .sha256 sidecar sits next to the archive, it must verify.
#   * The archive must list cleanly (pg_restore --list) before any restore.
#   * The target database is created if absent; existing objects in it are
#     dropped/recreated by pg_restore --clean --if-exists. That is exactly
#     why the target name guards above exist.
# Configuration: ops/postgres/.env (whitelisted keys, never sourced) or the
# process environment, which wins. No password is printed or passed on a
# command line; pg_restore runs inside the container over the local socket.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
COMPOSE_FILE="$SCRIPT_DIR/docker-compose.yml"
ENV_FILE="${AI_TWIN_PG_ENV_FILE:-$SCRIPT_DIR/.env}"
APPLY=0
ALLOW_PROD=0
ARCHIVE=""
TARGET_DB=""
CONFIRM=""

usage() {
  echo "usage: $0 --file <archive.dump> --target-db <name> [--apply --confirm RESTORE-<name>] [--allow-production-target]" >&2
}

while [ "$#" -gt 0 ]; do
  case "$1" in
    --apply) APPLY=1; shift ;;
    --allow-production-target) ALLOW_PROD=1; shift ;;
    --file) [ "$#" -ge 2 ] || { usage; exit 2; }; ARCHIVE="$2"; shift 2 ;;
    --target-db) [ "$#" -ge 2 ] || { usage; exit 2; }; TARGET_DB="$2"; shift 2 ;;
    --confirm) [ "$#" -ge 2 ] || { usage; exit 2; }; CONFIRM="$2"; shift 2 ;;
    -h|--help) usage; exit 0 ;;
    *) echo "error: unknown argument: $1" >&2; usage; exit 2 ;;
  esac
done

[ -n "$ARCHIVE" ] || { echo "error: --file is required" >&2; usage; exit 2; }
[ -n "$TARGET_DB" ] || { echo "error: --target-db is required" >&2; usage; exit 2; }
[ -f "$ARCHIVE" ] || { echo "error: archive not found: $ARCHIVE" >&2; exit 2; }

# --- read whitelisted KEY=VALUE pairs from .env without sourcing it -------
read_env_file() {
  local key value
  [ -f "$ENV_FILE" ] || return 0
  while IFS='=' read -r key value || [ -n "$key" ]; do
    case "$key" in
      POSTGRES_DB|POSTGRES_USER|POSTGRES_PASSWORD|POSTGRES_PORT)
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

for ident in "$POSTGRES_DB" "$POSTGRES_USER" "$TARGET_DB"; do
  case "$ident" in
    ''|*[!A-Za-z0-9_]*)
      echo "error: unsafe identifier '$ident' (letters, digits, _ only)" >&2
      exit 2 ;;
  esac
done

# --- target guards ----------------------------------------------------------
if [ "$TARGET_DB" = "$POSTGRES_DB" ] && [ "$ALLOW_PROD" != "1" ]; then
  echo "error: target '$TARGET_DB' is the production database." >&2
  echo "       Refusing. Use a *_drill / *_restore target, or pass" >&2
  echo "       --allow-production-target if this overwrite is intended" >&2
  echo "       (take a fresh backup first — see restore-drill.md)." >&2
  exit 2
fi
case "$TARGET_DB" in
  *_drill|*_restore) ;;
  *)
    if [ "$ALLOW_PROD" != "1" ]; then
      echo "error: target '$TARGET_DB' does not end in _drill or _restore." >&2
      echo "       Refusing without --allow-production-target." >&2
      exit 2
    fi
    ;;
esac

# --- checksum sidecar -------------------------------------------------------
if [ -f "$ARCHIVE.sha256" ]; then
  if command -v sha256sum >/dev/null 2>&1; then
    if ! (cd "$(dirname "$ARCHIVE")" && sha256sum -c "$(basename "$ARCHIVE").sha256" >/dev/null); then
      echo "error: checksum verification failed for $ARCHIVE" >&2
      exit 1
    fi
    echo "checksum: ok ($ARCHIVE.sha256)"
  else
    echo "warning: sha256sum not found; sidecar present but unverified" >&2
  fi
else
  echo "warning: no .sha256 sidecar next to archive; proceeding unverified" >&2
fi

echo "archive  : $ARCHIVE"
echo "target   : $TARGET_DB (production database: $POSTGRES_DB)"
echo "compose  : $COMPOSE_FILE"

if [ "$APPLY" != "1" ]; then
  echo
  echo "Dry run only — nothing restored. To restore for real:"
  echo "  $0 --file $ARCHIVE --target-db $TARGET_DB --apply --confirm RESTORE-$TARGET_DB"
  exit 0
fi

if [ "$CONFIRM" != "RESTORE-$TARGET_DB" ]; then
  echo "error: --apply requires --confirm RESTORE-$TARGET_DB (typed exactly)" >&2
  exit 2
fi

command -v docker >/dev/null 2>&1 || {
  echo "error: docker not found on PATH" >&2; exit 2; }

if ! docker compose -f "$COMPOSE_FILE" exec -T postgres \
      pg_isready -U "$POSTGRES_USER" -d "$POSTGRES_DB" >/dev/null 2>&1; then
  echo "error: Postgres container is not ready (docker compose ps / logs)." >&2
  exit 1
fi

# Archive must list cleanly before we touch the target.
if ! docker compose -f "$COMPOSE_FILE" exec -T postgres \
      pg_restore --list < "$ARCHIVE" >/dev/null; then
  echo "error: pg_restore --list failed; archive is not restorable." >&2
  exit 1
fi
echo "archive listing: ok"

# Create the target database if it does not exist yet. Identifiers were
# validated above to [A-Za-z0-9_], so interpolation here is safe.
EXISTS="$(docker compose -f "$COMPOSE_FILE" exec -T postgres \
  psql -U "$POSTGRES_USER" -d postgres -tAc \
  "SELECT 1 FROM pg_database WHERE datname = '$TARGET_DB'")"
if [ "$EXISTS" != "1" ]; then
  echo "creating target database: $TARGET_DB"
  docker compose -f "$COMPOSE_FILE" exec -T postgres \
    createdb -U "$POSTGRES_USER" "$TARGET_DB"
fi

echo "restoring into $TARGET_DB (existing objects will be dropped/recreated)..."
docker compose -f "$COMPOSE_FILE" exec -T postgres \
  pg_restore -U "$POSTGRES_USER" -d "$TARGET_DB" \
  --clean --if-exists --no-owner --no-privileges < "$ARCHIVE"

echo "restore complete: $TARGET_DB"
echo "next: run the verification queries in ops/postgres/restore-drill.md"
echo "      before pointing any application at this database."
