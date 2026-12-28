# Competitor Deeper Dive — updates, drawbacks, feasible steals

Date: 2026-12-28. Public web only; no signups, no credits spent.
Companion to `COMPETITOR-REVERSE-ENGINEERING.md` (2026-12-27): this file
records only what is new/deeper, plus the features implemented from it in
`agent/src/competitor_features.py` (isolated, not yet wired into pipeline).
Vendor-commissioned studies are labelled as such; treat their rankings as
marketing, their raw prices/latency methods as usable data.

## What changed / deeper findings per competitor

### Dupl (dupl.app) — still waitlist, sharper escalation design
- Still waitlist-only on every tier (Free 30 min listen / Pro $99, 180 min,
  $0.60/min after / Executive $249, 500 min, $0.50/min after). No public
  evidence of paying customers found 2026-12-28.
- Deeper: three modes Listen / Participate / **Lead** (Executive); live
  dashboard with real-time transcript, **whisper guidance to your avatar
  mid-meeting, one-click human takeover**; escalation ping carries the
  question **plus three suggested replies, answerable in two taps**
  (Slack/iMessage/email); attendee notes persist across meetings.
- Disclosure: small badge on tile + optional opening statement — but its
  privacy/terms (updated 2026-05-25) shift recording-consent responsibility
  to the user ("you are responsible for ensuring participants have been
  appropriately notified"), the exact posture Otter is being sued over.
  Stack confirmed: Tavus face + ElevenLabs voice + Recall.ai capture +
  OpenAI/Groq gate. Single-operator company per privacy policy.
- Steal implemented: owner whisper with 3 suggested replies + no auto-send
  (`owner_whisper`). Steal later: live takeover (needs meeting join),
  attendee memory (needs consent/retention design first).
- Our edge: consent-first disclosure is ours by design, not delegated.

### Sarvam AI (Voice Agents, ex-Samvaad) — self-serve now, privacy edges
- Pricing confirmed from own docs (updated 2026-12-14): ₹3.50/min PAYG,
  ₹3.25 Pro (₹9,999 min), ₹3.15 Growth (₹49,999), ₹3.00 Business
  (₹1,99,999), excl. GST + telephony; per-call rounding up to the minute;
  unanswered calls free; simulated test runs ₹2/run; number rental ₹59/30d.
- New: **Saaras v4 STT covers 22 Indian languages** + English (transcribe /
  translate / verbatim / translit / codemix modes, word timestamps since
  2026-11-26), STT from ₹0.38–0.49/min, ₹100 free credits; Bulbul TTS v4
  Flash ₹2.00/1k chars. Voice Agents still 11 languages + English.
- Drawbacks/feedback: PAYG concurrency only **4 simultaneous calls**
  (rejected beyond limit); privacy policy says inputs/outputs train models
  unless opt-out (heading says opt-in — ambiguity flagged by reviewers);
  data kept indefinitely until owner sets retention vs policy's 30-day
  default; account-wide API keys, no scopes; no published SLA; REST clips
  ≤30s, diarisation batch-only; voice quality reviews split (praised for
  Indian languages, some rate it well below global rivals; earlier STT had
  no partials, breaking interruption handling).
- Steal: simulated test runs idea = our harness; transparent INR/min.
  Evaluate Saaras v4 as Telugu STT fallback only via payment gate, and only
  with training opt-out + ZDR verified in writing first.

### Otter.ai — Live Assist + languages, consent case is the story
- 2026 shipped: Conversational Knowledge Engine (Apr), AI Chat connectors
  (Gmail/Drive/Notion/Jira/Salesforce) + MCP server, **Work Mode** pre-brief
  + follow-up/CRM drafts and **Live Assist** private in-call prompts
  (2026-10-27), **27 new languages** rolling out (31 total, auto-switching
  "on the way" — so code-mixed Telugu/Hindi/English in one meeting is
  still not their strength).
- Drawbacks: *In re Otter.AI Privacy Litigation* — 2026-08-13 federal judge
  let wiretap + California privacy + Illinois BIPA (voiceprint) claims
  proceed; no finding of liability yet. Auto-join recording people who
  never agreed is the core complaint; de-identified training use with no
  described opt-out; accuracy ~85–90% clean, slides to ~70% with accents/
  crosstalk, speaker labels ~75% in one 30-min Meet test; free tier 30-min
  per-meeting cap + only 25 recent conversations; non-refundable fees,
  Trustpilot ~3.8 billing complaints. Pro $8.33/user/mo annual.
- Steal implemented: agenda coverage + time-box steer (Work Mode made
  live), structured action items with owner/due, decisions + open
  questions for follow-up. Our edge: consent-first, no voiceprints,
  no training on client meetings — say it plainly in sales material.

### HeyGen LiveAvatar — concurrency king, slow replies
- FULL ~$0.18–0.19/min, LITE ~$0.09/min, Essential $99/mo; unlimited
  concurrency on paid plans is its real moat; 175+ languages.
- Drawbacks: slowest median reply in Anam's Oct-2026 blind benchmark
  (1.82s); vendor's own "best platform" ranking ran no live sessions.
- Verdict unchanged: skip unless blind test wins; concurrency only matters
  at SaaS scale we do not have yet.

### Tavus — Raven-2 perception, prices moved up
- New: **Raven-2** perception (~3x faster, structured searchable visual
  history of camera/screen, voice-emotion), Sparrow-2 turn-taking,
  Phoenix-4.5 (134ms audio-to-video claim), audiovisual voice isolation
  beta (who-said-what with shared camera/mic), emotion control in LiveKit,
  invisible AI watermark per frame (EU AI Act), Phoenix-3 deprecated
  2026-12-14. Griffin (video-to-video) "coming soon".
- Pricing moved: Starter now ~$59/mo 100 min, Growth ~$397/1,250 min,
  overage $0.32–0.37/min (checked 2026-12-23); 2,000 min ≈ $614/mo.
  Anam's benchmark (vendor-run): Tavus 1.86s median reply, 5.0s connect,
  54.1% positive blind ratings vs Anam 72.9%.
- Steal implemented: confusion/frustration escalation approximated from
  transcript text only (no face/voice biometric inference — deliberate).
  Watermark/disclosure controls validate our disclosure-first stance.

### Anam — Cara-4.1, fastest measured, turn-taking fixed
- Cara-4.1 Express; Oct-2026 benchmark (own study, open data): 1.24s
  median reply, 1.42s connect; Deepgram Flux turn-taking rolled to 100%
  of turnkey users, ~50% fewer unwanted barge-ins, turn-taking complaints
  near zero. $12/mo 50 min starter, ~$0.11–0.16/min overage, 30 free
  min/mo; 2,000 min ≈ $294/mo.
- Drawbacks: minutes expire monthly; billing runs while user thinks;
  concurrency caps low tiers (5 sessions Growth); no perception (bring
  your own vision model).
- Verdict unchanged: free blind-test candidate #1 for custom face.

### Beyond Presence — best visuals (own study), euro pricing
- Dec-2026 guide (vendor-authored): +0.76 visual quality in 119-person
  blind study it commissioned, 1080p35, ~100ms render, managed-agent reply
  1.0–1.2s; 2,000 min = €350 managed / €195 speech-to-video; free ~40–50
  API min; on-prem/private cloud, EU data residency.
- Drawbacks: native meeting join only on high tier; euro billing;
  commissioned-study bias; prices differ between its pages (€15/100 min
  Build vs €49/280 min Starter in LiveKit comparison) — verify at signup.
- Verdict unchanged: free blind-test candidate #2, speech-to-video keeps
  our Groq+Cartesia stack.

### Simli (current) — cheapest face, expression ceiling
- $10/mo 1,000 min (~$0.009–0.01/min; $0.05/min PAYG quoted elsewhere),
  50 free min/mo, <300ms speech-to-video stage. Still by far cheapest.
- Drawbacks confirmed across comparisons: simplest idle motion, flat
  expression (matches Varun's verdict), uploads used for training unless
  opted out — **verify our opt-out is actually set**.
- Plan unchanged: pilot on Simli, blind-test Anam/Beyond free tiers with
  own face before paying anyone more (payment gate).

### D-ID — inline UI, complaint-heavy billing
- V4 Expressive Visual Agents (Mar 2026): inline charts/forms/quizzes,
  sentiment control, self-host in own AWS/Azure/GCP; Build ~$14.40–18/mo,
  32 stream min, no published overage; custom avatar enterprise-gated,
  identity verification friction for V3/V4 creation.
- Feedback: Trustpilot 3.7 with 63% one-star (checked 2026-11-11):
  credits burned by failed/bad generations with no credit back,
  auto-renewal + refused refunds, slow/absent support, own photos
  rejected as "celebrities", watermark removal locked to $108+/mo tiers,
  limited body movement, repetitive expressions, robotic non-English
  voices.
- Steal later: inline requirement form. Avoid: credit-burn billing —
  our INR transparent pricing must never charge for failed sessions.

## Cross-cutting lessons
1. **Consent is now a competitive weapon**, not paperwork: Otter sued,
   Dupl delegates consent to users, Sarvam/Simli training-use ambiguity.
   Ours: disclosure + consent-first + no training + no voiceprints.
2. **Escalation UX is the differentiator** (Dupl whisper + 3 replies +
   takeover; Otter Live Assist). Implemented the whisper payload; live
   takeover waits for meeting-join work.
3. **Vendor benchmarks are marketing** (HeyGen, Beyond, Anam each crown
   themselves). Only our own blind test with own face/voice decides.
4. **Per-minute economics**: face layer Simli ~₹1/min vs Anam ~₹11–15,
   Tavus ~₹30+, HeyGen FULL ~₹17; Sarvam voice-only ₹3.50. India pricing
   must stay near Simli/Sarvam levels to work for agencies.
5. **Turn-taking quality** (Anam Flux result) matters as much as lip-sync;
   measure barge-ins in our harness, not just latency.

## Implemented now (zero credits, isolated, tested)
`agent/src/competitor_features.py` + `agent/tests/test_competitor_features.py`
(24 tests): confusion/frustration detection incl. romanised Telugu/Hindi
and repeated-question signal → clarify/escalate; agenda tracker with
coverage %, next-item prompt, time-box warnings; action-item extraction
with owner (named / speaker / team / unassigned-never-guessed) and due
dates (today/tomorrow/repu/in-N-days/weekday/next-weekday/explicit);
decision + open-question extraction; owner-whisper payload (3 replies,
`auto_send: False`); meeting health (talk ratio, confusion events).
Not wired into the live pipeline — parent decides integration point
(notes/follow-up draft is the natural first consumer).

## Next feasible (still zero/low credit)
- Wire agenda + action items into follow-up draft and session notes.
- Barge-in / interruption counter in harness (Anam lesson).
- Attendee memory with explicit consent + retention (Dupl lesson, done
  consent-first).
- Inline requirement form in studio (D-ID lesson) — frontend workstream.
- Verify Simli training opt-out; Sarvam evaluation only via payment gate.

Sources (accessed 2026-12-28): dupl.app + /privacy + /terms;
docs.sarvam.ai/voice-agents/pricing + why-voice-agents;
anchorterminal.com/tools/sarvam-ai; bananaflow.ai/compare/sarvam-ai-alternative;
handpickedai.com/reviews/otter-ai; litmustools.com/review/otter-ai;
indexura.com/tools/otter-ai; realtimeavatar.ai avatar API comparison;
stork.ai LiveKit avatar plugins; heygen.com best real-time platforms;
beyondpresence.ai best real-time avatars 2026; anam.ai/compare/anam-vs-tavus;
docs.tavus.io changelog; tavus.io/raven; serpastra.com best AI avatar APIs;
tryorbye.com/products/d-id/problems; aivideovault.com/reviews/d-id.
