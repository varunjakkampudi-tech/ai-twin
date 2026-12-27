# AI Twin backend bridge

Audit #2 items 3 (studio/agent disconnected) and 10 (browser data
unencrypted), plus the audit #3 backend slice (consent-gated sessions,
session lifecycle, request-framing hardening, metrics/export): the
largest safe slice that can be built and tested now without new paid
services. **This is not production multi-tenant SaaS** — see
"Remaining gaps" below before putting real users on it.

## What it does

Stdlib-only Python HTTP API (`http.server`, no web framework; FastAPI is not
in the agent venv) with two pinned dependencies already in that venv
(`cryptography`, `livekit-api` — see `requirements.txt`). It gives the
studio/agent an authenticated server-side home for session data instead of
unencrypted browser storage:

| Endpoint | Auth | Purpose |
|---|---|---|
| `GET /health` | none | Liveness + which subsystems are configured (no secrets) |
| `POST /v1/consents` | Bearer | Record a verified consent grant `{subject}` or `{consent_subject}` (aliases; `scopes ⊆ [meeting, notes]` optional, defaults to both; `expires_at?`). Response carries `id` + `consent_id` |
| `GET /v1/consents` / `GET /v1/consents/{id}` | Bearer | List/read own consent grants |
| `DELETE /v1/consents/{id}` | Bearer | Revoke a grant (soft delete; audit trail kept, status `revoked`) |
| `POST /v1/sessions` | Bearer | Create session (requires `consent_subject` — or a validated `consent_id` — with active, unexpired consent covering `meeting`+`notes`, else 403; if both are sent they must match), mint short-TTL LiveKit participant token server-side |
| `GET /v1/sessions` / `GET /v1/sessions/{id}` | Bearer | List/read own sessions |
| `DELETE /v1/sessions/{id}` | Bearer | Delete own session, cascading to its events and linked notes |
| `POST /v1/sessions/{id}/transition` | Bearer | Lifecycle transition `{to}` (see below); invalid edge → 409 |
| `POST /v1/sessions/{id}/events` | Bearer | Agent/studio posts a session event; `disclosure_playback_confirmed` marks disclosure given and activates the session |
| `GET /v1/sessions/{id}/events` | Bearer | List own session events |
| `POST/GET /v1/notes`, `GET/DELETE /v1/notes/{id}` | Bearer | Encrypted notes (optional `session_id` link) |
| `POST/GET /v1/knowledge`, `GET/DELETE /v1/knowledge/{id}` | Bearer | Encrypted approved-knowledge entries |
| `GET /v1/export` | Bearer | Owner-scoped export of all record kinds (sessions, events, notes, knowledge, consents) |
| `GET /v1/metrics` | Bearer | In-process request counters by route template + status |
| `POST /v1/retention/cleanup` | Bearer | Delete own records older than retention window |

Session lifecycle: `created → consented → active → paused → active`,
with `completed`/`terminated` reachable from any non-terminal state
(including directly from `created`/`consented`/`paused`); terminal
states have no outgoing edges and any other transition is 409. A new
session starts `created` with `disclosure_given: false`; only a
`disclosure_playback_confirmed` event sets `disclosure_given: true` +
`disclosure_confirmed_at` and moves `created`/`consented` sessions to
`active`. The LiveKit participant-token metadata carries
`ai_disclosure`, `consent_subject`, `session_id`, `room` and
`identity`.

## Security properties (implemented and tested)

- **Fail closed**: no bearer tokens configured → authenticated routes return
  503 and the server refuses to start; no encryption key → nothing is
  written, never a plaintext fallback; no LiveKit keys → session creation
  503.
- **Bearer auth** from environment only (`BACKEND_TOKENS_JSON`
  token→owner map, or single `BACKEND_API_TOKEN` + `BACKEND_OWNER_ID`),
  minimum 16 chars, compared as bytes with `hmac.compare_digest`
  against every configured token without early exit (a non-ASCII
  bearer token is a plain 401, never a `TypeError` crash).
- **Consent gate**: no session (and no LiveKit token) without an
  active, unexpired, owner-scoped consent grant covering both
  `meeting` and `notes` for the named `consent_subject`; partial,
  expired, revoked or another owner's consent all return 403.
  Disclosure is never assumed: it starts unconfirmed and flips only on
  a `disclosure_playback_confirmed` event.
- **Tenant isolation slice**: every record is scoped to the token's owner;
  storage paths use `sha256(owner_id)`; cross-owner ids return 404
  (indistinguishable from missing — no enumeration oracle). Retention
  cleanup and rate limits are per-owner too.
- **Encryption at rest**: AES-256-GCM (`cryptography`), key from
  `BACKEND_ENCRYPTION_KEY` (falls back to `NOTES_ENCRYPTION_KEY`),
  base64 32-byte. AAD binds each ciphertext to `owner:kind:id`, so a record
  transplanted into another owner's tree does not decrypt. Only envelope
  metadata (id, kind, timestamps) is plaintext. Files 0600, dirs 0700,
  atomic write-then-rename.
- **LiveKit tokens minted server-side only**: room-scoped
  (`ai-twin-<session>`), identity `participant-<session>`, TTL default
  600 s (configurable, capped 3600 s), `can_update_own_metadata` disabled,
  participant metadata carries `ai_disclosure: true` + disclosure text.
  The API secret never reaches the browser.
- **Request hygiene**: framing is validated *before* any body byte is
  read — invalid/negative/duplicate `Content-Length` → 400, over the
  64 KiB cap → 413 without reading the body (also under
  `Expect: 100-continue`), chunked/other `Transfer-Encoding` → 411 —
  and every connection has a socket timeout (10 s) so stalled clients
  are dropped. JSON-object bodies only, strict id/type validation (no
  path traversal), per-owner fixed-window rate limit (default 120/min,
  single-process only), `Cache-Control: no-store`,
  `X-Content-Type-Options: nosniff`.
- **CORS (studio integration)**: exact-origin allowlist from
  `BACKEND_CORS_ORIGINS` (comma-separated; default
  `http://localhost:4173,http://127.0.0.1:4173`; set-but-empty
  disables CORS; `*`/paths/invalid origins fail startup).
  `OPTIONS` preflight needs no auth and returns 204 only for a listed
  origin requesting `GET, POST, DELETE, OPTIONS` with
  `Authorization, Content-Type` headers, else 403.
  `Access-Control-Allow-Origin` is emitted only for a listed origin
  (on actual and error responses too), always with `Vary: Origin`;
  no `Access-Control-Allow-Credentials` (bearer auth, not cookies).
  Unlisted origins get no CORS headers — the browser blocks reading
  the response; server-side auth is unchanged.
- **Metrics + structured logs**: counters by route template + status
  at `GET /v1/metrics` (authenticated, in-process, reset on restart;
  framing rejections counted too). Log lines are single-line JSON with
  only timestamp, event, method, route *template*, status and duration
  — headers, bodies, tokens, query strings and record ids cannot
  appear by construction.
- **Export + cascading delete**: `GET /v1/export` returns every record
  kind for the calling owner only; deleting a session cascades to its
  events and linked notes. `backend-data/` is gitignored so encrypted
  records are never committed by accident.

## Run

```bash
# from repo root, using the agent venv (deps already installed there)
export BACKEND_TOKENS_JSON='{"<long-random-token>":"owner-a"}'
export BACKEND_ENCRYPTION_KEY='<base64 32-byte key>'
export LIVEKIT_URL=... LIVEKIT_API_KEY=... LIVEKIT_API_SECRET=...
# optional; defaults to http://localhost:4173,http://127.0.0.1:4173
export BACKEND_CORS_ORIGINS='http://localhost:4173,http://127.0.0.1:4173'
agent/.venv/bin/python -m backend          # 127.0.0.1:8787 by default
agent/.venv/bin/python -m unittest discover -s backend/tests -v
```

See `.env.example` for all variables. Generate tokens/keys with a CSPRNG;
never commit real values.

## Remaining gaps to production (honest list)

1. **Real user auth**: static bearer tokens in env are an operator-grade
   slice, not user accounts. Production needs OAuth/OIDC or magic-link
   sign-in, per-user credentials, rotation/revocation, and session
   management. Token compromise today = full owner access until env change
   + restart.
2. **Database**: encrypted files on one host. No Postgres, no transactions
   across records, list endpoints scan/decrypt the owner's directory
   (fine at pilot scale, not at thousands of records), no backup/PITR
   story beyond filesystem backup of `BACKEND_DATA_DIR`.
3. **Key management**: one env-held AES key for all owners. Production
   needs a KMS/secret manager, per-tenant keys or envelope encryption, and
   a rotation/re-encryption procedure. Losing the key loses the data.
4. **TLS + deployment**: binds plain HTTP on localhost by design. Needs a
   TLS-terminating reverse proxy (or platform), process supervision,
   health-based restarts, log shipping, alerting on top of the basic
   in-process counters, and a deploy pipeline. Not deployed anywhere yet.
5. **Rate limiting / abuse**: in-process fixed window only; resets on
   restart, not shared across instances, no IP-based throttling, no WAF.
6. **Studio/agent integration**: endpoints exist, but the studio UI and
   agent do not call them yet (separate stream) — browser data stays
   unencrypted until the client is rewired and old browser storage is
   migrated/wiped. Agent event posting and note sync are not wired.
7. **Compliance/ops**: consent records, owner export and session
   cascading delete exist, but there is no audit log of reads, consent
   grants are owner-asserted (no subject-facing capture/verification
   flow yet), retention cleanup is manual/endpoint-triggered (needs a
   scheduler), and no penetration test has been run.

Rough estimate to close gaps 1–5 to a small production deployment:
**2–4 weeks** of focused work (auth + Postgres migration is the bulk),
assuming a chosen auth provider and host; gap 6 depends on the studio
stream. This slice is suitable for a single-operator pilot behind TLS on
a private host, not for public multi-tenant launch.
