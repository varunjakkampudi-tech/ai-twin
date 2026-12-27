# Ops automation — retention, backup, health, usage alerts

Scheduled operations for the AI Twin agent/backend on a Linux VM
(Oracle VM target). Everything lives in `ops/`; no agent, backend or
frontend code is touched. No job calls a paid provider or spends
anything: the only network calls are the local backend `/health`
probe and an optional operator-configured alert webhook.

| Job | Script | Schedule (systemd timer) | Exit codes |
|---|---|---|---|
| Retention cleanup | `ops/retention_cleanup.py` | Daily 03:15 UTC | 0 ok, 2 error |
| Encrypted backup + verify | `ops/backup.py` | Daily 02:30 UTC | 0 ok, 2 error |
| Health check | `ops/health_check.py` | Every 15 min | 0 ok, 1 warn, 2 critical |
| Usage / credit alert | `ops/usage_alert.py` | Hourly | 0 no new threshold, 1 crossed, 2 corrupt/config |

All scripts accept `--dry-run` (report only, write/send nothing) and
`--json`. Alerts are appended to `$OPS_STATE_DIR/alerts.jsonl` and,
if `OPS_ALERT_WEBHOOK_URL` is set (https only), POSTed as JSON
(`service/kind/severity/message/details/at` — never secrets or record
contents).

## What each job does

- **Retention** deletes expired session-note files (`*.json`/`*.md`/
  `*.enc`, never `usage-ledger.json`/`consent.json`) and expired
  backend records (`*.json.enc` by envelope `created_at`, all owners
  and kinds, mirroring the backend cleanup endpoint). Records that
  cannot be dated and symlinks are never deleted. Window:
  `OPS_RETENTION_DAYS` (default 30, 1–365).
- **Backup** archives the sessions dir (encrypted notes, ledger,
  consent store) and backend data dir, excluding `.env*`, key files,
  virtualenvs and symlinks, then encrypts the whole archive with
  AES-256-GCM. Key from `OPS_BACKUP_KEY_FILE` (preferred) or
  `OPS_BACKUP_KEY`, base64 32 bytes, **different from the notes/backend
  key**. No key or no `cryptography` package = refuse, never plaintext.
  Rotation keeps the newest `OPS_BACKUP_KEEP` archives (default 14);
  the timer verifies the newest archive decrypts after each run.
  `backup.py list|verify|restore --target DIR` covers recovery;
  restore refuses a non-empty target without `--force` and any member
  escaping the target. Pilot limit: archives over 512 MiB are refused.
- **Health** checks backend `GET /health`
  (`OPS_HEALTH_URL`, default `http://127.0.0.1:8787/health`), data
  dirs, usage-ledger parseability (corrupt = critical, cost caps fail
  closed), newest-backup age (`OPS_BACKUP_MAX_AGE_HOURS`, default 36)
  and free disk (warn < 15%, critical < 5%).
- **Usage alert** reads the local `usage-ledger.json` only: current
  month used + live reservations vs `MAX_MONTHLY_MINUTES` (default
  200), thresholds `OPS_USAGE_THRESHOLDS` (default 50/75/90/100%),
  each alerting once per month. Optional credit estimate via
  `OPS_CREDITS_USED_ESTIMATE` vs `OPS_CREDIT_BUDGET` (default
  100000) — an operator-updated number from the provider dashboard;
  nothing is fetched from any provider, and the dashboard stays the
  source of truth for billing.

## Configuration

Copy `ops/ops.env.example` to `/etc/ai-twin/ops.env` (mode 0600) and
edit. Defaults assume the repo at `/opt/ai-twin`, data in
`/opt/ai-twin/agent/sessions` + `/opt/ai-twin/backend-data`, backups
in `/var/backups/ai-twin`, state/alerts in `/var/lib/ai-twin/ops`.
If you change paths, also update `ReadWritePaths`/`ReadOnlyPaths` in
`ops/systemd/*.service` (units run sandboxed: `ProtectSystem=strict`,
`NoNewPrivileges`, dedicated `ai-twin` user).

Generate the backup key and keep a copy **off the VM** (password
manager), or backups are unrecoverable after VM loss:

```bash
python3 -c "import base64,secrets;print(base64.b64encode(secrets.token_bytes(32)).decode())" \
  | sudo install -m 0600 -o ai-twin -g ai-twin /dev/stdin /etc/ai-twin/backup.key
```

## Install on the Oracle VM

Prerequisites: repo checked out at `/opt/ai-twin` (or set
`AI_TWIN_HOME`), `agent/.venv` created with pinned requirements
(backup needs its `cryptography`), backend running on 127.0.0.1:8787
if the health probe should pass. AI Twin stays isolated from the
other projects on the shared trial VM, and the trial VM is deleted by
2027-01-18 — copy backups off the VM before then; a backup that only
exists on the trial VM is not a backup.

```bash
cd /opt/ai-twin
ops/install.sh                 # dry run: prints every step, changes nothing
sudo ops/install.sh --apply    # user, dirs, /etc/ai-twin/ops.env, units, timers
sudoedit /etc/ai-twin/ops.env  # paths, thresholds, webhook
# create /etc/ai-twin/backup.key as above, then first runs by hand:
sudo systemctl start ai-twin-backup.service
sudo systemctl start ai-twin-retention.service
sudo systemctl start ai-twin-health.service
systemctl list-timers 'ai-twin-*'
journalctl -u ai-twin-backup.service -n 20 --no-pager
```

`install.sh` never overwrites an existing `/etc/ai-twin/ops.env`.
Uninstall: `sudo systemctl disable --now ai-twin-*.timer` and remove
`/etc/systemd/system/ai-twin-*.{service,timer}`; data, backups and
`/etc/ai-twin/` are left untouched.

## Manual / dry-run use (any machine)

```bash
agent/.venv/bin/python ops/retention_cleanup.py --dry-run
agent/.venv/bin/python ops/backup.py create --dry-run
agent/.venv/bin/python ops/health_check.py --no-http --dry-run
agent/.venv/bin/python ops/usage_alert.py --dry-run
agent/.venv/bin/python ops/backup.py verify          # newest archive
agent/.venv/bin/python ops/backup.py restore --target /tmp/ai-twin-restore --dry-run
```

Restore drill (do this once before trusting the timer): create a
backup, restore to a scratch dir, confirm the sessions/backend-data
trees match, delete the scratch dir.

## Tests

```bash
agent/.venv/bin/python -m unittest discover -s ops/tests -v
```

Offline only (loopback HTTP server started by the test itself);
backup tests skip if `cryptography` is unavailable. Covers retention
dry-run/real delete + retained stores + undatable records, backup
roundtrip/rotation/no-key refusal/wrong key/secret exclusion, health
ok/corrupt-ledger/unreachable backend, usage thresholds/dedupe/
credits estimate/corrupt ledger, and unit-file wiring.

## Honest limits

- Single-host file backup; no off-site copy is automated — sync
  `/var/backups/ai-twin` off the VM (or copy manually) and keep the
  backup key separately.
- Credit alerting is only as fresh as the operator estimate; minutes
  alerting is exact from the local ledger.
- Webhook alerting is fire-and-forget (recorded locally first);
  there is no paging/escalation integration.
- Timers assume the backend/agent data dirs above; if the backend
  moves to a database, backup/retention must be revisited.
