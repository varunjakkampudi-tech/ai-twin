# Audit-final fixes — 2026-12-28

Branch `audit-final-2026-12-28` from audit20b head. Excluded per owner:
live call, face/voice clone, domain. `.github/workflows` untouched
(local ci.yml edit remains parent's browser-push item).

- Monolith split (incremental): `EncryptedStore` + record-kind/id
  constants + shared time helpers moved from `backend/app.py`
  (3361 → 3079 lines) to `backend/store.py`; `backend.app` re-exports
  them, so existing imports are unchanged (identity asserted in tests).
  Next slices when touched: `BackendConfig`, then route handlers —
  deliberately not a big-bang rewrite.
- Token JS-accessible mitigation: SaaS token was `window.__saasToken`
  (enumerable global, readable by any script); now a memory-only
  closure variable in `assets/app.js`, cleared on sign-out, account
  delete and clear-all. Backend bridge token stays sessionStorage-only
  (tab-scoped, never localStorage/export). Residual risk, honestly:
  any XSS in the studio origin can still read sessionStorage and call
  the API with the closure token while the tab lives; mitigations in
  place are CSP `script-src 'self'` (index.html), escaped rendering,
  short server-side token TTLs and revocation on sign-out. The full
  fix is an HttpOnly+SameSite cookie session with CSRF tokens on the
  backend — that is a deliberate future change, not claimed here.
- Refund regression: fractional `amount_paise` (e.g. 1000.9, NaN) was
  silently truncated by `int()`; now 400. Whole floats still accepted.
- Outbox regressions: idempotency-key reuse with a different
  kind/payload was silently deduplicated; now 409 (same as refunds).
  Claim UPDATE is now guarded by `status IN ('pending','failed')` so a
  concurrent Postgres worker cannot overwrite another worker's claim
  token and double-deliver. Invalid `AI_TWIN_OUTBOX_STALE_SECONDS`
  no longer crashes `process_outbox` (falls back to 600). `max_attempts`
  bounded 1–20. Admin retry clears stale claim fields.
- Overflow: flex/grid children (`.card`, `.actions>*`, `.toolbar>*`,
  `.row>*`, `.ask-row>*`) get `min-width:0`; links/buttons wrap long
  unbroken strings; form controls can shrink. `qa/overflow-check.py`
  gate extended (7 checks); Playwright overflow gate unchanged.
- Docs drift: README route table now lists all 17 routes (was 10);
  validate count 36→38 and static-a11y 45→47 in README, validate
  16→38 in docs/ARCHITECTURE.md (verified by running both).

Evidence: `backend/tests/test_audit_final_20261228.py` (7 regressions)
plus full backend suite; see commit message / PR CI.
Honest remaining: workflow browser push, live Postgres deploy,
HttpOnly-cookie session (above), manual NVDA/VoiceOver, live
call/clone/domain (owner-excluded).
