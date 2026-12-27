#!/usr/bin/env bash
# Install AI Twin ops systemd timers on the VM. Dry-run by default:
# prints every step and changes nothing. Re-run with --apply as root.
#
#   ops/install.sh            # dry run
#   sudo ops/install.sh --apply
#
# Assumes the repo is at /opt/ai-twin with agent/.venv present (the
# backup script needs the venv's cryptography package). Override with
# AI_TWIN_HOME=/path if the checkout lives elsewhere — unit paths are
# rewritten to match.
set -euo pipefail

APPLY=0
[ "${1:-}" = "--apply" ] && APPLY=1
APP_HOME="${AI_TWIN_HOME:-/opt/ai-twin}"
OPS_USER="${AI_TWIN_USER:-ai-twin}"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
UNITS=(ai-twin-retention ai-twin-backup ai-twin-health ai-twin-usage-alert)

run() {
  echo "+ $*"
  if [ "$APPLY" = "1" ]; then "$@"; fi
}

if [ "$APPLY" = "1" ] && [ "$(id -u)" != "0" ]; then
  echo "error: --apply must run as root (sudo)" >&2
  exit 2
fi
if [ ! -x "$APP_HOME/agent/.venv/bin/python" ]; then
  echo "warning: $APP_HOME/agent/.venv/bin/python not found;" >&2
  echo "         create the agent venv first (backup needs cryptography)" >&2
fi

# Service user (no login shell, no home access needed).
if ! id "$OPS_USER" >/dev/null 2>&1; then
  run useradd --system --no-create-home --shell /usr/sbin/nologin "$OPS_USER"
fi

# Directories: data (0700), backups (0700), state/alerts (0700), config.
run install -d -m 0700 -o "$OPS_USER" -g "$OPS_USER" \
  "$APP_HOME/agent/sessions" "$APP_HOME/backend-data" \
  /var/backups/ai-twin /var/lib/ai-twin/ops
run install -d -m 0750 -o root -g "$OPS_USER" /etc/ai-twin

# Environment file: create from the example only if absent, never
# overwrite an operator-edited file (it holds the backup key path).
if [ ! -f /etc/ai-twin/ops.env ]; then
  run install -m 0600 -o "$OPS_USER" -g "$OPS_USER" \
    "$SCRIPT_DIR/ops.env.example" /etc/ai-twin/ops.env
  echo "note: edit /etc/ai-twin/ops.env and create /etc/ai-twin/backup.key"
  echo "      (0600, $OPS_USER) before enabling the backup timer"
else
  echo "keep: /etc/ai-twin/ops.env already exists"
fi

# Units, with the checkout path rewritten if AI_TWIN_HOME differs.
for unit in "${UNITS[@]}"; do
  for suffix in service timer; do
    src="$SCRIPT_DIR/systemd/$unit.$suffix"
    dst="/etc/systemd/system/$unit.$suffix"
    if [ "$APPLY" = "1" ]; then
      sed "s|/opt/ai-twin|$APP_HOME|g" "$src" > "$dst"
      chmod 0644 "$dst"
      echo "+ installed $dst"
    else
      echo "+ install $src -> $dst (paths rewritten to $APP_HOME)"
    fi
  done
done

run systemctl daemon-reload
for unit in "${UNITS[@]}"; do
  run systemctl enable --now "$unit.timer"
done

echo
if [ "$APPLY" = "1" ]; then
  systemctl list-timers 'ai-twin-*' --no-pager || true
  echo "Done. Verify: systemctl status ai-twin-backup.timer"
  echo "First backup now: sudo systemctl start ai-twin-backup.service"
else
  echo "Dry run only — nothing changed. Re-run: sudo $0 --apply"
fi
