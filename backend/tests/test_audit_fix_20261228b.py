"""Audit 2026-12-28 (second) regression tests: C01-C04, H02-H06."""
import hashlib
import hmac
import json
import math
import tempfile
import time
import unittest
from pathlib import Path

from backend.app import BackendApp, BackendConfig, ConfigError
from backend.saas import RazorpayProvider, SaaSService, StripeProvider


def signed(svc, payload, secret=b"whsec"):
    # Seed the checkout order a real checkout would have created.
    ref = payload.get("order_id") or payload.get("provider_ref")
    if ref and payload.get("workspace_id") and payload.get("plan") in ("starter","pro","team"):
        from backend.saas import gst_breakdown
        import time as _t
        with svc.lock:
            _st='paid' if 'refund' in str(payload.get('event','')) else 'pending'
            svc.db.execute("INSERT OR REPLACE INTO checkout_orders VALUES(?,?,?,?,?,?,?,?,?)",
                (ref,payload["workspace_id"],payload["plan"],"razorpay",gst_breakdown(payload["plan"])["amount_paise"],_st,_t.time(),_t.time()+3600,_t.time()))
            svc.db.commit()
    body = json.dumps(payload).encode()
    sig = hmac.new(secret, body, hashlib.sha256).hexdigest()
    return svc.billing_webhook("razorpay", body, sig, payload)


class AuditFixTests(unittest.TestCase):
    def setUp(self):
        self.svc = SaaSService(
            billing={"razorpay": RazorpayProvider(webhook_secret="whsec"),
                     "stripe": StripeProvider(webhook_secret="whsec")},
            expose_otp_for_tests=True, otp_secret="test-secret")
        _, out = self.svc.request_otp("a@example.com")
        _, auth = self.svc.verify_otp("a@example.com", out["_test_code"])
        self.token = auth["token"]
        self.wid = self.svc.list_workspaces(
            self.token)[1]["workspaces"][0]["id"]

    def test_c01_failed_payment_never_activates(self):
        status, out = signed(self.svc, {
            "workspace_id": self.wid, "plan": "pro",
            "event": "payment.failed", "idempotency_key": "fail1"})
        self.assertEqual(status, 200)
        self.assertFalse(out["activated"])
        self.assertEqual(self.svc.usage_summary(self.wid)["plan"], "trial")
        self.assertEqual(out["order"]["status"], "failed")

    def test_c01_amount_mismatch_rejected(self):
        status, _ = signed(self.svc, {
            "workspace_id": self.wid, "plan": "pro",
            "event": "payment.captured", "amount_paise": 1,
            "idempotency_key": "bad-amt"})
        self.assertEqual(status, 400)
        self.assertEqual(self.svc.usage_summary(self.wid)["plan"], "trial")

    def test_c02_real_checkout_via_transport(self):
        calls = []
        def transport(url, headers, payload):
            calls.append((url, json.loads(payload)))
            return 200, {"id": "order_123"}
        prov = RazorpayProvider("rzp_test", "secret", transport=transport)
        out = prov.create_checkout(self.wid, "starter")
        self.assertEqual(out["order_id"], "order_123")
        self.assertEqual(out["amount_ex_gst_inr"], 3499)
        self.assertEqual(out["amount_paise"], int(round(3499 * 1.18 * 100)))
        self.assertEqual(calls[0][1]["currency"], "INR")

    def test_c03_no_memory_fallback(self):
        with tempfile.TemporaryDirectory() as td:
            blocker = Path(td) / "file"
            blocker.write_text("x")
            with self.assertRaises(ConfigError):
                BackendApp(BackendConfig(data_dir=blocker / "sub"))

    def test_c04_nan_and_inf_rejected(self):
        for bad in (math.nan, math.inf, -math.inf, True, "nan"):
            self.assertEqual(
                self.svc.record_usage(self.token, self.wid, bad)[0], 400)

    def test_h02_usage_filtered_by_billing_period(self):
        self.assertEqual(
            self.svc.record_usage(self.token, self.wid, 5)[0], 201)
        with self.svc.lock:
            self.svc.db.execute(
                "UPDATE usage_events SET created_at=?",
                (time.time() - 60 * 86400,))
            self.svc.db.commit()
        summary = self.svc.usage_summary(self.wid)
        self.assertEqual(summary["used_minutes"], 0)
        self.assertEqual(summary["remaining_minutes"], 10)

    def test_h03_metrics_no_data_not_100(self):
        m = self.svc.admin.metrics(24)
        # signin events exist from setUp; use a fresh service for empty
        fresh = SaaSService()
        m = fresh.admin.metrics(24)
        self.assertEqual(m["data_status"], "no_data")
        self.assertIsNone(m["success_rate_pct"])
        self.assertIsNone(m["error_rate_pct"])

    def test_h05_anonymous_analytics_no_workspace_attribution(self):
        status, _ = self.svc.handle(
            "POST", ["analytics", "events"],
            {"name": "page_view", "workspace_id": self.wid})
        self.assertEqual(status, 201)
        rows = self.svc._all("SELECT workspace_id FROM analytics_events")
        self.assertEqual(rows[0]["workspace_id"], "")

    def test_h06_export_delete_complete(self):
        self.svc.record_usage(self.token, self.wid, 2)
        from backend.saas import gst_breakdown
        signed(self.svc, {"workspace_id": self.wid, "plan": "starter",
                          "event": "payment.captured", "provider_ref": "pay_ok1",
                          "amount_paise": gst_breakdown("starter")["amount_paise"],
                          "idempotency_key": "ok1"})
        status, exported = self.svc.export_user(self.token)
        self.assertEqual(status, 200)
        self.assertTrue(exported["usage_events"])
        self.assertTrue(exported["billing_events"])
        self.assertTrue(exported["orders"])
        self.assertEqual(self.svc.delete_user(self.token)[0], 200)
        self.assertEqual(self.svc._all(
            "SELECT * FROM usage_events WHERE workspace_id=?",
            (self.wid,)), [])
        orders = self.svc._all("SELECT workspace_id FROM orders")
        self.assertEqual(orders[0]["workspace_id"], "deleted")

    def test_stripe_timestamp_freshness(self):
        prov = StripeProvider(webhook_secret="whsec")
        body = b"{}"
        old = int(time.time()) - 3600
        sig = hmac.new(b"whsec", f"{old}.".encode() + body,
                       hashlib.sha256).hexdigest()
        self.assertFalse(prov.verify_webhook(body, f"t={old},v1={sig}"))
        now = int(time.time())
        sig = hmac.new(b"whsec", f"{now}.".encode() + body,
                       hashlib.sha256).hexdigest()
        self.assertTrue(prov.verify_webhook(body, f"t={now},v1={sig}"))

    def test_otp_keyed_hash_not_plain_sha(self):
        _, out = self.svc.request_otp("b@example.com")
        row = self.svc._one(
            "SELECT code_hash FROM otp_codes WHERE email=?",
            ("b@example.com",))
        plain = hashlib.sha256(
            ("b@example.com" + out["_test_code"]).encode()).hexdigest()
        self.assertNotEqual(row["code_hash"], plain)


if __name__ == "__main__":
    unittest.main()
