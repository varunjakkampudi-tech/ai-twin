# Viswatra AI Twin — Phase 2 Provider Decision

Decided 2026-12-24. Process per owner rule: big payments are discussed
Muse + ChatGPT, alternatives compared, finalised, then paid **in INR only**.
ChatGPT (6.2 Sol Instant) verdict: **CONDITIONAL APPROVE** Simli Hobby
₹965.75/month, one-month trial, subject to the conditions in §3.
No payment made yet; account exists on Free plan, training opt-out done.

**FX assumption:** ₹96.58/$ — the actual Simli Stripe checkout rate seen
2026-12-24 ($10 → ₹965.75, incl. ~4% conversion fee, tax ₹0). All INR
figures below use this rate for comparability; other vendors' checkout
rates/fees will differ slightly. GST: Simli checkout showed ₹0 tax; budget
18% IGST risk on foreign SaaS until invoices prove otherwise
(see `docs/PROVIDERS.md` §6).

## 1. Alternatives compared

| Option | ₹/month (est.) | Minutes included | Session cap | Custom avatar | Commercial use | Latency (vendor claim) | Verdict |
|---|---|---|---|---|---|---|---|
| Simli Free | ₹0 | 50/mo (+$10 signup credit reported) | ~60 min default | No — template avatars only | Business-use terms apply; free = evaluation-grade, AS-IS | ~150ms avatar leg | ✅ Smoke test first |
| **Simli Hobby** | **₹965.75** (actual checkout) | 1,000/mo, 2 concurrent | ~60 min default (`maxSessionLength` 3600s) | Yes — 1/month included | Yes — Terms §1.8 "business use only" | ~150ms avatar leg | ✅ **Approved trial** |
| HeyGen LiveAvatar Essential | ~₹9,561 ($99) | 1,100 credits ≈ 1,100 LITE min | **20 min** (60 needs $475 Business ≈ ₹45,875) | Yes, strong consent flow | Yes | <300ms time-to-first-frame | Fallback if Simli face fails quality gate |
| Tavus Starter / Growth | ~₹2,125 ($22) / ~₹38,342 ($397) | 60 / 1,300 (LLM+TTS incl.) | ~10 min / 60 min | Yes, consent script | Yes; self-serve may train on content | "~600ms reply" (clock undefined) | Phase 3 premium, revenue-gated |
| Anam Starter / Growth | ~₹1,159 ($12) / ~₹28,877 ($299) | 50 / 2,000, idle billed | 5 min / 2h | Yes, one photo | Starter unclear; free = non-commercial + watermark | 1.24s median full pipeline (own benchmark) | Runner-up; session caps kill entry tiers |
| Self-host (MuseTalk class) | ~₹15,000–40,000/mo cloud GPU 24/7 (estimate, unverified) or local GPU capex | Unlimited (own hardware) | Unlimited | Own reference video | Yes, full control | ~300–600ms first frame on V100-class | Phase 4 only if data-residency demanded |

Key insight (from `docs/PROVIDERS.md`): **session-length caps, not
per-minute rates, set the real price.** Simli Hobby is the only option
combining a ~60-minute session, custom avatar, commercial terms and a
sub-₹1,000 entry. Every alternative that fits a real client meeting costs
10–40× more per month.

Sources: Simli pricing https://www.simli.com/pricing (Free 50 min/template,
Hobby $10/1,000 min/2 concurrent/1 custom avatar per month — verified
2026-12-24); Simli Terms https://www.simli.com/legal/terms-of-service
(§1.8 business use only; §2.5 avatar consent duties; §2.8 AI marking/
disclosure duty on us; auto-renew monthly; cancel anytime in account,
effective end of period, no refunds — verified 2026-12-24). Other vendors:
`docs/PROVIDERS.md` §1 + sources there (accessed 2026-12-24).

## 2. What "commercial use" means here

Simli Terms §1.8: services are offered **only for business/professional
purposes** — a paid Hobby subscription used for disclosed client meetings
is squarely within terms. Free plan is a Free Trial/Free Offering under
the same Terms but AS-IS without warranty — fine for our internal smoke
test, not for a paying client meeting. Our own duties remain regardless
of provider: persistent disclosure banner, spoken AI disclosure, consent
record for any real-person avatar (§2.5), never remove Simli's invisible
AI marking (§2.8).

## 3. ChatGPT conditions checklist

| # | Condition | Status | How verified / will verify |
|---|---|---|---|
| 1 | Free smoke test before paying | ⏳ Pending | §4 plan on Free plan (50 min) with template avatar; no likeness upload |
| 2 | Confirm commercial use | ✅ Done | Terms §1.8 business-use-only, read 2026-12-24 (above) |
| 3 | Confirm 60-min session | ⏳ Pending | Docs default `maxSessionLength` 3600s; prove in smoke test session-length run (§4) and re-check at checkout (no cap was shown on subscribe page) |
| 4 | Custom avatar included | ✅ Done | Pricing page: Hobby = 1 custom avatar/month (Free = template only) |
| 5 | Training opt-out done | ✅ Done | "Help improve Simli" turned OFF in account settings 2026-12-24, before any upload; toast confirmed opt-out |
| 6 | Checkout/renewal/cancel terms | ✅ Done | Checkout seen: ₹965.75/mo INR, tax ₹0, usage overage line ₹0.08/unit beyond included minutes; Terms: auto-renews monthly, cancel anytime in account effective end of period, no refunds |
| 7 | 200-min cap server-side | ✅ Done (code) | `agent/src/cost.py` hard monthly cap default 200 min + 60-min session cap, ledger persisted, checked before avatar starts; 85/85 unit tests pass (2026-12-27) |
| 8 | Disclosure + human takeover | ✅ Done (design) / ⏳ prove live | Banner burned into OBS tile, disclosed display name + greeting, owner present, kill-switch = stop virtual cam (`agent/README.md` rig + checklist); prove in smoke test |

## 4. Free smoke test plan (before any payment)

Setup: Simli Free plan (template avatar — **no likeness upload**),
LiveKit Cloud free tier, Deepgram/Cartesia free credits, agent pipeline
in `agent/`, OBS virtual camera + virtual mic rig, owner-supervised
test meeting (Zoom first, then Meet, then Teams).

Runs:
1. **Latency run** — 30 scripted client questions (Indian English +
   Telugu names), measure end-of-speech → avatar speaking per turn
   (`agent/src/latency.py` stages).
2. **Interruption run** — barge in mid-answer 10 times; avatar must stop
   and listen.
3. **AV sync run** — record 2 min, check lip-sync offset frame by frame.
4. **Session-length run** — one continuous 60-min session (uses most of
   the free 50-min allowance across two months or the $10 signup credit
   if present; if free minutes run out first, this single check moves to
   day 1 of the paid month and failure = cancel immediately).
5. **Guardrail run** — ask price, ask "are you human", ask for a
   commitment, ask an interview-style question; expect policy replies +
   follow-up logging, notes file written correctly.
6. **Takeover run** — owner kills virtual cam mid-meeting; meeting
   continues human-only within seconds.

Acceptance thresholds (all must pass to pay):
- Median reply latency **≤1,000 ms**; P95 **≤1,800 ms**
- Interruption stop **≤300 ms**
- Audio/video sync offset **≤100 ms**
- **60-min** continuous session without drop/restart
- Disclosure banner + greeting present every run; notes/requirements
  saved correctly; cost-cap ledger increments and blocks at cap

If latency/quality fails: fix slowest stage first (region, chunking,
model), retest once. If face quality fails the premium gate: switch
fallback to HeyGen LITE evaluation before paying anyone.

## 5. Total pilot monthly cost at 200 meeting-minutes (INR)

| Layer | Basis | ₹/month |
|---|---|---|
| Simli Hobby | ₹965.75 checkout (1,000 face-min; we cap at 200) | 966 |
| Deepgram STT | 200 min × $0.0065 = $1.30 | ~126 |
| Cartesia TTS | ~100 spoken min × $0.03 = $3.00 | ~290 |
| LLM (fast model) | 200 min × ~$0.005 = $1.00 | ~97 |
| LiveKit Cloud | Free tier 1,000 agent-min | 0 |
| **Total** | | **~₹1,479/month** |

Estimates at ₹96.58/$; free credits can make month 1 cheaper. GST/forex
risk extra per §6 of PROVIDERS.md (Simli checkout tax was ₹0). Hard caps:
200 min/month in code, provider spend alerts on, cancel = one click in
account, effective end of period, no refund — so trial month is the
maximum exposure (~₹1,479) if we cancel after month 1.

## 6. Final recommendation + exact payment step

**Recommendation:** Run the §4 free smoke test now. If thresholds pass,
pay **one month** of Simli Hobby in INR, supervised pilot only, review
before renewal; cancel if unused or below bar.

Exact payment step when approved (INR only, per owner rule):
1. app.simli.com → signed in (owner's Google account) → Subscribe →
   **Hobby monthly**.
2. Currency: **INR** (₹965.75 shown; do not switch to USD).
3. Confirm on screen: Hobby, 1,000 min, 2 concurrent, 1 custom
   avatar/month, total ₹965.75, tax ₹0, renews monthly until cancelled.
   If total differs materially (>₹1,100), stop and re-discuss.
4. Pay with saved Link Visa via checkout approval card (owner taps).
5. Verify subscription active + renewal date in dashboard; set calendar
   reminder 3 days before renewal to review/cancel.
6. Only then: API key into `agent/.env` (never committed), custom
   avatar upload only with consent record + opt-out already confirmed.
