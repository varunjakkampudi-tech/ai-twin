# Viswatra AI Twin — Provider Research (Phase 2/3)

Researched 2026-12-24. No account created, no money spent. Prices are USD list
prices read from vendor pages via the sources cited at the end; several were
cross-checked against independent comparisons dated Oct–Dec 2026. This market
changes monthly — **re-confirm price, session cap and terms in the checkout
before any payment.**

Product constraints driving every judgement below: disclosed Viswatra AI
representative (never impersonation, never interviews), desktop-first,
Zoom/Teams/Google Meet, professional client talk, notes/requirements/plan
saved in our app, natural face, 500ms–1s response target, India-based buyer,
no spend without Varun's approval.

**How to read latency claims:** vendors measure different clocks (render only,
time-to-first-frame, full reply). They are *vendor claims*, not comparable.
Independent Oct 2026 measurements of full pipelines found **1.2–1.9s median
reply** and 3.5–9.8s time-to-first-frame in one Pipecat benchmark — far above
headline claims. Plan for ~1s median with an optimised own pipeline; do not
promise clients sub-second until we measure it ourselves from India.

## 1. Avatar providers compared

| Provider | Real-time mode | Claimed latency (vendor) | Entry price / unit | Session cap (entry paid) | API / SDK |
|---|---|---|---|---|---|
| **Simli** | Face only — we send TTS audio, lip-synced video back (1366×768) | ~150ms audio→video (avatar leg only) | Free 50 min/mo; Hobby **$10/mo, 1,000 min** (~$0.01/min); Pro $49/5,500; Scale $249/27,500 | ~60 min default (`maxSessionLength` 3600s) | JS + Python SDKs, LiveKit + Pipecat plugins |
| **HeyGen LiveAvatar** | LITE = face only (own agent); FULL = hosted STT+LLM+voice. Replaced Interactive Avatar (sunset 31 Mar 2026) | <300ms median time-to-first-frame | Free 10 credits; Essential **$99/mo, 1,100 credits**; Business $475/6,000. 1 credit/min LITE, 2/min FULL → ~$0.08–0.095 LITE, ~$0.16–0.19 FULL | 20 min Essential, 60 min Business | Web SDK, LiveKit/Pipecat/Agora, ElevenLabs/Cartesia/OpenAI Realtime/Gemini Live in LITE |
| **Tavus (CVI)** | Full conversational platform: perception (Raven), turn-taking (Sparrow), rendering (Phoenix-4.5); Echo/LiveKit mode = face on own pipeline | "134ms" render model, "~600ms" reply — clocks undefined | Free ~20 min; Starter **$22/mo, 60 min**, no overage; Builder $59/175 min then $0.35/min; Growth $397/1,300 then $0.31; Business $975/4,000 then $0.26. 30s minimum/conversation. LLM+TTS+WebRTC included in CVI minutes | ~10 min Starter, 15 min Builder, 60 min Growth+ (sources conflict 5 vs 10 on Starter — verify) | REST, React cvi-ui, LiveKit (Py+Node), Pipecat, Agora, Daily rooms |
| **Anam** | Full pipeline or face layer (audio passthrough / LiveKit / Pipecat); Cara-4.1 Express, 25fps, avatar from one photo, 70+ languages | 1.24s median full-pipeline reply in Anam's own Oct 2026 benchmark (honest clock: end of user speech → avatar starts); ~180ms server-side claim elsewhere | Free 30 min (watermark, no commercial use); Starter **$12/mo, 50 min** then $0.16/min; Explorer $49/250 then $0.14; Growth $299/2,000 then $0.12; Pro $999/8,000 then $0.11. Billed per second of session, idle included | 5 min Starter, 10 min Explorer, 2h Growth+ | JS + Python SDKs, REST/OpenAPI, LiveKit + Pipecat |
| **D-ID (Agents / V4 Expressive)** | End-to-end agents (LLM + RAG + memory) or LiveKit plugin (V4 avatars only); also async video | "End-to-end response below 500ms", core model <120ms (clock undefined) | API Build **$18/mo** ($14.40 annual) up to 32 streaming min; Launch $50 ($35 annual) up to 90; Scale $198 ($138.60 annual) up to 400. 0.25 credits/15s, rounds up, no rollover. Studio plans separate; watermark removal needs Advanced ($196/mo, $108 annual) | Not published for self-serve API | REST, Agents SDK, embed, LiveKit plugin; no Pipecat service |

### Consent, provenance, retention (the part that protects Varun)

- **HeyGen** — strongest published consent flow: video Digital Twin needs an
  on-camera consent clip (reading text + code) from the depicted person,
  face-geometry match against training footage; photo avatars have **no**
  consent step (our record to keep). Biometric notice: face geometry/voiceprint
  only with explicit consent, withdrawable. Deletion target 72h, backups 60
  days. Below Enterprise, content may train models unless we email
  privacy@heygen.com to opt out (avatar biometrics only with separate
  consent). Invisible watermark/provenance metadata committed (EU AI Act);
  **visible disclosure label is still ours to add** — which matches our design.
  SOC 2 Type II, GDPR/CCPA listed. US (AWS) hosting.
- **Tavus** — Acceptable Use Policy requires explicit informed consent;
  custom replica needs a consent script read on camera; depicted person can
  ask Tavus directly for removal. Weak spot: self-serve tiers may train on
  customer content (privacy policy/terms), no self-serve opt-out toggle
  documented; zero-data-retention and no-training are Enterprise terms.
  Conversation logs up to 90 days; biometric face/voice until purpose met or
  2 years after last interaction. SOC 2 Type II, GDPR DPA, HIPAA BAA
  (Enterprise).
- **D-ID** — Studio custom avatar: spoken consent with one-time passcode,
  face match; voice clone consent at recording start. Biometric data stated
  **not** used for model training; API data erased ≤24h (Agents ≤72h) unless
  set to persist; Studio data until we delete. SOC 2 + ISO 27001/42001 etc.
  listed in Trust Center. Hosted AWS Oregon, USA.
- **Simli** — consent is contractual: customers must hold consent of people
  shown. **Avatar uploads are used to improve models by default** unless we
  opt out in account settings/email; opt-out removes data from training sets
  within 30 days; deleting an avatar alone does not. Zero data retention is
  Enterprise. → Day-one action if chosen: opt out before uploading anything.
- **Anam** — default retention: session recordings + transcripts 30 days
  (recording disableable per session), metadata permanent. Zero Data
  Retention is Enterprise; in LiveKit/Pipecat/audio-passthrough mode Anam
  receives face-generation audio only, no conversation content. SOC 2 Type
  II, HIPAA listed. Embed watermark until Explorer plan.

None of these replaces our own layer: persistent on-screen "AI Avatar —
Disclosed" banner, participant pre-disclosure in the invite, consent ledger
and revoke/delete in our app. C2PA/machine-readable marking is emerging
(EU AI Act Art. 50 duties from Aug–Dec 2026) but a live meeting tile cannot
carry visible provenance metadata — the banner + spoken disclosure does that
job. Never rely on a vendor watermark we paid to remove.

### Meeting integration per provider

No avatar vendor joins Zoom/Teams/Meet as a first-class participant on
self-serve plans. Tavus marketing mentions Meet/Zoom/Teams joining (via
Daily/bot-style paths — verify exactly how, and under whose account, before
believing it). The reliable paths are ours to build (Section 3): virtual
camera/mic from the desktop app, or a meeting-bot API. All five plug into
LiveKit Agents, which is the key architectural fact: **build our agent once
on LiveKit, swap the face provider by config.**

## 2. Voice stack (STT / LLM / TTS) for latency

Modular pipeline (our control of notes, guardrails, disclosure, cost) beats
speech-to-speech on price and auditability; speech-to-speech can win raw
latency but bills re-read conversation history and hides the transcript we
need for notes/requirements.

| Layer | Option | Price (list) | Latency claim |
|---|---|---|---|
| STT | Deepgram Flux (turn-aware) | $0.0065/min promo ($0.0077 list); Nova-3 $0.0048/min | streaming partials, <150–220ms |
| STT | Cartesia Ink-2 | ~$0.0065–0.0117/min by plan | streaming |
| TTS | Cartesia Sonic 3.6 | ~1 credit/char, ~750–800 credits/spoken min; plans $5/$49/$299 → ~$0.03–0.04/spoken min | 40–95ms time-to-first-audio |
| TTS | ElevenLabs Flash/Turbo | $0.04/1k chars → ~$0.032/spoken min | ~75ms first audio |
| TTS | Deepgram Aura-2 | $0.030/1k chars → ~$0.024/spoken min | 106–313ms |
| Hosted agent | ElevenLabs Agents | $0.08/min + LLM | measured ~1.0–1.3s median reply (independent) |
| Hosted agent | Cartesia Managed Agents | $0.03/min + LLM | — |
| Speech-to-speech | OpenAI gpt-realtime (full/mini) | audio tokens $32/$64 per 1M in/out (mini $10/$20); effective ~$0.02–0.12/min, cache-dependent, rises on long calls | measured ~1.0–1.5s median first sound (independent, Oct 2026) |
| Orchestration | LiveKit Agents (Apache-2.0) + LiveKit Cloud | Build free (1,000 agent-min); Ship $50/mo (5,000 min, then $0.01/min); Scale $500/mo. Self-host = $0 licence | Mumbai agent region + India SIP endpoint documented; SIP third-party $0.004/min (Ship) + carrier |

Telugu/Indian-English check is mandatory before committing: Deepgram
Nova-3 multilingual, Cartesia (44 languages), ElevenLabs and Anam (70+)
all claim broad coverage — accuracy on Indian English + Telugu names must be
tested with our own sample audio on free tiers.

## 3. Getting into Zoom / Teams / Meet

### A. Desktop virtual camera + virtual mic (recommended Phase 2)

Our app renders the avatar; OBS-style virtual camera feeds Zoom/Teams/Meet
as "camera", a virtual audio cable feeds TTS as "microphone". Meeting audio
is captured locally (system audio loopback) for STT + notes.

- Pros: works on all three platforms today, joins as Varun's own signed-in
  participant (no bot-detection problem), disclosure banner burned into the
  video tile, kill-switch = stop virtual cam. Free: OBS Virtual Camera
  (built in since OBS 26; macOS needs one-time camera-extension approval),
  VB-CABLE (Windows) / BlackHole (macOS) for audio. 720p30 is enough —
  meeting apps downscale anyway.
- Cons: Varun's machine must be on and in the meeting (fine for Phase 2
  supervised use); audio routing is fiddly (virtual cam carries video only,
  echo/feedback risk if desktop audio is monitored back); some corporate
  Teams installs block unsigned virtual devices; custom Electron/Tauri app
  must ship signed virtual-device drivers per OS — real work, Phase 3.
  Start with OBS + cable as the supervised pilot rig, productise after.
- Policy: presenting a disclosed AI avatar as your own camera feed is a
  user choice; still disclose in invite + name tile ("Viswatra AI
  Representative — disclosed AI") + spoken opening line. Recording/notes
  consent duties still apply (host consent, participant notice).

### B. Meeting-bot API (Recall.ai class) — Phase 3, unattended joining

Recall.ai: bot joins Zoom/Meet/Teams/Webex/Slack, $0.50/recording-hour
(first 5h free), transcription +$0.15/hr or bring-your-own, can stream
audio/video **into** the call (GPU bots +$1/hr) — the building block for an
avatar participant without Varun's laptop. LiveKit/Pipecat/OpenAI/
ElevenLabs agent integrations announced Nov 2026. Daily/LiveKit rooms only
help if the client meets in *our* room, not theirs.

- Policy risk is real and rising: Teams sends detected external bots to the
  lobby by default and admins can auto-block them; Meet queues risky join
  requests for host approval; Zoom requires bots in other companies'
  meetings to be tied to an authorised user who is present (OBF, enforced
  Mar 2026) and steers notetakers to RTMS. A disclosed, invited bot with
  host approval is legitimate; an uninvited one will increasingly not get
  in. Design for host-approved joining only, never stealth.
- Extra cost is trivial (~$0.008–0.025/min) next to avatar minutes; the
  cost is trust/policy, not money.

### C. Phone calls (future)

LiveKit SIP + Indian carrier trunk (Exotel/Plivo/Twilio/Telnyx): LiveKit
third-party SIP $0.004/min + carrier rate; LiveKit's own numbers are
US-only inbound. India outbound AI calling has TRAI/DPDP duties (AI-call
pre-declaration reported Sep 2026) — legal check before any dialling.
Voice-only twin needs no avatar provider, so this reuses the same agent.

## 4. Open-source / self-host

- **LiveKit Agents + Pipecat** (Apache-2.0/BSD): orchestration, turn
  detection, interruption handling — adopt regardless of face provider.
- **MuseTalk** (MIT): real-time lip-sync, 30fps+ on V100-class GPU,
  ≥8GB VRAM streaming; first-frame ~300–600ms expected on modern GPU.
  Quality is lip-region inpainting on a reference video, not a full
  expressive head. **SadTalker** (Apache-2.0): expressive head motion from
  one photo but batch-oriented, ~0.8–1.5s+, not truly streaming.
  LivePortrait/Wav2Lip similar offline class.
- Verdict: self-hosting the renderer only wins on data-residency, not cost
  (hosted face is $0.01–0.19/min; a 24/7 GPU costs more than our entire
  pilot usage) and not quality. Keep as Phase 4 option if a client demands
  India-hosted biometrics. Self-host LiveKit/agent logic from day one —
  that's where our IP and client data live.

## 5. Cost model (estimates, our recommended stack)

Assumptions: Simli Hobby $10/mo (1,000 face-min) + LiveKit Cloud free tier
(1,000 agent-min) + Deepgram Flux STT $0.0065/meeting-min + Cartesia Sonic
~$0.03/spoken-min with avatar speaking ~50% ($0.015/meeting-min) + fast LLM
~$0.005/meeting-min. Voice+agent ≈ **$0.027/meeting-min** on top of the
$10 plan. Excludes GST/forex (Section 6), Varun's time, and any bot API.

| Meeting minutes/mo | Simli stack (primary) | HeyGen LiveAvatar LITE fallback ($99 plan + same voice) | Tavus Growth (only tier with 60-min sessions) | Anam Growth (2h sessions) |
|---|---|---|---|---|
| 10 | ~$10.30 (or $0 on free tiers) | ~$99.30 | $397 | $299 |
| 50 | ~$11.40 (Simli free tier exactly covers face) | ~$100.40 | $397 | $299 |
| 200 | ~$15.40 | ~$104.40 | $397 | $299 |

The lesson: **session-length caps, not per-minute rates, set the real price.**
Simli and D-ID are the only self-serve options without a short cap; D-ID's
minute pool (≈$0.50–0.56/min effective, watermark rules) makes it poor
value despite the $18 entry. HeyGen/Tavus/Anam become reasonable only at
their $99–$397 tiers. At pilot volume (≤200 min/mo) the whole stack costs
less than one client meeting is worth — quality and trust, not price,
should trigger an upgrade.

## 6. India payment practicality

- All five bill in USD by card. Indian cards: enable international
  transactions; recurring foreign charges often fail under RBI e-mandate
  rules (mandate registration with AFA, ₹15,000/transaction no-AFA limit,
  24h pre-debit notice) because foreign checkouts don't implement the flow.
  Pay-as-you-go credit top-ups fail far less than subscriptions — prefer
  them where offered; keep a backup card.
- GST: foreign SaaS/AI services attract 18% IGST — charged by the vendor
  under OIDAR if unregistered recipient, or self-assessed under reverse
  charge if Viswatra is GST-registered (ITC then claimable). Budget
  **+18%** until the actual invoice proves otherwise, plus ~2–3.5% card
  forex markup (+GST on the markup). Effective pilot cost at 200 min:
  ~$15.40 → ~₹1,460 at ₹95/$ → ~₹1,770 with GST+forex. Estimate only;
  confirm with CA once GST registration is active (currently on hold).
- No vendor above publishes INR/UPI billing found in this research —
  treat USD card as the only route until checkout proves otherwise.

## 7. Latency budget to ≤1s (median reply, end of client speech → avatar speaking)

| Stage | Budget | How |
|---|---|---|
| Endpointing / turn detection | 150–250ms | Flux turn-aware STT / LiveKit turn model; don't wait for long silence |
| STT finalisation | 50–150ms | Streaming partials; start LLM on partial + endpoint signal |
| LLM first token | 200–350ms | Small fast model, short system prompt, cached context, Mumbai/Singapore region |
| TTS first audio | 40–95ms | Cartesia Sonic streaming, sentence-chunked |
| Avatar first frame | ~150ms (Simli claim) | Face-only renderer, pre-warmed session |
| Network + virtual cam + meeting encode | 100–250ms | Wired connection, 720p30, same-region everything |
| **Total** | **~700–1,150ms** | Median ≤1s is achievable; p90 will exceed it. Measure from Hyderabad/Bhimavaram before promising. |

Tricks that matter more than provider choice: pre-warm the avatar session
before the client joins, stream LLM→TTS→avatar in chunks (never wait for
full sentences), keep replies short, use a disclosed thinking
backchannel ("One moment — checking that") only if it doesn't feel fake,
and put the agent in the closest region. 0 lag is not possible; ~1s with
natural turn-taking feels professional.

## 8. Recommendation

**Primary (Phase 2 pilot): LiveKit Agents (own pipeline) + Simli face +
Deepgram Flux STT + Cartesia Sonic TTS + fast LLM, delivered via OBS
virtual camera/mic on Varun's desktop, supervised.**
Why: only option combining ~60-min sessions, $10/mo entry, ~150ms avatar
leg, LiveKit plugin, and full control of transcript/notes/guardrails/
disclosure in our app. Opt out of Simli model training before any upload;
use a stock/template avatar first, custom likeness only after consent
ledger + visual quality gate pass.

**Fallback (quality upgrade, same pipeline): HeyGen LiveAvatar LITE**
($99/mo Essential; 20-min session cap is the constraint — Business $475
for 60-min). Swap is a LiveKit plugin change, not a rebuild. Trigger:
Simli face fails Varun's premium visual check on a real client-style call.

**Premium Phase 3 candidate: Tavus** — best perception/emotion claims and
meeting-join story, but $397/mo Growth is the first tier that fits a
60-min client meeting, and self-serve training terms need an Enterprise
conversation first. Revisit when client revenue covers it. Anam is the
honest-latency runner-up ($299 Growth) if Tavus terms don't work. D-ID:
not recommended (effective $/min, watermark, shared minute pool).

## 9. Approval needed from Varun before any spend

Nothing below happens without explicit approval naming the item:

1. **Free-tier evaluation (₹0, needs approval to create accounts + upload
   any likeness):** Simli free (50 min), LiveKit Cloud free, Deepgram/
   Cartesia free credits, HeyGen LiveAvatar free (10 credits, watermark),
   Anam free (30 min, watermark). Test: Indian-English + Telugu-name STT,
   face quality, measured latency from India, interruption handling.
2. **First paid step (~$10/mo + usage, ~₹1,200–1,800/mo all-in):** Simli
   Hobby + Deepgram/Cartesia pay-as-you-go with hard spend caps. Card with
   international transactions enabled; expect GST/forex on top.
3. **Custom avatar of a real person:** recorded consent + identity check +
   training opt-out confirmed, before upload. Stock avatar until then.
4. **Any $99+ tier (HeyGen/Tavus/Anam), bot API (Recall.ai), GPU hosting,
   or phone/SIP:** separate approval with client-revenue justification.

## 10. Roadmap

- **Phase 2 (pilot, supervised):** LiveKit agent + Simli + voice stack;
  OBS virtual cam/mic rig; disclosure banner + invite pre-disclosure;
  notes/requirements/plan auto-saved to the web app; latency + quality
  measured on internal calls, then one friendly client call.
- **Phase 3 (productise):** signed desktop app (Tauri/Electron) with own
  virtual camera/mic drivers, one-click join, kill-switch, consent
  ledger; host-approved bot joining (Recall.ai) for unattended scheduled
  meetings; HeyGen/Tavus quality tier if revenue justifies; phone via
  LiveKit SIP + Indian carrier after TRAI/DPDP legal check.
- **Phase 4 (scale):** multi-client workspaces, per-client knowledge,
  C2PA provenance on recorded outputs, India-region/self-hosted renderer
  (MuseTalk class) only if a client's data-residency demand pays for it.

## Sources (accessed 2026-12-24)

Avatar pricing/latency: https://zian.ai/talking-face-api-voice-agent/ ·
https://www.liveavatar.com/real-time-avatar-api ·
https://talking-avatar.dev/compare/heygen-liveavatar ·
https://anam.ai/llms.txt · https://www.simli.com/ ·
https://facemode.io/blog/interactive-avatar-apis-compared ·
https://www.heygen.com/blog/best-real-time-ai-avatar-platforms ·
https://www.forasoft.com/blog/article/ai-chatbot-video-integration ·
https://webrtc.ventures/2026/10/real-time-ai-avatar-pipecat-interruption-comparison/
Consent/privacy: https://www.heygen.com/biometric-privacy-notice ·
https://www.pryv.ai/ai-tools/compare/tavus-vs-heygen ·
https://www.d-id.com/blog/enterprise-teams-ai-video-platforms/ ·
https://www.simli.com/legal/privacy-policy · https://anam.ai/blog/zero-data-retention ·
https://anam.ai/docs/security/privacy
Voice/LiveKit: https://www.zian.ai/cartesia-vs-deepgram/ ·
https://thebenchmarque.com/articles/2026-12-09-realtime-voice-ai-audio-licensing-cliff-elevenlabs-cartesia-suno-udio ·
https://cozzo.io/guides/openai-realtime-api-alternatives ·
https://ecorpit.com/ai-voice-agent-platforms-vapi-retell-bland-livekit-2026/ ·
https://www.samcomtechnologies.com/blog/livekit-vs-jitsi-in-2026-architecture-scaling-and-what-each-actually-costs
Meeting access/bots: https://rightaichoice.com/tools/recall-ai ·
https://meetingstack.io/insights/meeting-bot-access-zoom-teams-meet/ ·
https://tryreplay.online/guides/zoom-recording-bot-changes ·
https://obs-versions.com/blog/obs-virtual-camera-guide
Open source: https://sadtalker.ai/open-source-digital-human ·
https://github.com/vellum-ai/meet-join/blob/HEAD/bot/docs/avatar-spike.md
India payments/GST: https://oriz.in/blog/ai/gst-ai-subscriptions-card-mandates-india/ ·
https://www.knowledgesense.in/pay-for-ai-tools-india-upi-inr-2026/ ·
https://afgsaas.allfrontierglobal.com/india/gst-on-saas-in-india/
