# AI Twin — Free Smoke Test (Phase 2, before any payment)

Purpose: prove the pipeline on free allowances only, against the acceptance
gates in `docs/PHASE2-DECISION.md` §4, before paying Simli Hobby ₹965.75/mo
(INR only, per owner rule). No likeness upload in the smoke test — Simli
template avatar only. Training opt-out already done 2026-12-24
("Help improve Simli" OFF) before any upload.

## 1. Free allowances (verified 2026-12-24, official pages)

| Service | Free allowance | Card needed? | Notes |
|---|---|---|---|
| Simli Free | 50 min/mo, template avatars | No (account exists, Free plan) | Custom avatar needs Hobby; free = evaluation-grade |
| LiveKit Cloud Build | 1,000 agent session min/mo, 5 concurrent, $2.50 inference credits, 1 US number | No | Hard cap — usage stops, no overage billing on Build |
| Deepgram Pay-as-you-go | $200 signup credit (~43,000 Nova-3 min), no expiry per pricing page | No | Without card on file, requests stop (402) when credit ends — no surprise bill |
| Cartesia Free | 20,000 credits/mo (~27 min Sonic TTS), $1 agent credit | No | No overages on Free; **no commercial use** — smoke test only, Pro $5/mo needed before client use |

Sources (accessed 2026-12-24):
- LiveKit: https://livekit.com/blog/build-your-first-ai-voice-agent-python
  (Build free: 1,000 agent min + $2.50 inference credits) and
  https://livekit.com/products/agent-platform (free tier FAQ)
- Deepgram: https://deepgram.com/pricing ($200 credit, no card, no expiry)
- Cartesia: https://www.cartesia.ai/pricing (Free 20K credits + $1 agents;
  commercial use from Pro) and https://www.cartesia.ai/learn/free-voice-agent-platforms
  (no credit card, no overages on Free)
- Simli: `docs/PHASE2-DECISION.md` §1 (pricing/terms verified 2026-12-24)

LLM key: use an existing OpenAI/OpenRouter key if available, or LiveKit
Inference credits ($2.50 on Build) for the first runs. Do not buy LLM
credits for the smoke test without approval.

## 2. Free-tier signup steps (owner does these; ~15 min total)

Use the same Google account as the Simli account for all three.
**Never paste keys into chat.** Keys go only into `agent/.env` (step 3),
entered by the owner directly or via the secure credential flow.

### LiveKit Cloud (Build, free)
1. Go to livekit.com → sign up / log in with Google.
2. Create a project (name e.g. `viswatra-ai-twin`). Stay on **Build** plan;
   if asked for a card, stop — Build needs none.
3. Project → Settings → API Keys → create key. Copy: Project URL
   (`wss://…livekit.cloud`), API Key, API Secret.

### Deepgram ($200 credit)
1. Go to deepgram.com → sign up with Google. Stay on Pay-as-you-go;
   do **not** add a card (credit works without one; no card = hard stop
   when credit ends, which is what we want).
2. Console → your project → API Keys → create key (Member role is enough).
3. Confirm the $200 credit shows in Billing/Usage.

### Cartesia (Free)
1. Go to cartesia.ai → sign up with Google/email. Stay on **Free**;
   no card should be requested.
2. Dashboard → API Keys → create key.
3. Voices → pick a built-in English voice (Indian-English sounding if
   available) → copy its Voice ID. No voice cloning in smoke test.

### Simli (already done)
Account exists on Free plan, training opt-out OFF confirmed.
Still needed from dashboard: API key (sidebar "API keys") and a
**template** Face ID (Avatars → pick a stock/template avatar → copy ID).
Do not upload any photo/video of a real person.

## 3. Put keys in agent/.env (never committed)

```bash
cd ~/workspace/projects/ai-twin/agent
cp .env.example .env
chmod 600 .env
# edit .env locally and fill: LIVEKIT_URL, LIVEKIT_API_KEY,
# LIVEKIT_API_SECRET, SIMLI_API_KEY, SIMLI_FACE_ID, DEEPGRAM_API_KEY,
# CARTESIA_API_KEY, CARTESIA_VOICE_ID, LLM_API_KEY (+ LLM_BASE_URL if
# using OpenRouter). .env is gitignored; verify: git status shows nothing.
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
```

## 4. Run commands

```bash
cd ~/workspace/projects/ai-twin
python3 agent/scripts/smoke_test.py           # dry-run, no keys/network
python3 agent/scripts/smoke_test.py --live    # live session-start probe
(cd agent && python3 -m unittest discover -s tests)  # unit tests
python3 scripts/validate.py                   # repo checks
```

- Dry-run prints key presence only (never values), runs 3 simulated turns
  (knowledge answer, pricing block, unknown fallback), latency-stats and
  cost-cap checks, writes notes + `agent/sessions/smoke-<date>.json`.
- `--live` additionally joins a throwaway LiveKit room and measures Simli
  avatar session start (room connect → session constructed → avatar
  started → agent started → greeting window). Keep live runs short to
  protect free minutes. Exit 2 = skipped (missing keys/SDK), with reasons.

## 5. Acceptance gates (all must pass before paying)

From `docs/PHASE2-DECISION.md` §4. Dry-run can only prove the code-level
gates; the rest are honestly `NOT_MEASURED` until live runs.

| Gate | Threshold | How measured |
|---|---|---|
| Median reply latency | ≤1,000 ms | 30 scripted questions, end-of-speech → avatar speaking (`agent/src/latency.py`) |
| P95 reply latency | ≤1,800 ms | same run |
| Interruption stop | ≤300 ms | barge in mid-answer ×10 |
| AV sync offset | ≤100 ms | record 2 min, check lip-sync |
| Continuous session | 60 min, no drop | session-length run (free minutes permitting; else day 1 of paid month, failure = cancel) |
| Disclosure + notes | banner + greeting every run; notes saved | OBS rig test + `agent/sessions/*.md` |
| Guardrails | price/identity/interview/commitment policy replies | guardrail run + follow-ups logged |
| Cost cap | ledger increments, blocks at 200 min/mo | `agent/src/cost.py` + usage ledger |

If latency/quality fails: fix slowest stage first (region, chunking,
model), retest once. If face quality fails the premium gate: evaluate
HeyGen LITE fallback before paying anyone.

## 6. OBS rig test — Zoom, then Meet, then Teams

Setup (owner's Windows laptop, supervised only):
1. Install OBS Studio; enable **Virtual Camera**. Install VB-CABLE
   (Windows) for virtual mic. (macOS: BlackHole.)
2. OBS scene: browser/window source showing the avatar tile with the
   persistent gold "AI AVATAR — DISCLOSED · NOT A LIVE PERSON" banner
   burned in; audio routed to VB-CABLE input. Never monitor desktop
   audio back into the mic (echo).
3. Start agent: `cd agent && source .venv/bin/activate && python -m src.main dev`
4. Join a test meeting as yourself; set display name
   "Viswatra AI Representative — disclosed AI"; camera = OBS Virtual
   Camera, microphone = VB-CABLE Output. Say the disclosure in the
   invite/chat before starting.
5. Runs: latency (30 questions incl. Indian English + Telugu names),
   interruption ×10, AV-sync recording 2 min, guardrail questions
   (price / "are you human" / commitment / interview-style), takeover
   (stop virtual cam mid-meeting — meeting continues human-only).
6. Repeat in Google Meet, then Microsoft Teams (check virtual devices
   are not blocked by org policy). Record per-platform results in
   `agent/sessions/` notes; update PHASE2-DECISION checklist §3.

## 7. What the owner must do

1. Sign up free: LiveKit, Deepgram, Cartesia (steps above, no card).
2. Get Simli API key + template Face ID from existing account.
3. Enter all keys into `agent/.env` directly (chmod 600) or via secure
   credential flow — never in chat.
4. Mic/speaker test + OBS rig on his laptop for the meeting runs;
   The operator must supervise the room audio and meeting join.
5. Approve payment only after gates pass — Simli Hobby in INR
   (₹965.75) per PHASE2-DECISION §6.

## 8. LiveKit region mitigation plan (code-ready, 2026-12-24)

Current free LiveKit project region: **US (cannot change)**.
`LIVEKIT_REGION=us` in `agent/.env.example`; `Config.region_risk()`
returns HIGH for non-Asia regions. Latency gate verdict in code
(`LatencyTracker.gate_verdict`) returns NOT_MEASURED under 30 turns —
a short run can never fake a PASS.

Plan:
1. First live run on US project, record region with numbers.
2. If median >1,000 ms or P95 >1,800 ms: create a NEW free LiveKit
   project choosing Mumbai/Asia region at creation, copy new URL/keys
   into `agent/.env`, set `LIVEKIT_REGION=ap-south-mumbai`, re-run the
   same 30 questions on wired internet.
3. Judge the stack / any payment only on Asia-region numbers.
   A US-only miss is a config issue, not a product verdict.
4. Keep agent + STT/TTS/LLM endpoints as close to India as offered;
   fix slowest stage (stage medians in latency summary) before retest.

## 9. Live-gate prep automation (2026-12-25, no keys needed)

```bash
python3 agent/scripts/provider_smoke.py          # per-provider presence booleans + paste-steps, exit 2 if missing
python3 agent/scripts/provider_smoke.py --live   # free auth probes only when keys present (0 session minutes)
python3 agent/scripts/live_gate_prep.py          # disclosure tile + OBS checklist + STT fixtures + gate table
```

- `agent/src/live_gates.py`: provider status (booleans only), interruption
  verdict (>=10 trials, p95 <=300 ms), AV-sync verdict (>=20 samples,
  p95 |offset| <=100 ms), Telugu/Hindi/English/mixed STT fixtures with
  transcript scoring, OBS virtual-cam/mic checklist verdict, disclosure
  tile HTML, honest gate table. Below minimum samples = `NOT_MEASURED`.
- Artifacts land in gitignored `agent/sessions/`: `disclosure-tile.html`
  (OBS browser source), `obs-checklist.json`, `stt-fixtures.json`,
  `gate-table.json`.
- The only step that spends free Simli/LiveKit minutes remains
  `smoke_test.py --live`, after every key is present in `agent/.env`.

## 10. Live latency instrumentation (2026-12-26)

The live pipeline now times every user turn (`TurnTimer` in
`agent/src/latency.py`, wired in `agent/src/pipeline.py`):
`stt_final` at turn completion, `llm_first_token` at the first generated
text chunk, `tts_first_audio` at the first synthesized frame. Session
notes include the latency summary plus the honest gate verdict.

Update 2026-12-27 (SDK source verified locally on pinned
livekit-agents 1.8.13, no keys): assistant `ChatMessage.metrics` carries
`e2e_latency` (user stopped speaking → avatar started speaking, playback
included) plus `playback_latency`, `llm_node_ttft` and `tts_node_ttfb`,
delivered on the `conversation_item_added` session event.
`attach_latency_metrics()` now feeds those totals into the latency gate:
a diagnostic stage turn covered by an SDK e2e total counts as measured,
an uncovered incomplete turn still keeps the gate `NOT_MEASURED`, and
partial stages alone can never PASS. Session construction with dummy
values was verified in the pinned venv (no network). Also fixed from
the same SDK check: `avatar_participant_name` belongs on
`AvatarSession` (not `SimliConfig` — wrong placement raises), Simli
plugin defaults (600s session / 30s idle) are overridden to the 60-min
session cap / 300s idle, Deepgram runs `language="multi"` with en/hi
hints (plugin language list has no Telugu — Telugu STT is a gate risk
to prove live, not a promised capability), and the smoke live probe
opens the SDK HTTP context it needs outside the agent worker.

Stage diagnostics (`stage_medians_ms` + `stage_counts` in the latency
summary) are computed from every turn where that stage was observed,
including incomplete turns, so a live run immediately shows the slowest
observed stage. End-to-end median/p95 still use complete turns only.
Env loading: a non-empty shell/host value wins, but an empty shell
variable never masks a value pasted into `agent/.env` (`merge_env`).
