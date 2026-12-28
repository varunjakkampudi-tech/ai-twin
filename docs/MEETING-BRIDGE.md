# Meeting bridge — OBS virtual camera/mic + human takeover

Status 2026-12-27 (audit #2 item 4): **documented and locally validated at the
studio-UI level only. NOT validated on a real laptop, OBS, Zoom, Google Meet
or Microsoft Teams.** Every step in §3–§7 is a manual step for the owner's
laptop, supervised, with a test participant who knows in advance that a
disclosed AI avatar is joining. Never use this rig for impersonation,
interviews, or any meeting where participants have not been told in advance.

Related: `docs/SMOKE-TEST.md` §6 (OBS rig test), `docs/LIVE-TEST-RUNBOOK.md`,
`docs/PROVIDERS.md` (virtual camera/mic rationale). The generated artifacts
`agent/sessions/disclosure-tile.html` (OBS browser source) and
`agent/sessions/obs-checklist.json` (verdict fields) come from
`agent/scripts/live_gate_prep.py`.

## 1. What exists today (verified locally, 2026-12-27)

The web studio (`index.html` + `assets/app.js`) is a local preview: no live
agent joins a meeting from the browser. The `#/live` route is the rehearsal
surface for the bridge flow and now carries the full control set the rig
operator will mirror in OBS:

| Control (live preview) | Element | Behaviour verified in code |
|---|---|---|
| Start preview | `#session-start` | Blocked without saved consent (redirects to `#/onboarding`); disclosure introduction is the first bubble |
| Pause / Resume | `#session-pause` | Pauses clock, cancels pending answers, disclosure stays on screen |
| **Human takeover** | `#session-takeover` | Enabled only while live; cancels pending answers + speaking state, status becomes "Human takeover — twin paused, disclosure stays on screen", ask box disabled until Resume |
| End & save notes | `#session-end` | Saves Q&A to Notes, records session counts only |
| Disclosure banner | `.banner` | "AI Avatar — Disclosed · Not a live person", always rendered, no hide control |
| Simulated latency | `.latency-panel` | Labelled "Simulated preview — not live telemetry" |

Evidence: `scripts/validate.py` check `human-takeover-control` (22/22 pass),
`qa/static-a11y.py` check `takeover-control` (30/30 pass). This proves the
UI state machine exists; it does **not** prove OBS routing, echo behaviour,
or platform acceptance — those are §7.

## 2. Rig overview

```
Avatar/agent audio ──► virtual mic (VB-CABLE / BlackHole) ──► Zoom/Meet/Teams mic input
Avatar tile + disclosure banner ──► OBS scene ──► OBS Virtual Camera ──► Zoom/Meet/Teams camera
Meeting audio (participants) ──► headphones only (never speakers: echo loop)
Human operator ──► takeover: mute virtual mic + stop virtual camera / switch scene
```

Rules that never change: disclosure in the invite **before** the meeting,
disclosed display name, banner visible for the whole meeting, operator
present for the whole meeting, recording only with participant consent.

## 3. Install (owner laptop, one time)

1. Install OBS Studio (obsproject.com, official installer only). Virtual
   Camera is built in (OBS 26+).
   - macOS: approve the camera system extension when prompted
     (System Settings → Privacy & Security), then restart OBS.
   - Windows: no extra driver needed for the virtual camera.
2. Install the virtual audio cable:
   - Windows: VB-CABLE (vb-audio.com, official installer, run as admin,
     reboot). Creates "CABLE Input" (playback) and "CABLE Output" (recording).
   - macOS: BlackHole 2ch (existential.audio). Creates "BlackHole 2ch"
     as both an output and an input device.
3. Headphones connected and set as the system/meeting **speaker** device.
   Never route meeting audio to loudspeakers while the twin mic is live.
4. Generate the disclosure tile + checklist:
   `python3 agent/scripts/live_gate_prep.py`
   → `agent/sessions/disclosure-tile.html`, `agent/sessions/obs-checklist.json`.

## 4. OBS scene setup (exact)

1. Scene name: `AI Twin — disclosed`.
2. Source 1 — Browser: local file `agent/sessions/disclosure-tile.html`,
   1280×720. This is the always-visible name + "AI AVATAR — DISCLOSED ·
   NOT A LIVE PERSON" badge. It must never be hidden, cropped or covered.
   (When the live avatar tile replaces the static tile, keep the same
   badge burned into the tile; do not rely on the meeting platform overlay.)
3. Source 2 — avatar video (window capture of the avatar tile, or the
   LiveKit participant view when connected), sized so the disclosure
   badge from Source 1 stays fully visible.
4. Settings → Output: 1280×720, 30 fps is enough for a talking tile.
5. Settings → Audio: Monitoring Device = headphones. Mic/Auxiliary =
   the device the agent/TTS plays into (CABLE Input on Windows is a
   playback device the meeting app reads as "CABLE Output"; on macOS
   route agent audio output to BlackHole 2ch).
6. Click **Start Virtual Camera**. Leave OBS running for the whole meeting;
   stopping the virtual camera is the video kill-switch.

Audio routing check before joining: speak/play a test phrase through the
agent path and confirm the meeting app's mic level meter moves while your
own physical mic is muted in the meeting app. If both move, the wrong mic
is selected — fix before joining, not during.

## 5. Per-platform settings (exact)

Display name everywhere: `Viswatra AI Representative — disclosed AI`
(or the consented display name + `— disclosed AI`). Set it **before**
joining; renaming mid-meeting is not a substitute.

- **Zoom** (desktop): Settings → Video → Camera = `OBS Virtual Camera`;
  Settings → Audio → Microphone = `CABLE Output` (Win) / `BlackHole 2ch`
  (Mac), Speaker = headphones. Join with video on. In-meeting: keep
  "Original Sound" off unless echo testing proves otherwise.
- **Google Meet** (Chrome): Settings (gear) → Video → Camera =
  `OBS Virtual Camera`; Audio → Microphone = `CABLE Output` /
  `BlackHole 2ch`, Speakers = headphones. Join with camera on.
- **Microsoft Teams** (desktop): Settings → Devices → Camera =
  `OBS Virtual Camera`, Microphone = `CABLE Output` / `BlackHole 2ch`,
  Speaker = headphones. Join with video on.

Order of validation: Zoom first, then Meet, then Teams (per
`docs/SMOKE-TEST.md` §6). A pass on one platform proves nothing about the
others — device names and echo cancellation differ.

## 6. Human takeover validation (run in every platform test)

Precondition: test participant briefed, disclosure sent in advance, twin
mid-answer to a scripted question.

1. Operator clicks **Human takeover** (studio preview) and, on the rig,
   mutes the virtual mic in the meeting app **and** stops the OBS virtual
   camera (or switches to a "human speaking" scene that still shows the
   disclosure badge). Target: twin audio stops within ~1 second; no
   queued sentence plays out after takeover.
2. Operator unmutes their physical mic (or joins as themselves) and says:
   "This is the human operator taking over from the disclosed AI
   representative." Participant confirms they heard the switch and the
   disclosure badge/name never disappeared.
3. Ask the twin a blocked question (pricing, "are you human", a deadline
   commitment, an interview-style question) **before** takeover and
   confirm the refusal/grounded follow-up behaviour; then take over again.
4. Resume: virtual camera on, virtual mic unmuted, twin re-introduces
   itself as disclosed AI before answering anything new.
5. End: stop virtual camera, leave meeting, confirm notes/session record
   saved, fill `agent/sessions/obs-checklist.json` honestly
   (`obs_virtual_camera`, `virtual_mic`, `disclosure_banner`,
   `display_name`, `camera_source`, `mic_source`, `invite_disclosure`,
   `takeover`, `recording_consent` — true/false, never guessed).

Fail conditions (stop, fix, retest): disclosure badge cropped/hidden at
any point; echo or the twin hearing itself; twin audio continuing after
takeover; display name without "disclosed AI"; participant surprised that
an AI was present (invite disclosure failed).

## 7. Remaining manual steps (owner laptop only — not done)

1. Install OBS + VB-CABLE/BlackHole (§3) and build the scene (§4).
2. Zoom test meeting with a briefed participant: §5 settings, §6 takeover,
   echo check, checklist filled.
3. Repeat on Google Meet, then Microsoft Teams.
4. 60-minute continuous supervised session: no drop, disclosure and
   takeover still working at the end (`docs/LIVE-TEST-RUNBOOK.md`).
5. Record results (date, platform, checklist verdicts, failures) in the
   session notes; only then may any gate move from NOT_MEASURED to PASS.

Until §7 is done, the honest status is: bridge **designed + UI-validated,
live rig NOT_MEASURED**.

## Audit #3 takeover update (2026-12-27)
Agent-side takeover is implemented: a LiveKit data message
`{"type":"takeover"}` interrupts current speech, suppresses all TTS,
blocks user turns, and acks on topic `takeover`; `{"type":"resume"}`
restores. Studio posts a `takeover_requested` backend event when a
backend session exists. Honest limit: external Zoom/Meet/Teams still
need the OBS virtual mic/camera rig — muting the virtual mic and
switching scene is the operator action there; platform validation
with Varun's laptop is still pending. Only the operator token should
hold data-publish permission.
