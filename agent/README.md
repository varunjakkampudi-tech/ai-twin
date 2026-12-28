# Viswatra AI Twin — Phase 2 Agent Pipeline

Disclosed AI representative for scheduled client meetings. Never impersonation,
never interviews, never undisclosed. No payment has been made: any
payment/subscription needs **both** Muse and ChatGPT approval, in INR only,
and only after the live gates in `docs/LIVE-TEST-RUNBOOK.md` pass. This code
contains **no secrets** and fails closed until keys exist in `agent/.env`.

## Architecture

```
Client speaks (Zoom / Teams / Meet, supervised desktop rig)
  -> meeting audio loopback -> LiveKit room
  -> Deepgram STT (streaming) -> guardrails + approved knowledge
  -> LLM (OpenAI or OpenAI-compatible, e.g. OpenRouter; short spoken turns)
  -> Cartesia TTS (streaming) -> Simli face (lip-synced video)
  -> OBS virtual camera + virtual mic -> back into the meeting
Every session: disclosure greeting, persistent banner in the video tile,
structured notes (JSON + Markdown), per-stage latency, cost-cap ledger.
```

Guardrails run **before** the LLM: pricing, interviews/impersonation, identity
and commitment requests get fixed policy replies and are logged as follow-ups.
Approved-knowledge matches answer directly; anything else goes to the LLM with
the knowledge in its prompt, or an honest "confirm and follow up" — never an
invented answer, price or commitment.

## Setup

```bash
cd agent
python3 -m venv .venv && source .venv/bin/activate   # Python 3.10+
pip install -e .            # or: pip install -r requirements.txt
cp .env.example .env        # fill locally; .env is gitignored, never commit it
```

Before any likeness upload: **opt out of Simli model training** in account
settings (default is on — see `docs/PROVIDERS.md`). Keep the consent record.

## Environment variables

See `.env.example`. Required for a live session: `LIVEKIT_URL`,
`LIVEKIT_API_KEY`, `LIVEKIT_API_SECRET`, `SIMLI_API_KEY`, `SIMLI_FACE_ID`,
`DEEPGRAM_API_KEY`, `CARTESIA_API_KEY`, `CARTESIA_VOICE_ID`, `LLM_API_KEY`
(+ optional `LLM_BASE_URL` for OpenRouter-compatible endpoints, `LLM_MODEL`).
Behaviour/caps: `TWIN_DISPLAY_NAME`, `TWIN_LANGUAGES` (default `en,te,hi`),
`MAX_SESSION_MINUTES` (60), `MAX_MONTHLY_MINUTES` (200),
`LATENCY_BUDGET_MS` (1000), `SESSIONS_DIR`.

## Run

```bash
python -m src.main dev       # connect to LiveKit, wait for dispatched rooms
python -m src.main start     # production mode
python -m pytest tests/ -q   # unit tests, no network/keys needed
python3 -m unittest discover -s tests -v   # same tests without pytest
```

Missing keys stop startup with the exact list of variables to fill — no paid
provider is touched before config and the monthly cost cap both pass.

## Desktop rig: Zoom / Teams / Google Meet (supervised pilot)

1. Start the agent (`dev`) and open the LiveKit room page showing the avatar.
2. OBS: add that page/window as a source, burn in the gold banner
   "AI AVATAR — DISCLOSED · NOT A LIVE PERSON", start **Virtual Camera**.
3. Audio: install VB-CABLE (Windows) or BlackHole (macOS). Route avatar/TTS
   output to the virtual cable; select it as the meeting **microphone**.
   Capture meeting audio via system loopback for STT. Test echo first —
   never monitor the cable back into itself.
4. In Zoom/Teams/Meet: camera = OBS Virtual Camera, mic = virtual cable,
   display name = "Viswatra AI Representative — disclosed AI".
5. Kill-switch: stop OBS Virtual Camera / leave the meeting. The human owner
   stays present for the whole pilot meeting.

## Disclosure checklist (every meeting)

- [ ] Invite/message told participants in advance an AI representative attends
- [ ] Display name says "disclosed AI"; banner visible in the video tile
- [ ] Spoken greeting discloses AI identity before any business talk
- [ ] Host consent for notes/recording; notes saved after the session
- [ ] No pricing/commitments live — written proposal follows from notes

## Latency measurement

Budget: **≤1,000 ms median** from end of user speech to avatar speaking,
split STT-final / LLM-first-token / TTS-first-audio / avatar-first-frame
(`src/latency.py` records each stage; summary lands in the session notes).
Measure from India on the real rig (closest LiveKit region, pre-warmed
session, streaming at every stage, short turns). Vendor claims measure
different clocks — do not promise clients sub-second until our own median
from India proves it. Cut the slowest stage first.

## Cost caps

Hard stops in code (`src/cost.py`): session cap (default 60 min) and monthly
cap (default 200 min) persisted in `sessions/usage-ledger.json`, checked
before the avatar starts. Pilot stack estimate ~$10–15/month at ≤200
meeting-minutes (see `docs/PROVIDERS.md`); GST/forex extra. Raising a cap is
an owner decision, edited in `.env` only.

## Sources (API verification, 2026-12-24)

- LiveKit Simli plugin guide — `livekit-agents[simli]~=1.8`, `SIMLI_API_KEY`,
  `simli.AvatarSession(simli_config=simli.SimliConfig(api_key, face_id))`,
  `await avatar.start(session, room=ctx.room)` before `session.start(...)`:
  https://docs.livekit.io/agents/models/avatar/plugins/simli/
- LiveKit Agents framework — `AgentServer`, `@server.rtc_session(agent_name=)`,
  `AgentSession(stt=deepgram.STT(model="nova-3"), llm=openai.LLM(...),
  tts=cartesia.TTS(model="sonic-3", voice=...))`, extras
  `[openai,silero,deepgram,cartesia,turn-detector]`:
  https://github.com/livekit/agents
- Simli LiveKit guide (face setup, session behaviour):
  https://docs.simli.com/api-reference/livekit

Verified on the installed livekit-agents 1.8.13 (2026-12-27, SDK source +
dummy-value construction in the pinned venv, no network/keys):
`on_user_turn_completed` signature, `StopResponse`, `Agent.default.tts_node`,
`session.start/say/aclose/shutdown`, Simli `AvatarSession` construction
(participant name on `AvatarSession`; session/idle caps set explicitly),
and per-turn `ChatMessage.metrics` e2e latency via
`conversation_item_added`. Still live-only: Cartesia voice + Simli face
quality, Telugu/Indian-English STT accuracy (Deepgram plugin language
list has en-IN/hi/multi but no Telugu — prove it at the gate), and real
latency from India.
