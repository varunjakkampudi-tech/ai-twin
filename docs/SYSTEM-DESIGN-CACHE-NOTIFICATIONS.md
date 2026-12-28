# System design — cache, notifications, performance, security

## Request path
Studio (GitHub Pages, static, CSP, service-worker static cache only) →
backend (Oracle VM, localhost until domain+TLS) → encrypted store /
SaaS SQLite (Postgres pack ready) → LiveKit agent → providers.
Auth/consent/disclosure decisions are **never cached**; every request
re-checks credential, role, scope, session binding and consent state.

## Cache (Redis + fallback)
- `REDIS_URL` set → stdlib RESP client (TLS via `rediss://`, 1s
  timeouts, AUTH/SELECT). Unset/down → bounded in-memory LRU (512).
- Keys SHA-256 hashed with namespace; tenant/subject ids never appear
  in Redis. Mandatory TTL. Values JSON, non-secret only.
- Cached: OpenAPI spec (1h). Distributed fixed-window rate limiting
  via Redis INCR+EXPIRE when available, in-process otherwise.
- Cache failure is fail-open for caching only; it can never grant
  access, skip consent, or widen a role.

## Notifications
- Encrypted in-app notifications (`/v1/notifications`, unread count,
  mark-read, read-all, delete), tenant-isolated, member role.
- Emitted on takeover, emergency stop, session completion; policy
  types also cover consent revoked, cost threshold, follow-up ready,
  provider degraded (`backend/notifications.py`).
- Text carries no secrets/PII/pricing. Email/webhook delivery is
  opt-in and fail-closed (verified Resend sender / HMAC-signed
  webhook secret required); follow-ups are drafts for human approval,
  never auto-sent to clients.

## Performance
- Backend: compact JSON, gzip ≥1 KiB when accepted, HTTP/1.1
  keep-alive, socket timeouts, body caps before read, route-template
  metrics (bounded cardinality), OpenAPI cache.
- Studio: dependency-free, preload CSS, service worker caches static
  assets only (never `/v1/` API, never tokens), error monitor ring
  buffer with zero network.
- Honest limit: single-process encrypted-file store + SQLite until
  Postgres deployment; load gate covers concurrency defects found.

## Env-leak defence in depth
- `.env*` gitignored except `.env.example` templates (blank values).
- `qa/env-leak-check.py` in validate gate: no tracked env/key files,
  no secret-shaped values, no literal env assignments, Pages artifact
  (index+assets) scanned separately.
- Secret scan + SAST + pip-audit + SBOM in CI; config `repr=False`
  on secrets; structured logs allowlist (method/route-template/status
  only); health exposes booleans only, never values.
- Browser token in sessionStorage only, never localStorage/export;
  provider keys server-side only.

## Scale path (no rewrite)
Postgres + Redis + TLS reverse proxy on domain purchase; per-tenant
dispatch already modelled; stateless backend replicas behind proxy
once store is Postgres (rate limit + cache already Redis-ready).
