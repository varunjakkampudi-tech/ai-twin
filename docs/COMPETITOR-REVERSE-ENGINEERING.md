# Competitor Reverse-Engineering — AI Twin

Date: 2026-12-27. Public sources only; no paid signups; prices checked Dec 2026, FX $1≈₹93.
Positioning: disclosed AI representative for Indian software agencies/freelancers —
client discovery, approved-knowledge answers, requirement capture, human handover.
Never impersonation, never interviews, disclosure always on.

## Competitors

### Dupl (dupl.app) — closest direct competitor
- Features: AI avatar attends meetings for you; voice+face+style clone (Tavus replica,
  ElevenLabs voice, Recall.ai meeting capture per its privacy policy); Listen +
  Participate modes; pre-meeting brief; "Slack whispers" (ping owner only when needed);
  transcripts/summaries after; calendar auto-dispatch.
- Pricing: Free 30 min listen; Pro $99/mo 180 min, $0.60/min after; Executive $249/mo.
  Waitlist only — no verified customer adoption.
- Drawbacks: waitlist/vapour risk; $99 for 180 min is expensive for India; built on
  Tavus+ElevenLabs+Recall (margin/dependency stack); impersonation-adjacent positioning
  ("represents you") creates trust/legal risk we deliberately avoid.
- Steal: listen/participate modes, pre-meeting brief, owner whisper/escalation. ✅ implemented (meeting_modes.py)

### Sarvam AI (Samvaad / Voice Agents) — Indian-language threat
- Features: own STT/TTS/LLM stack, 11 Indian languages + English, code-mixing,
  mid-call language switching, no-code agent builder (Genie), API/webhooks, CRM actions
  mid-call, human transfer, inbound/outbound telephony, WhatsApp/web same agent,
  claimed <500ms latency.
- Pricing: ₹3.50/min pay-as-you-go → ₹3.00 Business, excl GST + telephony/numbers.
- Drawbacks: voice-only (no face/meeting presence); enterprise minimums (₹9,999–₹1,99,999/mo
  plans); reviews call voice robotic/emotionless; built for call-centre volume, not
  client-discovery meetings.
- Steal: code-mixed Telugu/Hindi/English handling, mid-call language switch (have it),
  INR per-minute transparent pricing, human transfer. Evaluate Sarvam STT/TTS as
  Telugu quality fallback later (payment gate).

### Otter.ai — meeting intelligence incumbent
- Features: auto-join Zoom/Meet/Teams from calendar, live transcript + speaker labels,
  summaries/action items, AI Chat across meetings, MCP server, connectors
  (Gmail/Drive/Notion/Jira/Salesforce), Work Mode pre-brief + follow-up email/CRM drafts,
  bot-free capture (extension/desktop).
- Pricing: Free 300 min (30-min cap); Pro $8.33/user/mo annual (1,200 min, 90-min cap);
  Business $19.99 annual.
- Feedback/drawbacks: accuracy drops with accents/crosstalk/noise (~70%); speaker
  mislabels; billing/refund complaints (Trustpilot 3.8); federal class action over
  recording consent/voiceprints (claims survived Aug 2026); per-meeting caps;
  one language at a time historically.
- Steal: pre-brief + follow-up draft ✅, searchable meeting memory, calendar auto-join
  (later), consent-first as our differentiator against their lawsuit.

### HeyGen LiveAvatar
- Features: FULL/LITE modes, unlimited concurrency on paid plans, 175+ languages,
  avatar-only mode for own agent.
- Pricing: Essential $99/mo; FULL ~$0.19/min, LITE ~$0.09/min; free 10 credits, 2-min sessions.
- Drawbacks: expensive entry; weakest lip-sync in Anam multi-vendor study (median reply
  1.82s); session caps on cheap tiers; avatars don't carry over from sunset product.
- Steal: concurrency story later; skip as provider unless blind test wins.

### Tavus (Phoenix-4.5 / Raven-1 / Sparrow)
- Features: perception (expression/tone/screen), emotion control, memory, native meeting
  join, RAG ~30ms, full-frame movement/micro-expressions.
- Pricing: Starter ~$22–59/mo, ~$0.26–0.59/min blended; 6s rounding, 30s minimum.
- Feedback: best realism/lip-sync praise; enterprise pricing hard for small teams;
  replica processing wait (~72h reported); eyes static in some lighting; developer-only pivot.
- Steal: perception-led escalation (confusion/frustration → owner whisper) later;
  emotion states for presentation mode.

### Anam (Cara-4)
- Features: photo-only custom face in <2 min, native Meet/Zoom/Teams, LiveKit/Pipecat
  integrations, SOC2/HIPAA-aligned, fastest measured median reply 1.24s (own study).
- Pricing: Starter $12/mo 50 min; ~$0.11–0.24/min; free 30 min.
- Drawbacks: minutes expire monthly; connection setup 4–10s; billing runs while user thinks;
  concurrency caps on low tiers.
- Steal: free side-by-side test candidate #1 for custom face; disclosure-on native join.

### Beyond Presence (Genesis 2.0)
- Features: best visual quality in 119-person blind study (+0.76), 1080p35, ~100ms render,
  LiveKit speech-to-video (keep Groq+Cartesia), on-prem/private cloud, 100+ languages.
- Pricing: free ~50 min; Build ~€15/mo 100 min; agent ~€0.175–0.35/min; native join only high tier.
- Drawbacks: euro pricing, native meeting join expensive tier, commissioned-study bias.
- Steal: free test candidate #2; speech-to-video keeps our stack/credits control.

### Simli (current provider, Trinity-2)
- Features: cheapest face layer (~$0.009–0.05/min, Hobby $10/1,000 min), LiveKit plugin,
  photo avatar, <300ms speech-to-video.
- Drawbacks (matches Varun verdict): flat expression, circular eye movement, mechanical
  head rotation, poor listen/speak transitions, generated hands/body, uploads used for
  training unless opted out.
- Plan: keep for pilot cost; custom face + blind test vs Anam/Beyond before paying more.

### D-ID (V4 Visual Agents)
- Features: inline UI in conversation (charts/forms/quizzes), 120+ languages,
  self-host in AWS/Azure/GCP.
- Pricing: Lite $5.90/mo trial; Build $18; custom avatar enterprise-gated; no public overage.
- Drawbacks: enterprise trap for custom face, opaque per-minute cost.
- Steal: inline requirement form during meeting (show form, client fills) — later.

## Feature matrix (✅ have / ◐ partial / ❌ missing)

| Feature | Dupl | Sarvam | Otter | Tavus | Anam | AI Twin |
|---|---|---|---|---|---|---|
| Face+voice clone | ✅ | ❌ | ❌ | ✅ | ✅ | ◐ planned |
| Listen/participate modes | ✅ | ◐ | ◐ | ◐ | ◐ | ✅ new |
| Pre-meeting brief | ✅ | ❌ | ✅ | ◐ | ❌ | ✅ new |
| Owner whisper/escalation | ✅ | ◐ transfer | ❌ | ◐ | ❌ | ✅ new logic |
| Follow-up draft | ◐ | ❌ | ✅ | ❌ | ❌ | ✅ new |
| Telugu/Hindi/English switch | ❌ | ✅ | ◐ | ◐ | ◐ | ✅ |
| Approved-knowledge guardrails | ◐ | ◐ | ❌ | ◐ | ◐ | ✅ |
| Consent-first + disclosure | ◐ | ◐ | ❌ lawsuit | ◐ | ✅ | ✅ |
| Calendar auto-join | ✅ | ❌ | ✅ | ✅ | ✅ | ❌ later |
| Meeting memory/search | ◐ | ◐ | ✅ | ✅ | ❌ | ◐ notes |
| Perception/emotion | ❌ | ❌ | ❌ | ✅ | ◐ | ❌ later |
| Inline forms/UI | ❌ | ❌ | ❌ | ◐ | ❌ | ❌ later |
| INR transparent pricing | ❌ | ✅ | ❌ | ❌ | ❌ | ✅ planned |

## Prioritised implement list

Now (no credits): ✅ meeting modes + escalation + brief + follow-up draft (this change);
wire modes into studio UI + agent prompt; requirement-form template for discovery.
Next (low credit): own face/voice clone blind test (Anam/Beyond free, Simli custom);
calendar invite parsing → auto brief; meeting memory search over encrypted notes;
WhatsApp follow-up send (approved template, owner confirms).
Later (paid/gated): native Zoom/Meet/Teams join (Recall-style or OBS validated);
perception escalation; Sarvam Telugu STT/TTS evaluation; inline forms; CRM sync
(HubSpot/Zoho); concurrency/multi-tenant SaaS.

## Win thesis
Nobody combines: disclosed representative + Telugu/Hindi/English code-switching +
approved-knowledge guardrails + requirement capture → proposal follow-up + INR pricing
for Indian agencies. Dupl is waitlist + $99; Sarvam has no face; Otter has consent
lawsuit and no presence; avatar vendors sell a face, not a client-discovery system.
Prove in 10 supervised meetings before SaaS scale.

Sources: dupl.app + terms/privacy; Sarvam pricing via talksorted/kesy/frontagestudios
(Dec 2026); Otter reviews handpickedai/litmustools/whatsthestack; avatar comparisons
beyondpresence.ai, heygen.com, realtimeavatar.ai, meetcody.ai, docket.io, tavus.io.
ChatGPT discussion: pending parent browser session (subagent has no live browser).
