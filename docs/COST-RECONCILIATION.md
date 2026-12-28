# Cost reconciliation — AI Twin

Status: **process document. No provider dashboard is read, no spend is
authorised, and no secret appears here.** Purpose: every rupee of
provider cost is explained by metered usage, and every plan minute
sold is backed by a billing event — checked on a schedule, not when a
surprise bill arrives.

## Sources of truth (in order)

1. **Provider dashboards/invoices** — billing truth for what we owe
   (Simli, Cartesia, Deepgram, Groq/OpenRouter, LiveKit, hosting,
   Resend, Razorpay settlements).
2. **Our usage ledger** — `usage_events` (per workspace, idempotent
   minute events) plus the agent cost ledger (`agent/src/cost.py`
   reservations/checkpoints) and Cartesia credit meter
   (`agent/src/credits.py`). This is what we *believe* happened.
3. **Planning model** — `docs/BUDGET-PRICING.md`: ₹5.60/meeting-minute
   desktop COGS (₹8.90 with bot-join), FX ₹95/$, ×1.215 foreign-billing
   uplift, 40% talk ratio, ×1.15 wastage. The model predicts;
   reconciliation explains the gap between model and dashboard.

Reconciliation never edits provider truth to match our ledger. Gaps are
investigated until they are explained as timing, rounding, wastage, or
a bug to fix.

## What is reconciled

| Stream | Our record | Provider record | Cadence |
|---|---|---|---|
| Avatar minutes | Session minutes per workspace | Simli session minutes | Daily (pilot), weekly after |
| TTS credits/chars | Cartesia credit meter per session | Cartesia credits used / overage | Daily |
| STT minutes | Session minutes (whole meeting) | Deepgram minutes | Weekly |
| LLM tokens | Per-session token counters where available | Groq/OpenRouter usage | Weekly |
| Realtime/agent | Session minutes, concurrency peaks | LiveKit agent + participant minutes | Weekly |
| Bot-join (if used) | Bot minutes per workspace | Recall.ai hours (bot/recording/storage) | Per session + weekly |
| Email | OTP/invite sends | Resend sends/bounces | Weekly |
| Hosting | Fixed plan | VPS/object storage/backup invoices | Monthly |
| Revenue | `billing_events`, subscriptions | Razorpay settlements, refunds, fees, GST | Weekly + monthly close |

## Daily check (pilot; 10 minutes)

- [ ] Yesterday's session minutes (ledger) vs Simli + LiveKit minutes:
      variance ≤ [5]% after wastage allowance, else investigate.
- [ ] Cartesia credits: meter vs dashboard; credits remaining vs the
      month's plan; overage exposure stated in ₹, not just credits.
- [ ] Any session with provider usage but no ledger event (or the
      reverse) — treat as a metering bug until proven timing.
- [ ] Usage-alert thresholds (50/75/90/100%) fired as expected
      (`ops/usage_alert.py`, local records only).
- [ ] No workspace over its minute cap; no negative balances; hard
      stops actually stopped.

## Weekly check

- [ ] Full provider table above; compute actual ₹/meeting-minute and
      compare with ₹5.60 planning figure; explain variance by talk
      ratio, wastage, FX, plan step, or provider repricing.
- [ ] Revenue: Razorpay settlements − fees − refunds vs
      `billing_events`; GST collected vs invoices issued; `past_due`
      workspaces listed with minutes stopped at period end.
- [ ] Gross margin per workspace: revenue − (minutes × actual COGS).
      Any workspace negative at 100% utilisation is a pricing/cap bug,
      not a rounding issue.
- [ ] Provider plan steps: are we near a concurrency/minute threshold
      where overage vs upgrade maths flips (`docs/BUDGET-PRICING.md`
      §4)? Any upgrade goes through the two-approval payment gate.
- [ ] Credits rationing: if a provider balance is low (e.g. Cartesia
      monthly credits mostly used), testing is credit-light until
      renewal — no silent overage burn.

## Monthly close

- [ ] All provider invoices downloaded and filed; FX rate + IGST/forex
      uplift actuals recorded vs ₹95 / ×1.215 planning assumptions.
- [ ] COGS, hosting, gateway fees, refunds, and revenue totalled;
      break-even minutes recomputed (`docs/BUDGET-PRICING.md` §6).
- [ ] Ledger integrity: idempotency keys unique, no orphan usage
      events, schema migration version recorded, backup + restore
      drill evidence current.
- [ ] Pricing decision recorded: keep / adjust plans, overage rate,
      bot add-on — owner-approved, applied next period with notice.
- [ ] One-page summary to the owner: minutes, COGS ₹/min, revenue,
      margin, variances explained, actions. Numbers only from the
      records above; estimates labelled as estimates.

## Variance playbook

| Symptom | Likely causes | First checks |
|---|---|---|
| Provider minutes > ledger | Lobby/pre-warm time, failed joins, crash without settle, another workspace/app on same key | Session start/end logs, checkpoint reconciliation, key usage per environment |
| Ledger minutes > provider | Double-settle, retry without idempotency, test sessions on free tier | Idempotency keys, settle-once checks, environment tags |
| TTS credits spike | Long monologues, repeated disclosure loops, talk ratio >40% | Chars per session, prompt brevity, interruption handling |
| ₹/min above model | FX move, promo expiry (e.g. STT), plan overage rate, bot minutes unpriced | Recompute with actual rates; check bot add-on billing |
| Revenue < billing events | Settlement delay, refund/chargeback, fee change | Razorpay settlement report by date, refund events |

Unexplained variance above [10]% on any stream pauses new invites /
plan upgrades until explained. Money bugs are release blockers, same
as disclosure bugs.

## Rules

- No provider plan upgrade, top-up, or new subscription without the
  two-approval payment gate (Muse + ChatGPT), INR where available.
- Provider keys are per environment; test usage never pollutes
  production reconciliation.
- Dashboards are read by a human/operator with account access; this
  process never needs keys pasted into chat or docs.
- Keep reconciliation notes with dates and figures; they are the
  evidence behind pricing and launch decisions.
