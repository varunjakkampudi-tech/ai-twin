# Local hardening — 2026-12-28 (merged to main, deployed)

Local-only batch on branch `local-hardening-2026-12-28`, to be pushed
together later with owner approval. No live deploy, no provider spend.

Fixed: OTP validation/rate bounds + fail-closed undelivered codes;
invite role-downgrade guard; workspace-scoped usage/billing
idempotency; checkout https URL validation (no placeholder);
webhook amount/provider-ref strictness; export finance scoping;
deletion client-id/provider-ref scrub; admin CSV formula-injection
escaping, create-order race, suspend-vs-delete separation, LIKE
escaping, date filters before limits, numeric parameter safety;
remote-address rate identity (forwarded headers only with
`BACKEND_TRUST_PROXY=1`); exact SaaS route prefix; health DB probe;
consent expiry bounds + participant scope requirement; retention
sparing live sessions/active consents and covering participant
consents; ambiguous static credential fail-closed; log paths without
query strings; provider retry jitter/cap/cancellation; NaN-safe
observability alerts wired into admin alerts; checkout link
https-only + noopener; route-change focus; cookie banner region.

Still external/owner-gated (honest): domain/TLS, live Meet/Zoom/Teams
validation, face/voice clone, Postgres deployment, legal approval,
manual NVDA/VoiceOver certification, workflow-file pushes.
