# Ops timers install — AI Twin

Status: **operator guide for existing code. Nothing is installed by
this document.** The timers, scripts, and installer already exist in
`ops/`; this page is the accurate install/verify/uninstall reference.
Background and per-job behaviour: `docs/OPS-AUTOMATION.md`.

## What exists (verified in repo)

| Timer | Service runs | Schedule |
|---|---|---|
| `ai-twin-backup.timer` | `ops/backup.py create --json`, then `verify --json` | Daily 02:30 UTC, `Persistent=true`, randomised delay ≤10m |
| `ai-twin-retention.timer` | `ops/retention_cleanup.py --json` | Daily 03:15 UTC, `Persistent=true`, randomised delay ≤10m |
| `ai-twin-health.timer` | `ops/health_check.py --require-backup --json` | 5m after boot, then every 15m |
| `ai-twin-usage-alert.timer` | `ops/usage_alert.py --json` | 10m after boot, then hourly, randomised delay ≤5m |

- Unit files: `ops/systemd/ai-twin-{backup,retention,health,usage-alert}.{service,timer}`.
- Installer: `ops/install.sh` — **dry-run by default**, `--apply` as
  root to change anything.
- Config template: `ops/ops.env.example` → installed as
  `/etc/ai-twin/ops.env` (0600) only if absent; never overwritten.
- Services run as the dedicated `ai-twin` system user (no login shell),
  sandboxed (`ProtectSystem=strict`, `ProtectHome=true`,
  `NoNewPrivileges=true`, `PrivateTmp=true`, explicit
  `ReadWritePaths`/`ReadOnlyPaths`), with
  `EnvironmentFile=/etc/ai-twin/ops.env`.
- Health/usage services treat exit 1 (warn / threshold crossed) as
  success (`SuccessExitStatus=1`) so alerts do not mark units failed.
- No job calls a paid provider or spends anything. Network use is the
  local backend health probe plus the optional operator webhook.

Note: these timers cover the file-based agent/backend data (sessions,
backend-data, encrypted archives). Postgres backups
(`ops/postgres/backup.sh`) are **not** yet on a timer; add one when the
pilot host runs Postgres (`docs/POSTGRES-DEPLOYMENT.md`).

## Prerequisites

- Linux VM with systemd; repo checked out at `/opt/ai-twin` (or set
  `AI_TWIN_HOME=/path` — the installer rewrites unit paths to match;
  `AI_TWIN_USER` overrides the service user, default `ai-twin`).
- `agent/.venv` created from pinned requirements — the backup script
  needs its `cryptography` package; the installer warns if
  `$AI_TWIN_HOME/agent/.venv/bin/python` is missing.
- Backend running on `127.0.0.1:8787` if the health probe should pass
  (`OPS_HEALTH_URL` in ops.env).
- AI Twin isolated from sibling projects on any shared host; the Oracle
  trial VM is deleted by 2027-01-18, so copy backups off it before then.

## Install

```bash
cd /opt/ai-twin
ops/install.sh                  # dry run: prints every step, changes nothing
sudo ops/install.sh --apply     # create user/dirs/env, install units, enable timers
```

What `--apply` does, in order:

1. Creates the `ai-twin` system user if absent.
2. Creates directories: `$AI_TWIN_HOME/agent/sessions`,
   `$AI_TWIN_HOME/backend-data`, `/var/backups/ai-twin`,
   `/var/lib/ai-twin/ops` (all 0700, owned by `ai-twin`) and
   `/etc/ai-twin` (0750 root:`ai-twin`).
3. Installs `/etc/ai-twin/ops.env` from `ops/ops.env.example` (0600)
   **only if absent**; an existing operator-edited file is kept.
4. Installs the 8 unit files to `/etc/systemd/system/` (0644), rewriting
   `/opt/ai-twin` to `$AI_TWIN_HOME` when it differs.
5. `systemctl daemon-reload`, then `systemctl enable --now` on all
   four timers, and prints `systemctl list-timers 'ai-twin-*'`.

## Configure before trusting the timers

```bash
sudoedit /etc/ai-twin/ops.env
# Paths, OPS_RETENTION_DAYS (default 30), thresholds, webhook, health URL.
# If you change data paths, also update ReadWritePaths/ReadOnlyPaths in
# the installed units — the sandbox will otherwise block the job.

# Backup key: generate, install 0600, keep a copy OFF the VM
# (password manager) or backups are unrecoverable after VM loss.
python3 -c "import base64,secrets;print(base64.b64encode(secrets.token_bytes(32)).decode())" \
  | sudo install -m 0600 -o ai-twin -g ai-twin /dev/stdin /etc/ai-twin/backup.key
```

The backup key must differ from the notes/backend encryption keys.
Without a key (or `cryptography`) the backup job refuses — it never
writes plaintext.

## First runs and verification

```bash
sudo systemctl start ai-twin-backup.service      # create + verify archive
sudo systemctl start ai-twin-retention.service
sudo systemctl start ai-twin-health.service
sudo systemctl start ai-twin-usage-alert.service
systemctl list-timers 'ai-twin-*' --no-pager
systemctl status ai-twin-backup.timer --no-pager
journalctl -u ai-twin-backup.service -n 20 --no-pager
ls -lt /var/backups/ai-twin | head
```

- [ ] All four timers listed with a next-run time.
- [ ] First backup archive exists and its verify step passed.
- [ ] Health service exits 0 (or 1 with an understood warning recorded
      in `/var/lib/ai-twin/ops/alerts.jsonl`).
- [ ] Restore drill done once to a scratch dir
      (`ops/backup.py restore --target /tmp/ai-twin-restore --dry-run`,
      then for real to scratch, compare trees, delete scratch).
- [ ] Off-VM copy of backups + backup key confirmed.

Manual dry-runs on any machine (write/send nothing):

```bash
agent/.venv/bin/python ops/retention_cleanup.py --dry-run
agent/.venv/bin/python ops/backup.py create --dry-run
agent/.venv/bin/python ops/health_check.py --no-http --dry-run
agent/.venv/bin/python ops/usage_alert.py --dry-run
agent/.venv/bin/python -m unittest discover -s ops/tests -v
```

## Uninstall / pause

```bash
sudo systemctl disable --now ai-twin-backup.timer ai-twin-retention.timer \
  ai-twin-health.timer ai-twin-usage-alert.timer
sudo rm /etc/systemd/system/ai-twin-*.{service,timer}
sudo systemctl daemon-reload
```

Data, backups, and `/etc/ai-twin/` are deliberately left untouched.
Pausing one job: `sudo systemctl disable --now ai-twin-<job>.timer`
(re-enable with `enable --now`). Never pause backup + health together
without a written reason and a resume date.
