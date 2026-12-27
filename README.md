# AI Twin

A disclosed AI representative for scheduled client meetings, studio content
and training. Desktop-first, designed for Zoom, Microsoft Teams and Google
Meet — with a persistent AI disclosure banner in every session.

> AI Twin is never used for impersonation, interviews or undisclosed calls.
> Participants are told in advance that they are speaking with an AI
> representative, and a human can take over at any time.

## Highlights

- Consent-first onboarding with revocable consent and local data deletion
- Meeting preparation, approved knowledge, scripts and structured notes
- Real-time agent pipeline: speech-to-text, guardrails, language model,
  text-to-speech and avatar rendering
- Hard session and monthly cost caps, plus per-stage latency tracking
- No pricing commitments in meetings — requirements are recorded for a
  written follow-up
- Dependency-free web studio; Python agent with key-free unit tests

## Architecture

```mermaid
flowchart LR
  Meeting[Zoom / Teams / Meet] --> Rig[Virtual camera + mic]
  Rig --> Agent[LiveKit agent]
  Agent --> STT[Deepgram STT]
  STT --> Guard[Guardrails + approved knowledge]
  Guard --> LLM[Language model]
  LLM --> TTS[Cartesia TTS]
  TTS --> Avatar[Simli avatar]
  Avatar --> Rig
  Agent --> Notes[Meeting notes]
```

Full design, safety boundaries and verification steps:
[docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

## Web studio routes

| Route | Purpose |
|---|---|
| `#/` | Overview, disclosure promise and trust principles |
| `#/onboarding` | Consent gate, display name, role and languages |
| `#/studio` | Dashboard, consent status and recent meetings |
| `#/meeting` | Meeting preparation and disclosure message |
| `#/live` | Live session, approved answers and notes capture |
| `#/notes` | Notes, requirements, action items and export |
| `#/script` | Script editor and professional templates |
| `#/knowledge` | Approved answers the twin may use |
| `#/render` | Render queue and history |
| `#/settings` | Consent, provenance, export/import and deletion |

## Run locally

```bash
python3 -m http.server 4173
# open http://localhost:4173
```

The web studio is a static app (`index.html` + `assets/`) with no build step.

## Agent setup

```bash
cd agent
cp .env.example .env
chmod 600 .env
# Fill provider keys in .env only. Never commit .env or real keys.
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt   # pinned; tests need cryptography
python3 -m unittest discover -s tests
```

Without the venv dependencies the encrypted-notes tests fail with
`cryptography package required` — that is a setup gap, not a code failure.
CI installs the pinned `cryptography` only, which is enough for the
key-free test/smoke gates.

See [agent/README.md](agent/README.md) and
[docs/SMOKE-TEST.md](docs/SMOKE-TEST.md).

## Test

```bash
python3 scripts/validate.py            # expect 16/16
node --check assets/app.js
cd agent && source .venv/bin/activate  # see Agent setup above
python3 -m unittest discover -s tests  # expect 85/85
python3 scripts/provider_smoke.py      # exit 2 while keys are missing
python3 scripts/smoke_test.py          # dry-run, no keys/network
```

## Status

Phase 1 web studio is complete locally. The real-time provider pipeline is
implemented and unit-tested; live latency, interruption, lip-sync and
meeting-rig verification require provider keys and a real microphone.
No production launch is claimed until those live gates pass.

## Branches

Only `main` (production) and `develop` (work) are used.

## License

Proprietary — see [LICENSE](LICENSE).
