# Native bot join — research + decision (2026-12-27)

Goal: AI Twin joins a client Meet/Zoom/Teams link by itself (no operator laptop),
as a **disclosed** AI representative. Face/voice clone stays final step.

## Validation meeting created
- Google Meet, 2026-12-28 11:00–12:00 IST, organiser only:
  https://meet.google.com/xxx-xxxx-xxx (placeholder — the real link is
  shared privately, never committed to this repo)
- Purpose: OBS-rig validation first (free, operator-controlled).

## Options

| Route | How it joins | Cost (checked 2026-12-27) | Consent / platform risk | Verdict |
|---|---|---|---|---|
| OBS rig (now) | Operator laptop, virtual camera/mic | ₹0 | Host admits a named participant; lowest risk | **Use for validation + pilot** |
| Recall.ai bot | Managed bot participant, output media (avatar A/V in), real-time WS | $0.50/recording-hr, first 5 hrs free; transcription +$0.15/hr; GPU/output bots +$1/hr; storage free 7 days | Visible bot; Teams lobby/admin block possible; Meet host admit; Zoom OBF rules handled by vendor — verify in writing | **Best native route; trial after OBS proof, payment gate** |
| Meeting BaaS | Managed bot, streaming in/out | ~$0.35–0.50/token-hr + streaming tokens; plan fees for limits | Same lobby/admin risks | Backup quote |
| LiveKit SIP | Phone/SIP participant into LiveKit room | Build free 1,000 agent min; SIP ~$0.003–0.004/min own trunk | Audio-only into our room; does **not** join Meet/Zoom/Teams video | Phone-call phase, not meeting join |
| LiveKit egress | Records/streams our LiveKit room out | Recording ~$0.005/min after allowance | N/A | Evidence/recording only |
| Zoom Meeting SDK / RTMS | Native Zoom app; OBF token, authorised user present | RTMS paid; SDK app review | Bot leaves when authorising user leaves; notetakers steered to RTMS | Later, Zoom-only |
| Google Meet API | REST/Add-ons; Media API shuts down 2027-01-15 | — | No live media route; add-ons must not invite bots | Not viable for live join |
| Teams Graph / media SDK | Azure app, Calls.JoinGroupCall.All, Windows media bot | Azure + M365 admin | Tenant admin policy can block detected bots; lobby default | Enterprise later only |

Sources (Dec 2026): Recall/Meeting BaaS pricing roundups, LiveKit pricing,
platform bot-rule analyses (Teams ExternalBotAccessMode, Zoom OBF from
2026-03-02, Meet Media API shutdown 2027-01-15). Re-verify on vendor pages
before any payment; INR billing/GST unconfirmed for bot vendors.

## Consent rules (non-negotiable)
1. Organiser consent before bot joins; display name "AI Representative - disclosed AI".
2. Spoken disclosure in first 30s; recording/notes consent; stop on refusal.
3. No impersonation, no interviews, no pricing/deadline commitments.
4. Human takeover + kill switch; data deletion/retention per DPDP pack.

## Implemented overnight
- `agent/src/meeting_link.py` — parse Meet/Zoom/Teams link → join plan + gates.
- Backend `POST /v1/meeting-link` (auth) → join plan (+ pre-brief from invite text).
- Studio meeting form: paste link → join-plan preview, saved with meeting.
- `scripts/windows/obs-rig-check.ps1`, `obs-rig-start.ps1`.

## Remaining (needs Varun laptop, ~1 hr)
Install OBS + VB-CABLE, run rig check, join the validation Meet link (shared privately) as operator,
6-turn en/te/hi script, takeover test, participant-view evidence. Then Zoom,
then Teams. Native Recall trial only after that + Muse/ChatGPT payment gate.
