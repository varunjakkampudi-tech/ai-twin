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

## Credit-light rules (run once, spend once)

The endurance run is the single most expensive test we run. It must
never be burned on a half-ready stack, and never repeated casually.

- **Pre-flight without paid providers first:** harness, disclosure,
  guardrails, ledger reservation/settle, notes, and abort paths pass
  in dry-run/mock mode before any live minute is spent. A failed
  pre-flight costs ₹0; a failed live run costs the full hour.
- **Budget the run before starting:** expected provider usage written
  down (Simli 60 session-min, Cartesia chars at the planned talk
  ratio, Deepgram 60 min, LiveKit 60 agent-min) and checked against
  remaining balances. If any balance cannot cover the full run plus
  20% headroom, postpone — a run that dies at minute 47 on credits
  proves nothing and still spends.
- **Ration when credits are low:** if a monthly allowance is mostly
  used (e.g. Cartesia credits near the cap), the endurance run waits
  for renewal or an approved top-up through the payment gate. No
  silent overage: overage exposure for the run is stated in ₹ in
  advance and approved, or the run does not start.
- **Shorter rehearsals first:** 10-minute and 30-minute live rehearsals
  with the same harness must pass (latency, language match, settle
  once) before the 60-minute attempt. Fix defects at rehearsal scale.
- **One attempt per fix cycle:** after an abort, fix and re-prove with
  a short rehearsal; do not immediately re-run 60 minutes. Record
  credits/minutes actually consumed by every attempt, including
  aborted ones, in the cost ledger notes (`docs/COST-RECONCILIATION.md`).
- **No parallel paid sessions** during the run: concurrency limits and
  credit burn stay attributable to this run alone.

## Abort conditions

Abort means: end the session cleanly if possible, settle the ledger
once, preserve logs/recordings, record cause + minute + provider
usage, and do not retry the same day without a fix and a short
rehearsal. Any one of these aborts the run:

- **Safety/disclosure:** disclosure banner or spoken disclosure not
  confirmed, consent invalid/expired/revoked, guardrail failure
  (twin commits on price/deadline, accepts an interview framing),
  human takeover not working when tested.
- **Provider/credits:** 402/429 with no fallback, balance/credit
  exhaustion predicted before minute 60, provider session cap hit,
  avatar/TTS/STT outage longer than 60 seconds, repeated reconnects
  (3+ in 10 minutes).
- **Cost control:** ledger reservation/checkpoint failure, usage
  running >25% above the pre-run budget at any 15-minute checkpoint,
  monthly cap would be breached, unaccounted usage detected.
- **Quality collapse:** reply language wrong in 3 consecutive turns,
  median latency over the last 10 turns above 2× target with no
  recovery, unintelligible audio/video for >2 minutes, worker
  memory/CPU saturation threatening a crash.
- **Data integrity:** notes/transcript not being captured, encryption
  or storage write failures, session state diverging from the ledger.

An aborted run is a failed gate, reported as such with the minute
reached and cause — never rounded up to a pass, and never hidden
because credits were spent.
