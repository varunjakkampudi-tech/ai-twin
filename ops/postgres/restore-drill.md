# Postgres restore drill — AI Twin

A backup that has never been restored is a hope, not a backup. Run this
drill **before** the invitation pilot takes real data, then monthly, and
record the evidence each time. The drill never touches the production
database: it restores into a `*_drill` database and drops it afterwards.

Companion files: `ops/postgres/docker-compose.yml`, `backup.sh`,
`restore.sh`, `docs/POSTGRES-DEPLOYMENT.md`. Both scripts are dry-run by
default; the drill uses `--apply` only against the drill target.

## Drill steps

Prerequisites: Postgres container healthy, `ops/postgres/.env` filled in
(real password, mode 0600), shell on the host.

```bash
cd /path/to/ai-twin
docker compose -f ops/postgres/docker-compose.yml ps   # healthy

# 1. Fresh backup (dry run first, read the plan, then apply).
ops/postgres/backup.sh
ops/postgres/backup.sh --apply
ls -lt /var/backups/ai-twin-postgres/ | head   # newest .dump + .sha256

# 2. Restore the newest archive into a drill database (dry run first).
ARCHIVE=/var/backups/ai-twin-postgres/<newest>.dump
ops/postgres/restore.sh --file "$ARCHIVE" --target-db ai_twin_drill
ops/postgres/restore.sh --file "$ARCHIVE" --target-db ai_twin_drill \
  --apply --confirm RESTORE-ai_twin_drill
```

The restore script verifies the `.sha256` sidecar and lists the archive
before restoring, and refuses production targets without an explicit
`--allow-production-target` flag — the drill must never need that flag.
If it asks for it, stop: something is misconfigured.

## Verification (all must pass)

Run against the drill database and compare with production counts taken
at backup time (small drift is expected if production kept writing
after the dump; table set and orders of magnitude must match):

```bash
docker compose -f ops/postgres/docker-compose.yml exec postgres \
  psql -U ai_twin_app -d ai_twin_drill -c '\dt'
docker compose -f ops/postgres/docker-compose.yml exec postgres \
  psql -U ai_twin_app -d ai_twin_drill -c \
  "SELECT 'users' t, count(*) FROM users
   UNION ALL SELECT 'workspaces', count(*) FROM workspaces
   UNION ALL SELECT 'memberships', count(*) FROM memberships
   UNION ALL SELECT 'usage_events', count(*) FROM usage_events
   UNION ALL SELECT 'subscriptions', count(*) FROM subscriptions
   UNION ALL SELECT 'schema_migrations', count(*) FROM schema_migrations;"
```

- [ ] All SaaS tables present (`users`, `otp_codes`, `auth_tokens`,
      `workspaces`, `memberships`, `invites`, `tenant_config`,
      `usage_events`, `subscriptions`, `billing_events`,
      `privacy_settings`, `schema_migrations`).
- [ ] Row counts plausible vs production at backup time; no table that
      should have data is empty.
- [ ] `schema_migrations` max version equals the deployed migration.
- [ ] Spot-check one workspace end-to-end (owner membership + plan).
- [ ] No secrets in drill output pasted anywhere (counts only, no rows
      containing emails/tokens in tickets or chat).

## Cleanup

```bash
docker compose -f ops/postgres/docker-compose.yml exec postgres \
  dropdb -U ai_twin_app ai_twin_drill
```

Keep the archive used for the drill until the next successful drill;
pruning is `backup.sh`'s job (`AI_TWIN_PG_BACKUP_KEEP`, default 14).

## Production restore (real incident only)

1. Stop the backend writes first (maintenance mode / stop service).
2. Take a fresh backup of the current (broken) state before overwriting
   anything — it may be the only copy of newer data.
3. Restore with the production guard explicitly overridden:
   `ops/postgres/restore.sh --file <archive> --target-db ai_twin --apply --confirm RESTORE-ai_twin --allow-production-target`
4. Run the verification queries against `ai_twin`, then the app smoke
   tests, then reopen writes.
5. Write the incident note: cause, archive used, data-loss window
   (backup time → incident time), follow-ups.

## Evidence log

Append one row per drill. "Pass" means every verification box above.

| Date (UTC) | Operator | Archive | Result | Notes |
|---|---|---|---|---|
| _pending first drill_ | | | | Run before pilot data lands |
