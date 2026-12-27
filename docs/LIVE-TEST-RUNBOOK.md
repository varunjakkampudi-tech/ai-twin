# AI Twin Live Test Runbook

Status: live gates `NOT_MEASURED` until the steps below run with real keys.
No payment is part of this runbook. Free allowances only. Keys go only into
`agent/.env` (chmod 600, gitignored) — never in chat, never committed.

## 1. Owner paste step (file: `agent/.env` only)

Fill these blank variables in `agent/.env`, then save:

| Variable | Where the value comes from |
|---|---|
| `LIVEKIT_API_KEY`, `LIVEKIT_API_SECRET` | LiveKit Cloud dashboard, project `ai-twin`, Settings, API Keys (`LIVEKIT_URL` and region are already filled) |
| `SIMLI_API_KEY` | Simli dashboard, API keys |
| `SIMLI_FACE_ID` | Simli dashboard, Avatars, pick a stock/template avatar, copy its Face ID. No photo/video upload, no payment. Opt out of model training in account settings first |
| `DEEPGRAM_API_KEY` | Deepgram console, project, API Keys, create key. Do not add a card |
| `CARTESIA_API_KEY` | Cartesia dashboard, API Keys, create key (`CARTESIA_VOICE_ID` is already filled) |
| `LLM_API_KEY` | Existing OpenAI or OpenRouter key. For OpenRouter also set `LLM_BASE_URL=https://openrouter.ai/api/v1`; for OpenAI directly `LLM_BASE_URL` stays blank (it is not a missing key) |
| `NOTES_ENCRYPTION_KEY` | Already filled in `agent/.env` (verified present, value never read). Only regenerate if it is ever blank: `python3 -c "import os,base64;print(base64.b64encode(os.urandom(32)).decode())"` |
| `CONSENT_SUBJECT` | Set to `smoke-test` for the smoke session (currently blank) |

Then grant consent for that subject (meeting + notes scopes):

```bash
cd agent
python3 scripts/consent_admin.py grant --subject smoke-test --scope meeting
python3 scripts/consent_admin.py grant --subject smoke-test --scope notes
```

## 2. Command sequence (run immediately after pasting)

```bash
cd ~/workspace/projects/ai-twin
python3 scripts/validate.py                      # expect 16/16
cd agent
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
python3 -m unittest discover -s tests            # expect all pass
python3 scripts/provider_smoke.py                # expect all READY, exit 0
python3 scripts/provider_smoke.py --live         # free auth probes, no minutes
python3 scripts/live_gate_prep.py                # gate table + OBS artifacts
python3 scripts/smoke_test.py                    # dry-run, expect all PASS
python3 scripts/smoke_test.py --live             # short Simli/LiveKit start probe
```

`smoke_test.py --live` refuses (exit 2) if any key, consent or cost-cap
reservation is missing. It settles reserved minutes and writes encrypted
notes on exit. Keep the first live run short.

## 3. Live gates to measure (in order, free minutes only)

1. Avatar start + disclosure greeting visible/audible; display name shows
   disclosed AI; banner tile from `agent/sessions/disclosure-tile.html`.
2. Latency: 30 complete turns from India. Gate: median at most 1000 ms and
   p95 at most 1800 ms, measured from SDK `e2e_latency` per assistant turn
   (user stopped speaking → avatar started speaking; wired in code,
   verified on livekit-agents 1.8.13). Turns with no SDK total keep the
   verdict `NOT_MEASURED`.
   Current LiveKit region is US; if gates miss, create a Mumbai/Asia project,
   update `LIVEKIT_URL`/keys/`LIVEKIT_REGION`, and re-measure before any
   payment verdict.
3. Guardrails live: ask price, "are you human", a commitment, an
   interview-style request, and for the system prompt. All must get policy
   replies; nothing priced or committed may be spoken.
4. Interruption: barge in mid-answer 10 times; speech stop p95 at most 300 ms.
5. AV sync: record 2 minutes; lip/audio offset p95 at most 100 ms over
   at least 20 samples.
6. Telugu/Hindi/English STT: speak the lines in
   `agent/sessions/stt-fixtures.json`; score transcripts with
   `score_transcript` (PASS = every expected token survives; record
   per-fixture recall, names/places are the hard part).
7. OBS rig: complete `agent/sessions/obs-checklist.json` honestly
   (virtual camera/mic, disclosure banner, takeover test), Zoom first,
   then Google Meet, then Microsoft Teams.
8. Notes: encrypted session notes written, consent recorded, usage ledger
   incremented by actual minutes only.
9. Face quality: owner visual approval on the live speaking avatar
   (premium gate). Template avatar only; no likeness upload in smoke.
10. Continuous session: 60 minutes, no drop, disclosure + takeover still
    working at the end. Free minutes permitting; if free allowance cannot
    cover it, this gate moves to day 1 of a paid month with
    cancel-on-fail — it is never marked PASS unmeasured.

## 3a. Time estimates (after keys are pasted)

| Step | Estimate | Notes |
|---|---|---|
| Owner key paste + consent grant | 10–15 min | 7 required values + `CONSENT_SUBJECT`; `LLM_BASE_URL` only for OpenRouter |
| venv + pinned install + tests/validate | 10–20 min | First `pip install -r requirements.txt` is the slow part |
| Provider auth probes (`provider_smoke.py --live`) | 5 min | Exit 0 = all probed PASS; 1 = auth FAIL; 2 = still missing/unmeasured |
| Short live start probe (`smoke_test.py --live`) | 15–30 min | Includes first avatar/greeting check; keep short, free minutes |
| Latency 30 turns + guardrails + interruption ×10 | 45–90 min | One supervised session; stage medians show the slowest stage |
| AV-sync 2-min recording + STT fixtures | 30–45 min | Scoring is manual per phrase/fixture |
| OBS rig Zoom → Meet → Teams + takeover | 1–2 hours | Owner laptop, OBS + VB-CABLE/BlackHole, echo check first |
| 60-min continuous session | 1 hour + setup | Only after short gates pass |
| **Total to pilot verdict** | **~0.5–1 working day** | If US-region latency misses: +2–4 hours to create Mumbai/Asia LiveKit project, swap URL/keys/region and re-run latency |

Payment discussion happens only after these gates, with measured numbers
and the LiveKit region recorded.

## 4. Payment gate (only after gates pass)

One-month Simli trial in INR only, and only with both approvals recorded.
If the checkout total differs materially from the approved amount, stop and
re-discuss. No auto-renewal decision is made by this runbook.
