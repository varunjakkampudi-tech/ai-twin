# Resend + Razorpay live-key setup pack — AI Twin

Status: **setup pack only. No account is created, no key is issued, no
payment is taken, and no secret value appears here.** This document is
the checklist to follow when live keys are approved — test mode first,
always.

## Where we are today (verified in code)

- `backend/saas.py`: `EmailSender` makes the real Resend API call
  (`POST https://api.resend.com/emails`) when `RESEND_API_KEY` and a
  verified `RESEND_FROM_EMAIL` are set in the host env; with either
  blank nothing is sent and OTP sign-in fails closed. Codes are
  hashed, expire in 10 minutes, allow 5 attempts, and are never
  logged. `/health` exposes only `email_configured: true/false`.
- Razorpay (and Stripe) are billing provider interfaces with signed
  webhook verification (HMAC) and idempotent activation. With no live
  keys, checkout returns 503 and nothing is charged.
- Plans in code (`PLANS` in `backend/saas.py`): Trial ₹0/10 min,
  Starter ₹3,499/250 min, Pro ₹9,999/750 min, Team ₹24,999/2,000 min.
  Pricing rationale: `docs/BUDGET-PRICING.md`. Prices are INR, ex-GST
  for B2B; GST handling follows company/GST readiness.
- `docs/SAAS.md` lists live Resend/Razorpay keys (through the payment
  gate) as remaining for public launch. The invitation pilot
  (`docs/INVITATION-PILOT.md`) can run on test mode / no-charge first.

## Payment gate (non-negotiable)

Every payment/subscription step — including enabling live billing,
upgrading a provider plan, or paying for a domain/host to support it —
needs **both Muse approval and ChatGPT approval** before paying, in
**INR** where available, on official/authorised sites only. If either
says no/hold, do not pay. Creating free test-mode accounts and using
test keys is not a payment; switching Razorpay to live mode and taking
the first real rupee is a launch decision for the owner, after:

- [ ] Company/GST readiness confirmed (invoicing, GST on invoices,
      refund process) — prep-only until the owner confirms structure.
- [ ] Terms, privacy policy, refund/cancellation wording owner-approved
      (`docs/LEGAL-DPDP.md`, `docs/legal/terms.md`).
- [ ] Test-mode end-to-end pass (checklist below) with evidence.
- [ ] Two-approval payment gate recorded for the live switch.

## Resend setup (transactional email: OTP, invites)

Account hygiene first: AI Twin gets its **own** Resend login/API keys,
separate from sibling products — never reuse another product's key or
sending domain. (Account-map rule: separate logins are never confused
or overwritten.)

1. Create the Resend account for AI Twin; enable MFA; save the login in
   Google Password Manager.
2. Add the sending domain (standalone-brand domain decision applies —
   do not send from a parent-brand domain until the owner re-adds AI
   Twin under it). Publish the DNS records Resend shows: SPF, DKIM,
   and DMARC (start `p=none` with reporting, tighten in stages).
3. Wait for domain verification; send test mail to Gmail + Outlook
   inboxes and check spam placement + authentication results.
4. Create a **sending-only** API key scoped to that domain. It goes
   straight into the host secret store/env (mode 0600) — never repo,
   chat, screenshots, or docs.
5. Sender identity: a monitored mailbox on the same domain (OTP and
   invite mail must not come from a no-reply black hole; replies need a
   human path). Plain, honest subject lines; OTP mail contains the
   code, expiry, and "ignore if you did not request this" — no
   marketing content in transactional mail.
6. `EmailSender` is wired to Resend (2026-12-28): 10s timeout,
   failures return `email_sent: false`, codes never logged. Still
   add per-email/IP OTP rate limits before public pilot.
7. Monitor: bounces/complaints in Resend, DMARC reports weekly during
   pilot. A complaint spike means stop and investigate, not resend.

Environment placeholders (host-only):

```text
RESEND_API_KEY=
RESEND_FROM_EMAIL=
RESEND_FROM_NAME=AI Twin
```

Blank key = no send, fail-closed (current behaviour). Rotation: create
new key → update host env → restart → test OTP → delete old key.

## Razorpay setup (INR billing: subscriptions + top-ups)

Razorpay is the primary India rail (UPI, cards, netbanking; INR
settlement). Stripe stays an interface only unless international
billing is approved later.

### Test mode first (no KYC, no real money)

1. Create the Razorpay account; stay in **Test Mode**. Save the login
   in Google Password Manager; enable MFA.
2. Generate **test** Key Id / Key Secret. Host env only (below).
3. Create plans in test mode matching `PLANS` (Starter ₹3,499,
   Pro ₹9,999, Team ₹24,999; monthly; minutes expire monthly — the
   minute rules live in our metering, not Razorpay). Amounts are in
   paise in API calls; double-check every amount against
   `docs/BUDGET-PRICING.md` before creating anything.
4. Configure the webhook (test mode) to the staging HTTPS endpoint,
   e.g. `https://<staging-domain>/v1/saas/billing/webhook/razorpay`
   (confirm the exact route in `backend/saas.py` at wiring time).
   Subscribe only to events we handle: subscription
   activated/charged/halted/cancelled, payment captured/failed,
   refund processed. Set a dedicated webhook secret (host env only).
5. Webhook rules already in code and to preserve at wiring time:
   verify `x-razorpay-signature` HMAC over the **raw body** before
   parsing, idempotency key per event (replays change nothing),
   state machine `active/past_due/cancelled`, grace minutes = 0
   (no free COGS), refunds pro-rata on unused minutes only.
6. Checkout is hosted by Razorpay; we never collect or store card/UPI
   credentials. The browser receives only the public Key Id and order/
   subscription id; the Key Secret never leaves the server.
7. Test with Razorpay test instruments: successful UPI/card, failed
   payment, subscription charge + halt, cancellation, refund, webhook
   replay (same event twice → one activation), bad signature → 401.
8. Reconcile: every test billing event matches a `billing_events` row
   and plan activation; usage metering unchanged by billing retries.

### Live mode (only after the payment gate above)

1. Complete Razorpay KYC/activation with the registered business
   details (company + GST as applicable, bank account in the business
   name). This is an owner/legal step; never use personal documents
   for a business account or vice versa without advice.
2. Recreate plans in live mode; generate **live** keys; set the live
   webhook URL + a fresh live webhook secret. Test keys and live keys
   are never mixed in one environment.
3. First live transaction: smallest plan, owner-controlled account,
   full path (checkout → webhook → activation → invoice → refund)
   verified before any customer is charged.
4. Invoices: GST-compliant invoice per charge (GSTIN, SAC, tax split)
   from the billing system of record; reconcile Razorpay settlements
   against `billing_events` weekly (`docs/COST-RECONCILIATION.md`).
5. Dunning: failed charge → `past_due`, minutes stop at period end,
   clear email to workspace owner, no silent retries beyond
   Razorpay's schedule, cancellation is self-serve and immediate.
6. Refund/cancellation policy published and matching behaviour
   (`docs/legal/terms.md` placeholders filled and owner-approved).

Environment placeholders (host-only):

```text
RAZORPAY_KEY_ID=
RAZORPAY_KEY_SECRET=
RAZORPAY_WEBHOOK_SECRET=
RAZORPAY_MODE=test
```

Blank keys = checkout 503, nothing charged (current behaviour).
`RAZORPAY_MODE` must match the key type; a live key in staging (or a
test key in production) is a stop-and-fix incident.

## Security rules for both providers

- Keys live only in the host secret store/env (0600). Never in repo,
  docs, chat, tickets, screenshots, or client-side code (Razorpay Key
  Id is the sole public exception, by design).
- Least privilege: Resend sending-only key; Razorpay keys per
  environment; webhook secrets unique per environment.
- Rotate on any suspicion of exposure, and when a person with access
  leaves. Rotation is create → deploy → verify → delete old.
- Provider dashboards are billing truth; our ledger reconciles to them
  (`docs/COST-RECONCILIATION.md`), never the reverse.
- No provider plan upgrade/top-up/subscription without the
  two-approval payment gate, INR first.
