# Admin Console

Owner-only operations console at `#/admin` (studio) backed by
`/v1/saas/admin/*`. Access: sign in with an allowlisted email
(`ADMIN_EMAILS` env; defaults to the owner's personal + business
mailboxes). Non-admin accounts get 403; every admin action is
audit-logged (`admin_audit`).

## What it tracks
- **Health**: backend status, uptime, auth/storage/LiveKit/email/cache
  configuration flags.
- **API metrics**: requests, errors, server errors, success rate,
  latency p50/p95/p99, per-route and per-day breakdown, sign-in
  success/failure. **Error-rate target < 0.5%** — `error_rate_alert`
  fires at/above 0.5% once 20+ requests are in the window.
- **Errors**: grouped by fingerprint with occurrences, first/last
  seen, date, route, status, user/workspace/client id. Frontend
  errors ingest via `POST /v1/saas/errors`. Resolve/ignore with a note.
- **Find a client fast**: `GET /admin/lookup?q=` accepts user id,
  client id, workspace id or email and returns the user, workspaces,
  errors, tickets, orders and recent API calls in one response.
- **Orders & invoices**: billing webhooks create orders with invoice
  numbers; `GET /admin/orders/{id}/invoice` returns a printable GST
  invoice (print → PDF) for download.
- **Support tickets**: end users create/list/reply at
  `/v1/saas/support/tickets` (`#/support`); admin lists, replies,
  sets status/priority, first-response and resolution times tracked.
- **Analytics**: signups, active users, workspaces, paid orders,
  revenue, usage minutes, top events/pages, cookie-consent split.
  Events via `POST /v1/saas/analytics/events` (consent-gated in UI).
- **Cookies**: banner + `#/cookies` page; choice stored locally and
  recorded via `POST /v1/saas/consent/cookies`. Necessary always on,
  analytics/marketing opt-in only.
- **Logs download**: `GET /admin/logs?format=csv|json&date=YYYY-MM-DD`
  (route templates only, secrets scrubbed, no bodies/tokens).
- **Legal**: `#/terms`, `#/privacy`, `#/cookies` in the studio;
  full templates in `docs/legal/` (lawyer review before public launch).

## Security notes
- Allowlist is server-side; hiding the nav link is not the control.
- Error/log records scrub bearer tokens, API keys and OTP-like values.
- Sign-in failures store a hashed client id, never the code.
