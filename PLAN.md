# Implementation plan

1. ✅ Phase 1 web app (done 2026-12-24, internal 95% / overall ~40%):
   landing, 3-check consent onboarding, studio dashboard, meeting prep with
   disclosure-message generator, live session preview (persistent disclosure
   banner, knowledge-base Q&A with policy guards, latency breakdown vs 1s
   budget, notes capture), notes/requirements/action items with `.md` export,
   script editor with professional templates, knowledge base, local render
   queue, settings/provenance/revoke-and-delete, responsive + a11y,
   CI/validate, desktop + mobile screenshots for all 10 routes.
   Remaining Phase 1 polish: visual-regression diff against all 10 Stitch
   screens.
2. ⏳ Phase 2 provider pilot (owner approved Simli ~$10/mo 2026-12-24):
   agent pipeline scaffold built in agent/ (LiveKit Agents + Simli face +
   Deepgram STT + Cartesia TTS, guardrails, knowledge, notes, latency and
   cost caps, unit tests). Next: accounts/keys, opt out of provider model
   training before any likeness upload, supervised OBS virtual camera +
   virtual mic rig into Zoom/Teams/Meet, measure real latency from India
   against the ≤1s median target. See docs/PROVIDERS.md, agent/README.md.
3. Backend: auth (email OTP), encrypted media storage, consent ledger, audit
   log, render jobs, signed share links, deletion SLA.
4. Desktop app: virtual camera/mic for Zoom/Teams/Meet, calendar-scheduled
   meetings only, participant pre-disclosure, persistent banner, host
   kill-switch. Browser extension for quick controls after that.
5. Phone calls: SIP-based calling with TRAI/DPDP compliance check.
6. Launch gates: legal/privacy review, abuse tests, provenance verification,
   Lighthouse >90, final external audit only at launch, production domain
   only when complete (standalone until then). See docs/DEPLOY.md.

Locked 2026-12-23: desktop first, web->virtual cam/mic Zoom/Teams/Meet->extension, disclosed Viswatra AI rep, notes/requirements, latency 500ms-1s.
