# Multi-user SaaS

Implemented in `backend/saas.py`, routed under `/v1/saas/*`:

- Passwordless email OTP (hashed codes, 10-min expiry, 5 attempts),
  hashed session tokens (7-day expiry, revocation on logout/delete).
  OTP mail goes through the real Resend API (`EmailSender` in
  `backend/saas.py`) when `RESEND_API_KEY` + verified
  `RESEND_FROM_EMAIL` are set in the host env; blank either = no
  send, fail-closed, codes never logged. `/health` reports
  `email_configured` (boolean only).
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

Platform layer (`backend/platform.py`): OIDC hooks (PKCE/state/nonce,
fail-closed without live IdP exchanger), per-tenant provider keys
AES-256-GCM encrypted (env master key, rotation, masked), invitation
pilot waitlist/invite codes, provider cost reconciliation vs
₹5.60/min model. Packs: POSTGRES-DEPLOYMENT, OIDC-SETUP,
RESEND-RAZORPAY-SETUP, LEGAL-DPDP + legal/, INVITATION-PILOT,
OPS-TIMERS-INSTALL, LOAD-TESTING, COST-RECONCILIATION.
Load gate passes (default + 32 tenants x100 ops, 16 workers).

Remaining for public launch: verified Resend sending domain +
Razorpay keys + OIDC IdP
through payment gate, Postgres deployment on server, legal approval,
invitation pilot execution, Meet validation, clone final step.
