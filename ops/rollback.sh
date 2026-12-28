#!/usr/bin/env bash
# Rollback backend+agent to previous main SHA. Dry-run by default;
# --execute requires owner approval (audit loop runbook).
set -euo pipefail
MODE="${1:---dry-run}"
echo "rollback mode: $MODE (target: previous known-good main SHA)"
if [ "$MODE" != "--execute" ]; then
  echo "dry-run only: would redeploy previous SHA via ops/deploy-oracle.sh, restart services, health-check"
  exit 0
fi
echo "execute: redeploying previous SHA"
bash "$(dirname "$0")/deploy-oracle.sh"
curl -fsS http://127.0.0.1:18787/health
