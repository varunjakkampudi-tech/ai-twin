# Architecture

AI Twin is a disclosed AI representative for scheduled meetings. It is never
presented as a live person and is never used for impersonation or interviews.

```mermaid
flowchart LR
  Participant[Meeting participant] --> Meeting[Zoom / Teams / Google Meet]
  Meeting --> Rig[Desktop virtual camera and microphone]
  Rig --> Agent[LiveKit agent]
  Agent --> STT[Speech to text]
  STT --> Guard[Disclosure and policy guardrails]
  Guard --> Knowledge[Approved knowledge]
  Knowledge --> LLM[Language model]
  LLM --> TTS[Text to speech]
  TTS --> Avatar[Avatar renderer]
  Avatar --> Rig
  Agent --> Notes[Structured meeting notes]
  Agent --> Metrics[Latency and cost controls]
```

## Components

- **Web studio** (`index.html`, `assets/`): consent, meeting preparation,
  approved knowledge, scripts, live-session controls, notes and settings.
  It is a dependency-free static application with hash routes and local data.
- **Agent** (`agent/`): real-time speech pipeline, disclosure prompt,
  pre-model guardrails, approved-knowledge answers, structured notes,
  latency tracking and hard session/monthly cost caps.
- **Providers**: LiveKit for real-time media, Deepgram for speech-to-text,
  Cartesia for text-to-speech and Simli for avatar rendering. Provider keys
  belong only in `agent/.env`, which is ignored by Git.

## Safety boundaries

- Persistent AI disclosure in every meeting.
- No impersonation, interviews or undisclosed participation.
- No pricing commitments in meetings; requirements are recorded for follow-up.
- Consent is required before creation and can be revoked.
- Human takeover remains available during a meeting.
- Session and monthly minute caps stop runaway usage.

## Verification

```bash
python3 scripts/validate.py            # expect 16/16
node --check assets/app.js
cd agent && source .venv/bin/activate  # pinned deps; see agent/README.md
python3 -m unittest discover -s tests  # expect 85/85
cd .. && python3 agent/scripts/smoke_test.py   # dry-run is the default
```

Live latency, interruption, lip-sync and meeting-rig results must be measured
with real provider keys and a real microphone before client use.
