# Invitation-only pilot — AI Twin

Status: **plan only. No invite is sent, no registration is opened, and
no spend is authorised by this document.** Public registration stays
closed until the pilot proves the product with real users and the
launch gates in `docs/SAAS.md` are cleared.

## Why invitation-only first

The multi-user audit (`docs/MULTIUSER-PRODUCT.md`) rates public SaaS
readiness honestly below launch level: identity, billing, per-tenant
agent dispatch, and production hosting are the gaps. A small invited
pilot proves value and safety (disclosure, consent, guardrails,
latency, cost per minute) with known users before abuse controls,
billing, and support have to survive the open internet. Trial cost is
real COGS (≈₹84–134 per 15-minute trial, `docs/BUDGET-PRICING.md`), so
open signup without controls is a money leak.

## Pilot shape

| Parameter | Pilot setting |
|---|---|
| Cohort | [5–10] invited workspaces, hand-picked, adults, known contacts |
| Duration | [4] weeks, then a written go/no-go review |
| Plan | Trial minutes granted manually (no live billing; Razorpay test mode only) |
| Minutes cap | Hard per-workspace cap, reserved before sessions, hard stop at zero |
| Concurrency | 1 session per workspace; global cap within provider limits |
| Twin type | Stock avatar/voice first; custom face/voice only after consent record + provider training opt-out verified |
| Join mode | Supervised desktop rig / own room link; bot-join only host-approved, if at all |
| Languages | English + Telugu/Hindi as configured per twin |
| Support | Direct channel to the owner; response within [1 business day] |
| Feedback | Structured weekly check-in + end-of-pilot interview |

## Entry gates (all must be true before the first invite)

- [ ] OBS rig validation on Meet/Zoom/Teams passed (disclosure banner
      visible, takeover works, audio routing stable).
- [ ] Consent flow end-to-end: record → scope/expiry → revoke blocks
      sessions (`docs/legal/consent-notice.md` wording owner-approved).
- [ ] Guardrail probes pass: pricing/deadline/interview requests are
      refused/deferred correctly; disclosure never dropped.
- [ ] Cost caps enforced per workspace; usage ledger reconciles with
      provider dashboards (`docs/COST-RECONCILIATION.md`).
- [ ] Backups running and one restore drill passed
      (`ops/postgres/restore-drill.md` if on Postgres; existing
      encrypted backup drill otherwise).
- [ ] Ops timers installed on the pilot host
      (`docs/OPS-TIMERS-INSTALL.md`); health/usage alerts reaching a human.
- [ ] Privacy/terms/consent pages owner-approved for pilot use
      (templates in `docs/legal/`, placeholders filled; lawyer review
      still required before public launch).
- [ ] Email OTP delivery working (Resend test/domain verified) or a
      documented manual sign-in path for invitees.
- [ ] Kill switch tested: one action stops all sessions and new starts.
- [ ] No live payment keys; no public signup route; invite links are
      single-use, email-bound, and expire (existing invite mechanism:
      hashed, 7-day expiry, account-bound acceptance).

## Invite flow

1. Owner selects invitee; record why they fit (use case, meeting volume,
   language needs) in the pilot tracker — no bulk lists, no scraping.
2. Send a personal invite email: what AI Twin is (disclosed AI, never
   impersonation/interviews), what the pilot asks (weekly feedback,
   honest latency/quality reports), minutes granted, data handling
   summary + privacy/consent links, expiry of the invite.
3. Invitee signs in (email OTP), creates workspace, completes consent
   + twin setup, passes a private test meeting (disclosure playback,
   latency check, takeover drill) before any client meeting.
4. First real meeting is supervised/observed with invitee consent;
   notes reviewed together afterwards.
5. Weekly: usage vs cap, latency/quality issues, guardrail incidents,
   cost per minute, support requests. Fix or pause — never let a
   known disclosure/consent defect ride.

## Success / stop criteria

Proceed toward paid launch only if, over the pilot:

- Disclosure + consent held in 100% of sessions; zero guardrail
  failures on pricing/commitment/interview probes.
- Median latency and P95 reported honestly against targets; invitees
  rate meeting usefulness ≥ [4/5] and would pay the Starter/Pro price.
- Cost per meeting minute reconciles within [10]% of the ₹5.60/min
  planning figure (desktop mode) with no unexplained provider usage.
- No data incident, no cross-workspace leak, deletion/export requests
  honoured within the promised timelines.

Stop/pause immediately on: disclosure failure, consent bypass,
cross-tenant data exposure, runaway provider cost, or a provider
training/retention surprise. Fix, retest, and re-approve before
resuming — pilot trust is the product.

## After the pilot

Written review: metrics, incidents, invitee quotes (with permission),
unit cost actuals, and the remaining launch list (live Resend/Razorpay
through the payment gate, Postgres production + backups, OIDC if
demanded, legal review, load testing). Public registration opens only
on the owner's explicit decision after that review.
