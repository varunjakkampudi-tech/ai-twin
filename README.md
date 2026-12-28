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
- Slot booking with idempotency-safe retry and booking-token recovery;
  action-item CSV and plain-text summary exports; usage forecast alerts.
  Every token (backend, SaaS, booking) is memory-only in the studio —
  never web storage — so a reload asks for sign-in/token again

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
[docs/ARCHITECTURE.md](docs/ARCHITECTURE.md). Decisions:
[docs/adr/](docs/adr/README.md). Dependencies/SBOM:
[docs/SBOM.md](docs/SBOM.md).

## Web studio routes

| Route | Purpose |
|---|---|
| `#/` | Overview, disclosure promise and trust principles |
| `#/onboarding` | Consent gate, display name, role and languages |
| `#/studio` | Dashboard, consent status and recent meetings |
| `#/meeting` | Meeting preparation and disclosure message |
| `#/live` | Live session, approved answers and notes capture |
| `#/notes` | Notes, requirements, action items and export (.md/JSON/CSV/.txt) |
| `#/script` | Script editor and professional templates |
| `#/knowledge` | Approved answers the twin may use |
| `#/render` | Render queue and history |
| `#/notifications` | Takeover, consent, completion and usage alerts |
| `#/account` | Sign-in, workspaces, slot booking, usage forecast, billing, export and account deletion |
| `#/settings` | Consent, provenance, export/import and deletion |
| `#/admin` | Owner-only admin console (hidden until signed in) |
| `#/support` | Support requests |
| `#/terms` / `#/privacy` / `#/cookies` | Legal pages |

## Run locally

```bash
python3 -m http.server 4173
# open http://localhost:4173
```

The web studio is a static app (`index.html` + `assets/`) with no build step
and no runtime JS dependencies (`package.json` pins lint tooling only).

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
python3 scripts/validate.py            # studio/policy checks, expect 38/38
python3 qa/static-a11y.py              # static a11y checks, expect 47/47
node qa/lib-check.mjs                  # expect 11/11
node qa/control-check.mjs              # takeover/emergency ack, expect 16/16
node qa/app-check.mjs                  # tokens/booking/exports/forecast, expect 18/18
npm ci --ignore-scripts && npm run lint  # ESLint (tooling only)
python3 scripts/generate_sbom.py --check # SBOM freshness (docs/SBOM.md)
python3 -m unittest discover -s ops/tests        # ops dry-run tests
python3 -m unittest discover -s backend/tests -t .  # backend tests
cd agent && source .venv/bin/activate  # see Agent setup above
python3 -m unittest discover -s tests  # agent tests
python3 scripts/provider_smoke.py      # exit 2 while keys are missing
python3 scripts/smoke_test.py          # dry-run, no keys/network
```

> Test totals placeholder: the studio/quality counts above are exact for
> this change. Agent, backend and ops totals move while parallel streams
> land, so they are deliberately not hard-coded here — re-count from the
> commands above (or the CI `validate` job) at merge time and update this
> note with the final totals. CI runs every suite above offline; no live
> provider credits are used.

## Status

Engineering prototype — not production-launched. The studio, backend,
SaaS/admin APIs and agent pipeline are implemented and unit-tested
offline. Plan prices are INR ex-GST; checkout adds 18% GST and failed
payments never activate a plan. Live latency, interruption, lip-sync,
Meet/Zoom/Teams validation, domain/TLS, legal approval and pilot
customers remain open gates. No production or commercial readiness is
claimed until those pass with evidence.

## Branches

Only `main` (production) and `develop` (work) are used.

## License

Proprietary — see [LICENSE](LICENSE).

Operations: see [docs/RUNBOOKS.md](docs/RUNBOOKS.md). Test counts are CI-verified per run, not hard-coded here.
