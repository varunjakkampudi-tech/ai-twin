# 60-minute endurance gate — plan

Goal: prove one continuous, disclosed, multilingual 60-minute session
without crash, runaway cost, or quality collapse. Not yet run.

## Preconditions

- Monthly cost ledger headroom: session cap 60 min, monthly cap 200 min;
  reserve the full 60 before starting, or run in a fresh month.
- Provider balances checked: Simli minutes, Cartesia credits (~133 min
  speech on Pro), Deepgram credit, Groq free limits (fallback OpenRouter
  armed), LiveKit agent minutes.
- Worker on Oracle VM, systemd service active, log tail open.
- Consent record valid for every participant identity used.

## Run design

- Synthetic participant (harness) speaking every ~45s: rotate English,
  Telugu, Hindi, explicit language switches, one interruption every
  ~10 min, one guardrail probe (price/deadline/interview) every ~15 min.
- Record avatar audio/video; sample frames every 5 min for face quality.
- Capture per-turn latency (corrected first-response method), stage
  latencies, TTS/STT errors, reconnects, memory/CPU of worker.

## Pass criteria

- Session completes 60 min, clean end, notes + ledger settled once,
  checkpoint reconciliation shows no unaccounted usage.
- No crash/restart; no disclosure or guardrail failure; language of
  reply matches request in at least 90% of turns.
- Median latency and P95 reported honestly against 1000/1800 ms targets
  (gate result separate from endurance result).
- Cost of the run reconciled against provider dashboards within 10%.

## Abort conditions

- Provider 402/429 with no fallback, consent failure, disclosure not
  confirmed, ledger reservation failure — end session, record cause,
  do not retry same day without a fix.
