# AI Twin — Budget, Unit Cost & Pricing

Prepared 2026-12-28. **No spend authorised by this document.** Every new
plan, upgrade, top-up or subscription still needs the two-approval payment
gate (Muse + ChatGPT) and INR payment where available. Provider prices
below were re-checked against public pricing pages / December 2026
listings on 2026-12-28 and extend `docs/PROVIDERS.md` (2026-12-24);
re-confirm in checkout before paying — this market reprices monthly
(Groq raised gpt-oss prices ~2× in December 2026 alone).

## 1. Planning assumptions (state them or the numbers lie)

| Assumption | Value | Why |
|---|---|---|
| FX planning rate | ₹95 / $1 | Conservative; matches PROVIDERS.md. Sensitivity: ±₹5/$ moves COGS ≈ ±5% |
| Foreign-billing uplift | ×1.215 (18% IGST + ~3% card forex) | Cash cost from India. If GST-registered and ITC is claimable, economic cost drops ~15% — budget on cash, treat ITC as upside |
| Twin talk ratio | 40% of meeting minutes (30% / 60% sensitivity in §3) | Discovery meetings: client talks more. TTS bills only spoken characters |
| Speech density | 750 characters per spoken minute | Cartesia's own planning figure; matches `agent/src/credits.py` |
| LLM volume | ~3,000 input + 175 output tokens per meeting minute | LiveKit's published worked-example assumption; grows with long context — cap context in code |
| STT | Whole meeting minute, multilingual rate | STT listens even while the twin speaks (barge-in) |
| Wastage factor | ×1.15 on provider COGS | Lobby waiting, pre-warm, no-shows, failed joins, retries, idle avatar minutes. Simli/LiveKit bill session time, not useful time |
| Prices to customers | INR, ex-GST (B2B) | Add GST on invoice once registered; never quote a client a price the twin invented — pricing stays owner-approved in writing |

## 2. Provider rates used (December 2026)

| Layer | Provider / plan | Rate | Notes |
|---|---|---|---|
| Avatar face | Simli Hobby $10/mo (1,000 min, 2 concurrent) / Pro $49 (5,500 min, 10 conc.) / Scale $249 (27,500 min, 50 conc.) | $0.010 / $0.0095 / $0.009 per session-min, overage at plan rate | 1-min minimum per session, then 5-second steps. Concurrency, not minutes, forces upgrades |
| TTS (primary) | Cartesia Sonic, 1 credit/char. Pro $5/mo = 100k credits, overage $65/1M credits. Startup $49 = 1.25M, overage $45/1M. Scale $299 = 8M, overage $38/1M | Pro-included $0.0375/spoken-min; Pro overage $0.0488; Startup-included $0.0294; Scale-included $0.0280 | Current paid state: Pro (₹483.04 to 2027-01-27, overages enabled with manual cap — see §7). Telugu/Hindi require Cartesia |
| TTS (fallback) | Deepgram Aura-2 $0.030/1k chars | $0.0225/spoken-min | Cheaper, English-only — fallback only, never for Telugu/Hindi |
| STT | Deepgram Nova-3 multilingual streaming | $0.0058/min promo, **$0.0092/min list** — model uses list | Promo ends (listed through 2027-02-13); budgeting on promo is how margins die. Diarization/keyterm add-ons +$0.0013–0.002/min if enabled |
| LLM (primary) | Groq `openai/gpt-oss-20b` | $0.17 in / $0.36 out per 1M tokens (raised Dec 2026 from $0.075/$0.30) | ≈ $0.0006/meeting-min. Free tier (100 req/day) already died mid-session once — paid tier required for customers |
| LLM (fallback) | OpenRouter `openai/gpt-4.1-mini` | $0.40 in / $1.60 out per 1M + 5.5% credit-purchase fee | ≈ $0.0016/meeting-min. Fallback quality/continuity, still small vs TTS/avatar |
| Realtime / agent hosting | LiveKit Cloud Build free (1,000 agent-min, 5 conc.) / Ship $50 (5,000 min, 20 conc.) / Scale $500 (50,000 min) | Agent session $0.01/min past allowance; WebRTC participant $0.0005/min past 150k (Ship) | **Self-hosting the agent worker removes the $0.01/min** — see §4 |
| Meeting bot (optional) | Recall.ai PAYG | $0.50/recording-hour + **$1.00/hour GPU bot** for output media = **$0.025/min**; transcription +$0.15/hr (not needed — own Deepgram); storage $0.05/recording-hour/30 days after 7 free days | The single most expensive line when used. Host-approved joining only |
| Hosting (own) | Backend + agent workers + DB + storage + email + monitoring | ₹1,500/mo pilot → ₹3,000–8,000/mo small production (Mumbai region VPS, backups, object storage, transactional email, uptime/error monitoring, domain/TLS) | Oracle trial VM is ₹0 but expires 2027-01-18 and is best-3-isolated — **not** the multi-user production host |

## 3. Full cost per meeting minute (INR)

Base case: Simli Pro rate, Deepgram list, Cartesia Startup-included rate,
Groq, LiveKit Cloud agent, 40% talk ratio.

| Line | $/meeting-min | ₹/min (×95, ×1.215 uplift) |
|---|---|---|
| Simli avatar | 0.0095 | 1.10 |
| Deepgram STT (multilingual list) | 0.0092 | 1.06 |
| Cartesia TTS (300 chars/meeting-min) | 0.0118 | 1.36 |
| Groq LLM | 0.0006 | 0.07 |
| LiveKit agent + participants | 0.0110 | 1.27 |
| **Subtotal** | **0.0420** | **4.85** |
| ×1.15 wastage | | **₹5.58 → plan ₹5.60/min** |

Variants (all-in, wastage included, cash basis):

| Variant | ₹/meeting-min | When |
|---|---|---|
| Desktop rig / own room (base) | **5.60** | Supervised OBS/virtual-cam or twin in our LiveKit room |
| + Recall.ai GPU bot joining client meeting | **8.90** | Unattended join. +₹3.30/min — must be a paid add-on, never bundled free |
| OpenRouter fallback LLM instead of Groq | 5.71 | Continuity fallback; negligible delta |
| Talk ratio 30% / 60% (desktop) | 5.19 / 6.36 | Short answers save real money; monologues cost. Prompt for brevity |
| Voice-only (no avatar) | 4.32 | Phone/voice twin; TTS+LiveKit dominate |
| Self-hosted agent worker (no LiveKit agent fee) | ≈4.3–4.6 at ≥2,000 min/mo | Worker VPS is fixed cost; see §4 |
| Cartesia Pro-overage TTS rate (current plan past 100k credits) | ≈6.5 desktop | Why Startup matters only past ~2,600 meeting-min/mo (§4) |

Per user: a user consuming 250 / 750 / 2,000 meeting-minutes a month costs
**₹1,400 / ₹4,200 / ₹11,200** in provider COGS (desktop) or
₹2,225 / ₹6,675 / ₹17,800 with the bot on every minute. Support, sales and
founder time are **not** in COGS — they are covered by margin (§5–6).

## 4. Monthly burn by volume — plan steps, not smooth curves

Provider plans are step costs. Buying the next tier early is the classic
burn trap; overage is often cheaper until concurrency forces the upgrade:

- **Cartesia:** Pro + overage beats Startup until ~777k credits/mo
  (≈2,600 meeting-min at 40% talk). Startup beats Pro-overage only above that.
- **Simli:** Hobby + overage ($0.01/min) beats Pro until 4,900 min/mo —
  but Hobby allows only **2 concurrent** sessions vs Pro's 10. Concurrency
  decides, not minutes.
- **LiveKit:** Build free hard-caps at 1,000 agent-min (5 concurrent);
  Ship $50 is the step past that — **or self-host agent workers** on our
  VPS and keep LiveKit Cloud for SFU only (participant minutes are cheap),
  removing both the $50 step and the $0.01/min. Recommended at first
  paying customers; full SFU self-host only when egress/ops maths wins.

Illustrative monthly cash burn (desktop mode, hosting ₹1,500 included,
optimised plan choice, before salaries/support):

| Meeting-min/mo | Cheapest sane stack | Burn ₹/mo | ₹/min |
|---|---|---|---|
| 100 (pilot) | Simli Hobby + Cartesia Pro + LiveKit free | ≈3,350 | 33.5 (plan minimums dominate — pilot burn, not unit cost) |
| 500 | Hobby + Pro+overage + LiveKit free | ≈4,200 | 8.3 |
| 2,000 | Hobby/Pro by concurrency + Pro+overage/Startup + Ship or self-host worker | ≈12,000–20,800 | 6.0–10.4 |
| 5,000 | Simli Pro + Cartesia Startup + LiveKit Ship | ≈24,200 | 4.8 |
| 20,000 | Simli Scale + Cartesia Scale + Ship+overage | ≈110,400 | 5.5 (₹8.4 with Recall on all minutes) |

Rule: **never upgrade a provider plan for minutes alone** — check overage
maths and concurrency first, and pass the two-approval gate.

## 5. Pricing tiers (INR, ex-GST, monthly; minutes expire monthly)

Priced to survive 100% minute utilisation (adverse selection), not hoped-for
70%. Desktop/own-room minutes included; bot-join is an add-on because it
adds ₹3.30/min COGS.

| Tier | Price/mo | Included min | ₹/included-min | Concurrent | Gross margin at 100% / 70% utilisation* |
|---|---|---|---|---|---|
| Trial | ₹0, 15 min once, card-verified or invite-only | 15 | — | 1 | Cost ≈₹84–134/trial — abuse controls mandatory (§7) |
| Starter | ₹3,499 | 250 | 14.00 | 1 | 58% / 70% |
| Pro | ₹9,999 | 750 | 13.33 | 3 | 56% / 69% |
| Team | ₹24,999 | 2,000 | 12.50 | 10 | 53% / 67% |
| Enterprise | Custom, min. commit | Custom | ≥11 floor | Custom | SSO, DPA, residency, support SLA priced in |
| Bot-join add-on | +₹9 per bot-minute used (or +₹4,999/mo for 600 bot-min) | — | — | — | Covers ₹3.30 COGS at >60% margin |
| Overage | ₹18/min desktop, ₹27/min bot | — | — | — | Deliberately above included rate; hard-stop option instead of overage must exist |

\* Margin after provider COGS at ₹5.60/min and ~2% payment-gateway fee;
before support/salaries/fixed overhead. Annual billing: −15% maximum, only
with monthly minute expiry and no rollover beyond one month — uncapped
rollover converts a discount into a COGS liability. Never sell "unlimited
minutes": every minute has ₹5.60–8.90 cash cost. Seat pricing may be added
per additional twin/workspace, but minutes stay the meter.

## 6. Break-even

Fixed monthly overhead excluding per-minute COGS (hosting, email,
monitoring, accounting/tools, support tooling; excluding founder salary):
plan **₹25,000/mo** at small-production stage.

- Blended contribution at ₹13/min realised price: 13 − 5.60 COGS − 0.26
  gateway ≈ **₹7.14/min** → break-even ≈ **3,500 paid meeting-min/mo**
  (≈5 Pro users at 70% utilisation, or ≈11 Starter users).
- Including a ₹1,00,000/mo founder/support salary line: break-even rises to
  ≈ **17,500 min/mo** (≈24 Pro users). State which break-even is meant —
  "profitable" without salaries is not profitable.
- Bot-heavy mix breaks this: at ₹8.90 COGS the same ₹13 price contributes
  ₹3.84/min and break-even nearly doubles. Bot minutes must carry the
  add-on price.

## 7. Cost controls (already partly in code — keep, extend per tenant)

Existing: `agent/src/cost.py` hard session/monthly minute caps with atomic
reservations, checkpointing and fail-closed ledger; `agent/src/credits.py`
Cartesia credit metering at the TTS boundary. For multi-user these become
**per-tenant** (see `docs/MULTIUSER-PRODUCT.md`): plan-minute balance
checked and reserved before any paid provider starts, 80%/100% alerts,
hard stop or pre-authorised overage only, per-tenant concurrency caps,
trial abuse limits (card/invite, 15 min, 1 concurrent, stock avatar),
provider-side spend caps/alerts on every vendor, and a daily COGS-vs-revenue
reconciliation. Current Cartesia overages are enabled with no vendor cap
field — manual monitoring until per-tenant caps land; disable after testing
per standing instruction. No provider plan upgrade, top-up or new
subscription without the two-approval gate.
