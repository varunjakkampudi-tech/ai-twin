# Overnight audit — workstream A (agent/backend)

Date: 2026-12-28 (IST). Scope owned: `agent/src`, `backend/`, tests for
those, this file. No live provider calls, no credits spent, no spend.
Baseline before changes: agent 221 tests OK, backend 56 tests OK
(`agent/.venv/bin/python -m unittest discover`).

## Security fixes

1. **Takeover authorisation (high).** Any room participant who could
   publish data could send `{"type":"takeover"}` / `{"type":"resume"}`,
   and backend-minted client tokens granted `can_publish_data=True`.
   Now: client tokens get `can_publish_data=False`, and the agent
   honours control packets only from an identity in
   `OPERATOR_IDENTITIES` or server-minted metadata `role="operator"`.
   No operator configured = control packets ignored (fail closed);
   studio/local takeover is unaffected. Operator-token minting for the
   LiveKit room is still an open product step (see Remaining).
2. **Secret-safe reprs.** `Config` and `BackendConfig` dataclass reprs
   included API keys/tokens; a logged config would leak them. All
   secret fields are now `repr=False`.
3. **Meeting-link host validation.** Link parsing matched substrings,
   so `https://evil.example/meet.google.com/abc-defg-hij` and
   `meet.google.com.evil.example` looked like real meetings. Now the
   parsed hostname must be on the platform allowlist (https only, no
   userinfo), and passcode/token query values are redacted from the
   returned join URL.
4. **Backend sync transport.** Default opener no longer follows
   redirects (Authorization header cannot be forwarded to a redirected
   host), response reads are capped, and notes longer than the backend
   20,000-char cap are chunked into ordered parts instead of one
   rejected POST that silently lost long-meeting notes.
5. **Notes redaction widened:** PAN-shaped IDs, provider API-key
   shapes, bearer tokens, and labelled OTP/password/CVV/PIN values are
   redacted before notes are stored (contact details still kept).
   Notes/backend writes use `O_NOFOLLOW`; backend temp files are unique
   (`O_EXCL`) and fsynced; consent/ledger directories and lock files
   are owner-only (0700/0600).
6. **Guardrails:** secrets requests in Telugu/Hindi script and
   transliteration are blocked pre-LLM; output side blocks more key
   shapes (`gsk_…`, `xai-…`, `AIza…`, `AKIA…`, bearer, JWT).
7. **Backend hardening:** CSP `default-src 'none'`, `Referrer-Policy`,
   `X-Frame-Options`, `Permissions-Policy` on every response; Server
   header no longer advertises Python; route templates cover
   memory/brief/prebrief/meeting-link (metrics/log accuracy); env int
   parsing raises `ConfigError`; TTL/retention/rate clamps apply to
   direct construction too; session `display_name`/`purpose` are
   type/length/control-char validated; boolean `retention_days`
   rejected.
8. **Consent:** participant consent subject must be a bounded string
   (non-string metadata no longer stringified into a subject); grant
   TTL bounded to one year; naive datetimes rejected.
9. **Config:** display/agent name validation (length, no control
   chars/whitespace) so env values cannot break the prompt/identity.

## Language fixes

- **Hindi full answer.** Two causes fixed: (a) a switch request with a
  question in the same turn ("Hindi mein bataiye, aap kya services
  dete hain?") returned only the acknowledgement and dropped the
  question — now the LLM path gets an ack-then-answer-in-full
  instruction and canned paths get a one-line ack prefix; (b) reply
  instructions capped answers at "one or two short sentences" and the
  120-token ceiling truncated native-script answers — now two to
  three complete sentences, never one-line/partial, ceiling 160
  (prompt sentence/word limits still govern actual length, so credits
  do not grow). Same treatment for Telugu and English.
- **Telugu switch acknowledgement wording:** "సరే అండి, ఇకపై
  తెలుగులోనే మాట్లాడతాను. చెప్పండి, మీకు ఎలా సహాయం చేయగలను?"
  (respectful address, natural phrasing). Hindi ack is now
  gender-neutral ("अब से हमारी बातचीत हिंदी में ही होगी…") so it works
  for every voice/user.
- Switch detection also covers "change language to Hindi",
  "Matladandi Telugu lo", etc.

## Latency (offline only, no live calls)

Measured with `timeit` on this machine (noisy under parallel load;
relative change is the signal):

| Path | Before | After |
| --- | --- | --- |
| `KnowledgeBase.assess` (per user turn) | ~570 µs | ~56 µs |
| `ConsentStore.require` (per turn + 2 s poll) | ~185 µs | ~10 µs cached |

- Knowledge entry token sets and the prompt block are precomputed
  once instead of re-tokenising every entry on every turn.
- Consent reads use a stat-keyed cache (inode/mtime/size); any grant
  or revocation by any process changes the stat and is re-read under
  the lock immediately — revocation latency is unchanged.
- Guardrail normalisation regexes are precompiled.
- Backend active-consent lookup decrypts lazily newest-first and
  stops at the first match instead of decrypting every consent record.
- No VAD/endpointing/preemptive changes: those need live evidence.
  Note preemptive TTS can synthesise discarded attempts (credit
  trade-off for latency) — product decision, unchanged here.

## Cleanup / production wording

- Removed personal name from agent source comments; removed stale
  hard-coded voice name from provider setup guidance; credit budget
  is a per-account parameter instead of a hard-coded plan assumption.
- Duplicate consent-subject parsing in pipeline now delegates to the
  consent module. Unused-import/dead-code scan found no other dead
  top-level code in scope (`competitor_features.py` was out of scope
  for edits and is used by its tests).
- Wording scan of user-visible strings (greeting, canned replies,
  acks, disclosure, errors): no demo/dummy/placeholder wording found.

## Tests

New: `agent/tests/test_overnight_audit.py` (20 tests),
`backend/tests/test_overnight_backend.py` (7 tests). Existing takeover
tests updated to authorised-operator packets (security change above).
Full agent + backend suites re-run before commit; counts in the
commit/report. No live calls were made.

## Remaining / not done

- Operator-token minting + studio wiring for LiveKit-room takeover
  (agent side now fail-closed without it).
- Live verification of Hindi/Telugu spoken answers and latency still
  needs a keyed session (credits) — not run overnight per orders.
- Backend remains single-host file storage with static bearer tokens
  (documented in `backend/README.md`): OAuth/Postgres/TLS/distributed
  rate limiting are product steps, not overnight fixes. Unauthenticated
  request flooding is bounded only by socket timeout + body caps.
- `agent/knowledge.json` answers are English-only; Telugu/Hindi
  answers rely on the LLM phrasing approved knowledge in-language.
