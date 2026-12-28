# Runbooks (audit loop 2026-12-28)

## Error rate >= 0.5%
1. Admin `#/admin` → metrics/errors; lookup by user/workspace id.
2. `GET /v1/saas/admin/alerts` — critical at >=0.5% (min 20 req).
3. Rollback recommended at >=5%: `ops/rollback.sh --dry-run`, owner
   approval, then `--execute`; verify health + error rate.

## Billing reconciliation
`GET /v1/saas/admin/reconciliation` (admin only): billing_events vs
orders by durable idempotency key; missing/orphan/unbalanced must be
zero before paid launch. Webhook replay returns the same order.

## Privacy deletion / retention
Account delete clears/anonymises users, workspaces, usage, billing,
tickets, analytics, api/error telemetry, cookie consents, invites,
OTP, auth tokens; orders retained anonymised for tax law.
`POST /v1/saas/admin/retention-purge {days}` purges telemetry/OTP
past retention; audit + billing retained.

## Dependency / SBOM / secret gates (CI, required)
pip-audit (scoped ignore CVE-2026-137940 expires 2027-01-31,
`qa/dependency-gate.py` fails after), `npm audit --audit-level=high`,
SBOM incl. npm transitive (`scripts/generate_sbom.py --check`),
secret scan tracked + `--history`.

## Providers
`backend/providers.py` registry: configured = env present, health
`unknown` until live smoke — never faked. No spend without payment gate.

## A11y
Static gate `qa/static-a11y.py` (45 checks: skip link, landmarks,
labels, focus-visible, reduced-motion, contrast AA). Real NVDA/
VoiceOver + axe in browser remain pre-launch manual gates.

## Module split (incremental, no rewrite)
New `backend/observability.py`, `backend/providers.py`; large
`app.py`/`app.js` split continues route-by-route preserving tests.

## SLO and error budget
- Availability target 99.9% monthly; API error rate <0.5% (5xx + unexpected), p95 ordinary API <300 ms, AI first-audio p50 <1 s / p95 <2 s.
- Burn alert: error rate >=0.5% over 1h = page owner; >=5% = rollback candidate to known-good SHA (ops/rollback.sh, owner approval).
- Verify deployed SHA: GET /health deploy_sha must equal the merged main SHA; mismatch = failed deploy, do not announce.
- Outbox DLQ: admin GET /v1/saas/admin/outbox; fix cause, then POST .../outbox/{id}/retry. Never purge dead letters automatically.
- Refund failure: admin refund action fail (with reason) then retry; reconcile via /admin/reconciliation (refund_failed/refund_orphan must be empty before close).
- Booking slot stuck: expired holds auto-release on list/create and retention purge; check duplicate active booking before manual DB edits (none without owner approval).
- SQLite backup: ops/backup.py snapshots via SQLite backup API + integrity_check; restore drill quarterly to a scratch dir.
