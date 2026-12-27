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
| `LLM_API_KEY` | Existing OpenAI or OpenRouter key. For OpenRouter also set `LLM_BASE_URL=https://openrouter.ai/api/v1` |
| `NOTES_ENCRYPTION_KEY` | Generate locally: `python3 -c "import os,base64;print(base64.b64encode(os.urandom(32)).decode())"` and paste the output only into this variable |
| `CONSENT_SUBJECT` | A test identifier for the smoke session, e.g. `smoke-test` |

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
   p95 at most 1800 ms. Incomplete turns keep the verdict `NOT_MEASURED`.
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
   `agent/sessions/stt-fixtures.json`; score transcripts.
7. OBS rig: complete `agent/sessions/obs-checklist.json` honestly
   (virtual camera/mic, disclosure banner, takeover test).
8. Notes: encrypted session notes written, consent recorded, usage ledger
   incremented by actual minutes only.

## 4. Payment gate (only after gates pass)

One-month Simli trial in INR only, and only with both approvals recorded.
If the checkout total differs materially from the approved amount, stop and
re-discuss. No auto-renewal decision is made by this runbook.
