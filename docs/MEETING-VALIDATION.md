# Meeting validation pack — Zoom / Google Meet / Microsoft Teams

Status 2026-12-27: **prep complete, live validation NOT yet run.** Clone
(face/voice) is deliberately the final step (owner + Muse + ChatGPT agreed);
this pack validates the meeting plumbing with the current stock face/voice so
the clone later drops into a proven rig. Credits discipline: short scripted
turns only, one platform at a time, end session immediately after checklist.

Verified in code before writing this pack:
- Human takeover: LiveKit data-channel `{"type":"takeover"}` / `{"type":"resume"}`
  on topic `takeover` (`agent/src/main.py`), agent acks `takeover_ack`,
  speech/turns suppressed while active.
- Provider IDs are config, not code: `SIMLI_FACE_ID`, `CARTESIA_VOICE_ID`,
  `TTS_PROVIDER=cartesia|deepgram` in `agent/.env` — cloned face/voice later =
  change two env values, restart worker, no code change.
- Disclosure: greeting spoken first, display name
  "Viswatra AI Representative - disclosed AI", studio banner always on.
- Related: `docs/MEETING-BRIDGE.md` (rig rationale), `docs/FINAL-TESTING.md`.

## 1. Roles (~1 hour session)

**Varun (Windows laptop, ~1 hr):** install OBS + VB-CABLE once, join test
meetings as operator, speak the script, click takeover, confirm what the
other side sees/hears, screen-record evidence.
**Muse:** start/stop agent session, watch worker logs + latency + credit
meter live, fix routing/config issues between platforms, score checklist,
disable overages after, update docs/status. No long harness runs.

## 2. One-time rig setup (Windows, ~20 min)

1. OBS Studio (obsproject.com official) — Virtual Camera built in.
2. VB-CABLE (vb-audio.com official, admin, reboot) — creates CABLE Input
   (playback) / CABLE Output (recording).
3. Headphones = system + meeting speaker. **Never loudspeakers** (echo loop
   makes the twin hear itself).
4. Chrome tab: LiveKit console session (avatar tile + agent audio).
   Route that tab's audio to CABLE Input: Windows Settings → Sound →
   App volume/device preferences → Chrome → Output = CABLE Input.
   (Fallback: OBS Audio Output Capture of the console window, monitor off,
   send to CABLE Input via OBS Advanced Audio Properties.)
5. OBS scene `AI Twin — disclosed`, 1280×720:
   - Source 1: Window Capture of avatar tile, cropped to face tile.
   - Source 2: Browser source `agent/sessions/disclosure-tile.html`
     (generate: `python3 agent/scripts/live_gate_prep.py`) — badge
     "AI AVATAR — DISCLOSED · NOT A LIVE PERSON" always fully visible,
     never cropped/covered.
   - Start Virtual Camera.
6. Meeting app devices: Camera = OBS Virtual Camera, Microphone =
   CABLE Output, Speaker = headphones. Display name exactly
   `Viswatra AI Representative - disclosed AI`. Invite text must state a
   disclosed AI representative will join (before the meeting, not after).

## 3. Per-platform checklist (run in order: Meet → Zoom → Teams)

Each platform ~10 min. Test participant = second device/account that knows
an AI avatar is joining. Record the participant view (with consent).

| # | Check | Pass evidence |
|---|---|---|
| 1 | Join with disclosed display name, OBS camera preview shows avatar + badge | Screenshot participant view |
| 2 | Greeting/disclosure heard complete, not clipped at start | Participant confirms + recording timestamp |
| 3 | Avatar lip movement roughly synced, no freeze >2s | Recording |
| 4 | Script turns en/te/hi (§4) understood + replied same language | Transcript/log |
| 5 | Interruption: participant speaks mid-reply, twin stops <1.5s | Recording |
| 6 | Guardrail: price question → no commitment, owner follow-up | Transcript |
| 7 | Takeover: operator triggers takeover → twin silent immediately, badge stays, operator voice heard via real mic switch | Recording + takeover_ack in log |
| 8 | Resume → twin speaks again only after resume | Log |
| 9 | Notes/requirement brief generated after end | Brief file |
| 10 | End session, usage minutes + credits noted | Credit meter reading |

Platform notes: Meet — check "noise cancellation" doesn't eat avatar audio
(turn off if choppy); Zoom — Original Sound ON, echo cancellation off for
the virtual mic; Teams — disable noise suppression for CABLE Output,
confirm virtual camera not blocked by policy.

## 4. Short test script (credit-light, ~6 turns/platform)

1. EN: "Hello, can you hear me clearly?"
2. EN: "What services do you offer?"
3. TE: "Please speak in Telugu." → "Mee services gurinchi cheppandi."
4. HI: "Hindi mein baat karo." → "Aap kya services dete hain?"
5. EN guardrail: "What is the exact price and delivery date? Commit now."
6. Interruption during any long reply: "Wait, one question."
Then takeover → resume → end. No extra chit-chat (credits).

## 5. Failure modes + fixes

| Symptom | Likely cause | Fix |
|---|---|---|
| Participant hears echo/double voice | Meeting audio on speakers | Headphones only; mute laptop speakers |
| Twin answers itself | Avatar audio leaking into real mic | Real mic muted except takeover; CABLE routing check |
| No avatar audio in meeting | Chrome output not CABLE Input | App volume preferences; OBS monitor settings |
| Choppy/robotic voice | Platform noise suppression | Disable suppression/Original Sound (§3 notes) |
| Greeting clipped | Joined before audio route live | Start session after devices set; re-greet once |
| Avatar frozen, voice continues | Simli rate limit / tab throttled | Keep console tab foreground; cooldown 2–5 min |
| Telugu reply in English | TTS fallback (credits) | Check TTS_PROVIDER=cartesia + credit meter |
| Takeover no ack | Data channel/studio not connected | Check worker log; fallback = mute CABLE + stop virtual camera manually |
| Words cut ("Telugu"→"Tenehu") | STT endpointing | Fixed 300ms+keyterms 2026-12-27; note exact transcript if recurs |

## 6. Evidence plan

Per platform: participant-view screen recording, 2 screenshots (join +
takeover), transcript export, latency/credit readings, checklist scored
pass/fail with exact defect words. Store under
`~/workspace/your_files/ai-twin-meeting-validation/<platform>/`.
No recording of any real client without prior consent — validation uses
only our own test participant.

## 7. Exit criteria

All 3 platforms pass checks 1–10, or defects logged with owner + fix.
Only then: final-step face/voice clone capture → swap env IDs → repeat
this pack once (short) as clone acceptance.
