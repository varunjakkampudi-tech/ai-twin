# AI Twin — Multi-User Product Readiness

Prepared 2026-12-28. Read-only audit of `backend/`, `agent/`, studio
(`index.html`, `assets/`) plus the target design. **No live payment, no new
spend, nothing deployed by this document.** Pricing numbers:
`docs/BUDGET-PRICING.md`. Brand rule unchanged: AI Twin stays standalone
(not shown under Viswatra) until the owner adds it back.

## 1. Audit verdict

**Single-operator pilot: strong. Public multi-tenant SaaS: not ready.**
The backend already has a real tenant-isolation slice; the agent and the
studio are still single-user by construction. Honest readiness for
"all users, not local": **~35%** (isolation primitives and consent/cost
gates exist; identity, billing, per-tenant agent dispatch and production
hosting do not).

## 2. What already isolates tenants (verified in code)

Backend (`backend/app.py`, stdlib HTTP, AES-256-GCM file store):

- Static bearer token → owner map from env; `hmac.compare_digest` against
  every token, no early exit; fail-closed (no tokens → 503 / refuse start;
  no encryption key → nothing written; no LiveKit keys → no session).
- Every record owner-scoped; storage path `sha256(owner_id)`; cross-owner
  ids return 404 (no enumeration oracle); AAD binds ciphertext to
  `owner:kind:id` so transplanted records do not decrypt; files 0600,
  dirs 0700, atomic writes.
- Consent gate: no session and no LiveKit token without active, unexpired,
  owner-scoped consent covering `meeting`+`notes`; disclosure starts
  unconfirmed and flips only on a playback-confirmed event.
- LiveKit participant tokens minted server-side only, room-scoped,
  short TTL (600s default, 3600s cap), disclosure in metadata; API secret
  never reaches the browser.
- Request hygiene: framing validated before body read (64 KiB cap, no
  chunked), socket timeouts, per-owner rate limit (120/min, in-process),
  exact-origin CORS allowlist, `no-store`/`nosniff`, structured logs with
  route templates only (no tokens/bodies/ids), owner export, cascading
  session delete, retention cleanup endpoint.

Agent (`agent/src/`): disclosure/guardrail prompt layer, hard
session/monthly cost caps with atomic minute reservations and
checkpointing (`cost.py`), Cartesia credit metering (`credits.py`),
language routing, notes/requirement capture.

Studio: consent-first onboarding, disclosure everywhere, backend URL/token
in `sessionStorage` only (never localStorage/export), local-preview banner
when not connected.

## 3. Gaps that block multi-user (in dependency order)

| # | Gap | Evidence | Fix |
|---|---|---|---|
| 1 | **No user identity.** Static env bearer tokens are operator credentials, not accounts: no signup, login, password/OTP, rotation, revocation, MFA, or session management. Token leak = full owner access until env change + restart | `backend/README.md` gap 1 | Email OTP (Resend pattern used by sibling products) or OIDC; short-lived access token + rotating refresh; per-user revocation; workspace/tenant entity separate from user (owner/admin/member roles) |
| 2 | **Agent is single-tenant.** One env config = one face, one voice, one knowledge base, one global cost ledger, session files in one directory. No tenant id flows from backend session → LiveKit room → agent job | `agent/src/config.py`, `pipeline.py`, `cost.py` (global ledger), `agent/sessions/` | Agent dispatch metadata carries `tenant_id`, `twin_id`, `session_id`, plan limits; worker loads that twin's face/voice/knowledge/consent per job; per-tenant minute reservation against plan balance before providers start; tenant-scoped notes/events back to backend |
| 3 | **No billing/metering.** No plan, balance, usage ledger per tenant, invoice, or payment state anywhere | No billing code; cost ledger is a safety cap, not a meter | §5 design; usage events are the source of truth, provider dashboards reconciled daily |
| 4 | **Storage won't scale / no PITR.** Encrypted files on one host; list = scan+decrypt owner dir; one AES key for all owners in env | `backend/README.md` gaps 2–3 | Postgres (row-level tenant scoping enforced in queries + tests), object storage for media/exports, KMS/envelope encryption with per-tenant keys, automated backups + restore drill |
| 5 | **Studio data is browser-local by default.** Unencrypted localStorage; backend sync is manual button-press; no account, so no cross-device | `assets/app.js` store + Settings | Authenticated studio reads/writes backend as source of truth; localStorage only as cache; migrate/wipe legacy local data on first login |
| 6 | **Consent is owner-asserted.** No subject-facing capture/verification (likeness owner proving identity + recorded consent), no audit log of reads | `backend/README.md` gap 7 | Guided capture: ID/selfie match or recorded consent clip, scope/expiry, revoke → immediate session block + provider avatar/voice deletion workflow; append-only audit log |
| 7 | **Ops hardening.** Plain HTTP localhost by design; in-process rate limit only; manual retention; no WAF/IP throttle, alerting, pen test | `backend/README.md` gaps 4–5, 7 | §6 deploy plan; shared rate-limit store, scheduler for retention/billing jobs, alerting on cost/error/concurrency |
| 8 | **Concurrency is a provider-plan limit.** Simli Hobby = 2 concurrent, LiveKit Build = 5 agent sessions, Cartesia Pro = 3 concurrent TTS | `docs/BUDGET-PRICING.md` §4 | Per-tenant + global concurrency caps with queue/"twin busy" UX; upgrade plans by concurrency trigger, via payment gate |

## 4. Onboarding flow (target; consent-first, disclosure always)

1. **Account** — email OTP signup, workspace created, plan = Trial
   (15 min, 1 concurrent, stock avatar). Card verification or invite-only
   until abuse controls prove out.
2. **Consent & likeness** — identity check + recorded consent (scopes:
   meeting, notes; expiry; revocable). No custom face/voice upload before
   consent record + provider training opt-out confirmed (Simli/Cartesia).
   Stock avatar/voice path skips upload, never skips disclosure.
3. **Twin setup** — display name with AI label, role, languages
   (English/Telugu/Hindi), approved knowledge, forbidden topics,
   escalation contact. Guardrail defaults on; pricing/commitment topics
   always escalate to the human owner.
4. **Test meeting** — private LiveKit room with the owner: disclosure
   playback, latency check, interruption, human takeover drill, notes
   review. Twin cannot join a client meeting until test passes.
5. **Connect meetings** — calendar/link intake; join mode per meeting:
   desktop rig (supervised), own room link, or bot-join add-on
   (host-approved only, invite carries pre-disclosure).
6. **Go live + billing** — plan selection (§5), minute balance visible,
   80%/100% alerts, overage pre-authorisation or hard stop chosen by user.
7. **Ongoing** — notes/requirements inbox, consent renewal reminders,
   revoke/delete self-serve, export everything.

Studio hook shipped with this document: Settings now shows plan tiers and
records a local plan preference (no payment taken, billing not enabled);
onboarding shows the full step checklist. Both are UI hooks only until
auth + billing backend land.

## 5. Billing hooks design (no live payment yet)

- **Meter:** append-only `usage_events` (tenant, session, provider,
  meeting-minutes, spoken-chars, bot-minutes, timestamps). Session start
  reserves minutes against plan balance (reuse `cost.py` reservation
  pattern, per tenant); settle actuals at end; checkpoint during session
  so crashes cannot refund spent minutes.
- **Plans:** Trial/Starter/Pro/Team/Enterprise per BUDGET-PRICING §5;
  minutes expire monthly, bot-minutes metered separately, overage only if
  pre-authorised, else hard stop with in-meeting warning at 5 min left.
- **Payments (when approved):** Razorpay (INR, UPI/cards, GST invoicing)
  as primary for India B2B; subscriptions + one-time top-ups; webhook-
  driven state machine (`active/past_due/cancelled`), dunning with grace
  minutes = 0 (no free COGS), refunds pro-rata on unused minutes only.
  **Not enabled until:** company/GST readiness, two-approval payment gate,
  terms/privacy/refund pages owner-approved.
- **Hooks in code (to build):** `GET /v1/billing/plan`,
  `GET /v1/billing/usage`, `POST /v1/billing/checkout` (creates provider
  checkout, never handles card data), signed webhook receiver with
  idempotency keys, admin view of COGS vs revenue per tenant.
- **Abuse/cost safety:** trial caps, per-tenant concurrency, provider
  spend alerts, daily reconciliation of usage events vs provider
  dashboards, kill-switch per tenant and global.

## 6. Deploy plan for all users (not local, not the trial VM)

The Oracle trial VM (delete by 2027-01-18, best-3 isolated) must not host
this. Target: one small production stack in Mumbai region, isolated from
sibling products, free/cheap until paying customers justify steps —
every paid step through the payment gate.

1. **Static studio** on a static host/CDN with custom domain + HTTPS
   (domain decision pending standalone-brand rule; private preview until then).
2. **Backend API** (auth, tenants, billing, consent, sessions) behind TLS
   reverse proxy, Postgres + object storage, KMS-held keys, daily backups
   with tested restore, structured logs + alerting.
3. **Agent worker pool** self-hosted on VPS (removes LiveKit $0.01/min
   agent fee), dispatched per session with tenant metadata; LiveKit Cloud
   SFU initially (Mumbai/Asia region — verify project region, latency from
   India is a gate), self-host SFU only when volume maths wins.
4. **Providers:** Simli/Cartesia/Deepgram/Groq primary, OpenRouter +
   Aura fallbacks; Recall.ai only behind the bot add-on. Per-provider
   spend caps/alerts; keys in secret manager, never in browser/repo.
5. **Release discipline:** `develop` → `main` only, exact-head CI green,
   staging with provider sandbox/free tiers, rollback = previous image +
   DB migration reversibility, status page + incident runbook.
6. **Compliance before public launch:** DPDP-aligned privacy/consent,
   terms, refund policy, AI-disclosure policy, data-retention schedule,
   pen test, provider DPA/training opt-outs verified per vendor.

## 7. Readiness scorecard

| Area | % | Basis |
|---|---|---|
| Tenant isolation primitives | 70 | Owner scoping, encryption, consent gate, token minting done; no identity/roles |
| Identity & accounts | 5 | Static tokens only |
| Per-tenant agent | 20 | Pipeline works single-tenant; dispatch/config/ledger not tenant-aware |
| Onboarding UX | 55 | Consent flow + checklist live; no account/likeness verification/test-meeting gate |
| Billing & metering | 15 | Cost caps + credit meter exist; no plan/balance/payment |
| Production hosting/ops | 20 | Local/preview only; plan written, nothing deployed |
| **Overall multi-user readiness** | **~35** | Pilot-ready for one operator; ~2–4 weeks focused work for auth+DB (backend estimate) plus agent tenancy and billing before public launch |
