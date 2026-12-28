# Postgres deployment — AI Twin

Status: **deployment pack only. Nothing is deployed by this document, no
spend is authorised, and no secret values appear here.** It prepares the
move from the current SQLite SaaS store to Postgres for the
invitation-only pilot (`docs/INVITATION-PILOT.md`) and small production.

## Where we are today (verified in code)

- `backend/saas.py` persists the multi-user SaaS layer (users, OTP codes,
  auth tokens, workspaces, memberships, invites, tenant config, usage
  events, subscriptions, billing events, privacy settings) in **SQLite**
  (`backend-data/saas.sqlite3`, mode 0600) with versioned migrations.
- The versioned migration runner and psycopg adapter now live in
  `backend/saas.py` and `backend/postgres.py`. CI exercises an isolated
  PostgreSQL service; no production cutover is implied.
- Workspace routes can run under a dedicated non-login, non-bypass role
  with forced RLS. Authentication, global booking allocation, billing
  webhooks and admin/global workflows deliberately use the service role.
  The role setup must be verified before production.
- The agent/backend file stores (encrypted notes, consent, cost ledger)
  are separate from the SaaS database and are covered by the existing
  encrypted backup in `ops/backup.py` / `docs/OPS-AUTOMATION.md`. Moving
  the SaaS store to Postgres does not remove that backup duty.

## Target shape (pilot / small production)

One Postgres container on the same host as the backend, reachable only
from localhost, with a named volume, healthcheck, and scripted
backup/restore with a rehearsed drill:

| Piece | File |
|---|---|
| Compose service (localhost bind, volume, healthcheck) | `ops/postgres/docker-compose.yml` |
| Placeholder env template | `ops/postgres/.env.example` |
| Backup (dry-run by default) | `ops/postgres/backup.sh` |
| Restore (dry-run by default, guarded) | `ops/postgres/restore.sh` |
| Restore drill checklist | `ops/postgres/restore-drill.md` |

Host choice stays governed by `docs/MULTIUSER-PRODUCT.md` §6: a small
production stack in the Mumbai region, isolated from sibling products.
The Oracle trial VM (delete by 2027-01-18, best-3 isolated) must not
become the multi-user production host. Any paid host step goes through
the two-approval payment gate (Muse + ChatGPT, INR where available).

## First-time setup (operator, on the host)

Prerequisites: Docker with the Compose plugin, repo checked out, and a
password generated with a CSPRNG and stored in the password manager /
secret store — never in chat, docs, or the repo.

```bash
cd /path/to/ai-twin
cp ops/postgres/.env.example ops/postgres/.env
chmod 600 ops/postgres/.env
# Edit ops/postgres/.env: set POSTGRES_PASSWORD to the generated value.
# POSTGRES_DB / POSTGRES_USER defaults (ai_twin / ai_twin_app) are fine
# for the pilot; they only take effect on first init of an empty volume.

docker compose -f ops/postgres/docker-compose.yml up -d
docker compose -f ops/postgres/docker-compose.yml ps   # wait for "healthy"
```

Verify from the host (password prompt; do not put the password on the
command line where it lands in shell history / process lists):

```bash
docker compose -f ops/postgres/docker-compose.yml exec postgres \
  psql -U ai_twin_app -d ai_twin -c 'select version();'
```

Rules that are not optional:

- **Localhost bind only.** `docker-compose.yml` publishes
  `127.0.0.1:${POSTGRES_PORT:-5432}:5432`. The backend connects over
  loopback; Postgres is never internet-facing. If a future topology
  needs remote access, that is a new design: TLS (`sslmode=verify-full`),
  firewall allowlist, SCRAM password auth, and a written reason first.
- **No default password.** Compose fails fast if `POSTGRES_PASSWORD` is
  unset. The placeholder in `.env.example` must be replaced; the
  backup/restore scripts refuse to run against the placeholder value.
- **`.env` is host-only.** Mode 0600, owned by the operator/service
  user, excluded by `.gitignore` (`.env*`, with only `.env.example`
  files excepted). Rotate the password by changing it in Postgres
  (`ALTER ROLE`) and in `.env` together, then restart the backend.
- **Volume is data.** `ai_twin_pgdata` survives `docker compose down`.
  `down -v` / `docker volume rm` destroy the database — never run them
  against production without a verified, off-host backup.

## Application connection and tenant role setup

The backend should read a single DSN from its environment/secret store,
for example (placeholder, host-only):

```text
DATABASE_URL=postgresql://ai_twin_app:<password>@127.0.0.1:5432/ai_twin
```

- The service login must be non-superuser, own the application schema
  objects and explicitly have BYPASSRLS for global operations. Grant it
  membership in a separate NOLOGIN NOSUPERUSER NOBYPASSRLS tenant role.
  Grant the tenant role schema usage and only the necessary DML grants
  (including default privileges on new tables). Set
  `AI_TWIN_PG_TENANT_ROLE=ai_twin_tenant` and
  `AI_TWIN_REQUIRE_POSTGRES=1` in the service environment. Startup rejects
  missing or unsafe tenant-role configuration. Do not point production
  at an untested DSN; verify tenant reads, writes, scope cleanup, booking
  conflict checks, and migrations in an isolated drill database first.
- Set a small connection pool (the compose file caps
  `max_connections=50`); the pilot does not need more.
- Migrations: apply `POSTGRES_DDL`-equivalent migrations in version
  order, record them in `schema_migrations` (already in the schema),
  and make every migration reversible or paired with a restore point
  (backup taken immediately before applying).
- SQLite → Postgres data move (one-off, rehearsed on a drill database
  first): freeze writes, dump SQLite tables, load into Postgres with
  row-count + checksum verification per table, run the SaaS test suite
  against Postgres, then cut over. Keep the SQLite file read-only as
  the rollback artifact until the pilot proves Postgres.

## Backup and restore

```bash
ops/postgres/backup.sh              # dry run: prints plan, writes nothing
ops/postgres/backup.sh --apply      # pg_dump (custom format) + sha256 + prune
ops/postgres/restore.sh --file <archive> --target-db ai_twin_drill
                                    # dry run by default
ops/postgres/restore.sh --file <archive> --target-db ai_twin_drill \
  --apply --confirm RESTORE-ai_twin_drill
```

- Backups are `pg_dump -Fc` archives with a `.sha256` sidecar, written
  mode 0600 into `AI_TWIN_PG_BACKUP_DIR` (default
  `/var/backups/ai-twin-postgres`, outside the repo). The script
  verifies the archive lists cleanly (`pg_restore --list`) before
  pruning older archives to `AI_TWIN_PG_BACKUP_KEEP` (default 14).
- **Copy archives off the host** (object storage / another machine) and
  keep the password/keys separately. A backup that only exists on the
  production disk is not a backup.
- Restore is guarded: dry-run by default, explicit `--apply`, a typed
  `--confirm RESTORE-<target-db>`, checksum verification when the
  sidecar exists, and refusal to restore over the production database
  name unless `--allow-production-target` is also given (still requires
  the typed confirmation). Drill targets must end in `_drill` or
  `_restore` unless that flag is used. See `ops/postgres/restore-drill.md`.
- Schedule: once the pilot host exists, run `backup.sh --apply` daily
  from cron/systemd alongside the existing ops timers
  (`docs/OPS-TIMERS-INSTALL.md`). Until then it is a manual operator step.
- Point-in-time recovery (WAL archiving) is **not** in this pack. Daily
  logical dumps are the pilot standard; revisit PITR when paying
  customers make a day of data loss unacceptable.

## Upgrade / rollback

- Pin the major version (`postgres:17-alpine`). Minor updates: take a
  backup, `docker compose pull`, `up -d`, check health + app smoke.
- Major version upgrade: dump with the old version, initialise a new
  volume with the new image, restore, verify, cut over. Never point a
  new major version at an old data directory.
- Rollback of the app must not require a database downgrade: keep
  migrations backward-compatible for one release (expand → migrate →
  contract).

## Hardening backlog (before public registration)

- [ ] Verify exact-head PostgreSQL integration CI and repeat on the intended deployment role configuration.
- [ ] Verify RLS role provisioning, application routing and cross-tenant isolation on the intended deployment.
- [ ] Separate roles: app (DML only), migrator (DDL), backup (read-only
      dump role), no superuser in any service env.
- [ ] TLS if Postgres ever leaves loopback; SCRAM-SHA-256 verified.
- [ ] Off-host backup copy automated + restore drill on a calendar
      (monthly), evidence recorded (see restore-drill.md).
- [ ] Disk/connection/backup-age alerting wired into the health job.
- [ ] PITR decision recorded once revenue justifies it.
