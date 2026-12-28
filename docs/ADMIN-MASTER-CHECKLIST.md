# Admin Master Checklist — 20 sections

Honest status, verified by tests/code. No mock stats: every number in
the console comes from live tables. ✅ done · ⏳ partial/external ·
❌ not yet.

| # | Section | Status | Evidence / gap |
|---|---|---|---|
| 1 | Admin access allowlist (personal+business email) | ✅ | `ADMIN_EMAILS`, 403 tests |
| 2 | Server/API health + uptime | ✅ | `/admin/overview`, health provider |
| 3 | Error tracking by date, grouped, resolve | ✅ | `error_events`, fingerprint |
| 4 | Error rate <0.5% + alert | ✅ | metrics + `/admin/alerts` |
| 5 | Success rate + latency p50/p95/p99 | ✅ | `api_events` |
| 6 | Sign-in error tracking | ✅ | hashed client id, counts |
| 7 | Orders list + revenue | ✅ | billing webhook → orders |
| 8 | Invoice/bill download (GST, print PDF) | ✅ | `/admin/orders/{id}/invoice` |
| 9 | Client/user lookup by id/email (fix fast) | ✅ | `/admin/lookup` one call |
| 10 | Support tickets end-user + admin reply/status | ✅ | `#/support`, SLA timestamps |
| 11 | Analytics (signups, active, revenue, usage, top events/pages) | ✅ | `/admin/analytics` |
| 12 | Cookie consent banner + policy + records | ✅ | banner, `#/cookies` |
| 13 | Terms / Privacy / data security pages | ✅ | `#/terms` `#/privacy`, docs/legal |
| 14 | Logs download CSV/JSON by date, scrubbed | ✅ | `/admin/logs` |
| 15 | Users list/export/suspend/restore/revoke sessions | ✅ | `/admin/users*` |
| 16 | Announcements + feature flags | ✅ | `/admin/announcements`, `/admin/flags` |
| 17 | Admin audit trail + system info | ✅ | `/admin/audit`, `/admin/system` |
| 18 | Frontend admin UI | ✅ | `#/admin` (load/search/download) |
| 19 | Email alerts to admin on breach | ⏳ | alert API done; sending needs verified Resend domain |
| 20 | External uptime/status page + pager | ❌ | needs domain + external monitor (deferred) |

**Verified completion: 18/20 sections (90%)** for the admin console
scope. Remaining two are external-gated (domain/monitor), not code.
Legal pages are templates pending lawyer review before public launch.
