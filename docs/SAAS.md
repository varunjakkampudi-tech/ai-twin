# Multi-user SaaS

Implemented in `backend/saas.py`, routed under `/v1/saas/*`:

- Passwordless email OTP (hashed codes, 10-min expiry, 5 attempts),
  hashed session tokens (7-day expiry, revocation on logout/delete).
  Resend is an interface (`EmailSender`); no live key = no send,
  fail-closed, codes never logged.
- Workspaces/teams with owner/admin/operator/member RBAC, email
  invites (hashed, 7-day expiry, account-bound acceptance),
  tenant isolation on every workspace route.
- Persistence: SQLite file (`backend-data/saas.sqlite3`, chmod 600)
  with versioned migrations; schema is Postgres-ready
  (`POSTGRES_DDL`, same tables) — production move = DSN + driver,
  no model change.
- Per-tenant agent dispatch: tenant config, knowledge scope
  `workspace:<id>`, plan + remaining minutes, dispatch allowed flag.
- Usage metering: idempotent minute events, plan cap enforced
  (402 when exhausted). Plans: Trial 10, Starter ₹3,499/250,
  Pro ₹9,999/750, Team ₹24,999/2,000 minutes.
- Billing hooks: Razorpay + Stripe provider interfaces, signed
  webhook verification (HMAC), idempotent activation. No live keys
  configured = checkout returns 503, nothing charged.
- Admin analytics per workspace, privacy settings (training
  opt-out default), account export, account deletion (token
  revocation + membership removal + email anonymisation).
- Onboarding UI: `#/account` route (email code sign-in, plans).

Remaining for public launch: live Resend/Razorpay keys through the
payment gate, Postgres deployment + backups, OIDC/social login,
per-tenant provider keys, load/concurrency testing, legal/DPDP
review, invitation-only pilot before public registration.
