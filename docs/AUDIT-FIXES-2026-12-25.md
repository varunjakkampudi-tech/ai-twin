# Audit P0/P1 fixes — 2026-12-25

> Historical record. Test count has since grown (53 → 85) and live gates are
> still `NOT_MEASURED`; current sequence and estimates live in
> `docs/LIVE-TEST-RUNBOOK.md`.

Evidence standard: 100 = implemented + adversarial test passing locally;
0 = not done / not measured. No live provider, payment or secret was used.

| Item | Status | Evidence |
|---|---|---|
| Corrupted cost ledger fails closed (never resets to zero) | 100 | `LedgerCorruptError` on 12 corrupt variants; file left untouched (`test_adversarial_audit.py`) |
| Reserve min(remaining monthly, session cap) before paid start | 100 | `CostGuard.reserve_session`; v1 ledger 170/200 used reserves exactly 30 |
| Concurrent sessions cannot overspend | 100 | Thread + process tests: 10 racers reserve [60,60,60,20], rest refused; atomic ledger + file lock |
| Latency requires complete stages else NOT_MEASURED | 100 | Partial turn has no total; 30 complete + 1 incomplete = NOT_MEASURED |
| Telugu/Hindi guardrails (script + transliteration + evasion) | 100 | te/hi pricing, interview, identity, commitment; leet/spaced/dotted/zero-width cases |
| Output intercept before TTS | 100 | `Agent.tts_node` wraps `intercept_text_stream`; split-chunk price/identity caught in tests |
| Server consent + revocation | 100 | `ConsentStore` (hashed subjects, scopes, expiry, immediate revoke); runtime refuses start and stops next turn after revoke; `scripts/consent_admin.py` |
| Notes encryption + retention | 100 | AES-256-GCM `.enc` only, tamper/wrong-key tests, plaintext refused when required, 30-day purge keeps ledger/consent |
| Pinned requirements | 100 | `livekit-agents==1.8.13`, `cryptography==51.0.1`, `python-dotenv==1.2.4`, `pytest==9.1.1`, `setuptools==84.2.1`; pin test |
| Adversarial tests | 100 | 53 tests pass (`pytest agent/tests -q`), smoke dry-run PASS, `scripts/validate.py` 16/16 |
| CI workflow runs agent tests | 100 | `.github/workflows/ci.yml` on `develop` (commits `93b54c2`, `54a1841`): validate.py + `node --check` + `python3 -m unittest discover -s tests` in `agent/` (verified locally: 53 tests). Actions run status still to confirm in the GitHub UI (no Actions tool in connector; `gh` unauthenticated in this environment). EOD 2026-12-25 re-verified locally: 53/53 tests with pinned `cryptography==51.0.1`, validate 16/16, smoke dry-run PASS (live gates NOT_MEASURED). PR #2 merged to `main` (`c222560`); `develop` head `d67ab32`. Workflow now pins `cryptography==51.0.1` locally — pending browser edit to push (connector cannot push workflow files) |
| Live latency/consent/avatar gates | 0 | NOT_MEASURED — needs live keys run; no payment made. `agent/.env` template prepared (chmod 600, secrets blank, gitignored) for operator key entry |

## Operator notes

- Grant consent before a meeting:
  `python3 agent/scripts/consent_admin.py grant --subject <client-id> --scope meeting`
  and `--scope notes`. Revoke with the same CLI; live sessions stop on the
  next turn.
- The meeting backend should put `{"consent_subject": "<client-id>"}` in
  the participant token metadata, or set `CONSENT_SUBJECT` for a
  single-client deployment.
- `NOTES_ENCRYPTION_KEY` (base64, 32 bytes) is required for live sessions;
  losing it makes encrypted notes unreadable by design.
- A corrupted ledger/consent file blocks sessions until an operator
  inspects and repairs it — that is the intended fail-closed behaviour.
