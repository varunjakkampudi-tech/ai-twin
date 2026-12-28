# Audit fix 2026-12-28 (second audit)

Fixed in code with regression tests (`backend/tests/test_audit_fix_20261228b.py`):
C01 failed/refunded payments never activate (amount/currency/workspace
verified), C02 real Razorpay order / Stripe checkout session creation,
C03 SaaS DB failure fails startup (no in-memory fallback), C04 NaN/Inf
usage rejected, H01 overflow guards, H02 billing-period usage, H03
no-data metrics (null rates), H04 per-user/client rate limits, H05
verified analytics/error workspace attribution, H06 complete
export/delete, H07 workspace UI, H08 structured admin/support UI,
H09 OpenAPI SaaS paths (73), H10 CI env-leak/overflow/load gates,
H11 central frontend error reporting, H12 request/workspace/client
correlation, keyed OTP HMAC, Stripe timestamp freshness, ex-GST
pricing consistency (invoice/checkout add 18% GST).

Still open (honest): domain/TLS + public backend URL, live
Meet/Zoom/Teams + 60-min validation, face/voice clone, Postgres
deployment, legal approval, pilot customers, browser E2E/axe in CI,
Pages workflow sw.js staging needs browser push (workflow permission).
