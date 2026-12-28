"""Local hardening 2026-12-28 regressions (no push batch)."""
import asyncio
import hashlib
import hmac
import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from backend.saas import SaaSService, RazorpayProvider
from backend.admin import _csv_safe
from backend.observability import evaluate_alerts


def make_user(svc, email):
    status, out = svc.request_otp(email)
    assert status == 200, out
    status, out = svc.verify_otp(email, out["_test_code"])
    assert status == 200, out
    return out["token"]


class LocalHardening(unittest.TestCase):
    def setUp(self):
        self.svc = SaaSService(expose_otp_for_tests=True,
                               admin_emails=["admin@example.com"])
        self.owner = make_user(self.svc, "owner@example.com")
        self.wid = self.svc.list_workspaces(self.owner)[1]["workspaces"][0]["id"]

    def test_otp_validation_and_undelivered_code_burned(self):
        self.assertEqual(self.svc.request_otp("not-an-email")[0], 400)
        self.assertEqual(self.svc.verify_otp("owner@example.com", "12")[0], 401)
        svc = SaaSService()  # sender unconfigured -> fail closed
        status, out = svc.request_otp("a@example.com")
        self.assertEqual(status, 200)
        self.assertFalse(out["email_sent"])
        row = svc._one("SELECT used_at FROM otp_codes WHERE email=?",
                       ("a@example.com",))
        self.assertIsNotNone(row["used_at"])

    def test_invite_never_downgrades_owner(self):
        _, inv = self.svc.invite(self.owner, self.wid, "owner@example.com",
                                 role="member")
        status, out = self.svc.accept_invite(self.owner, inv["invite_token"])
        self.assertEqual(status, 200)
        self.assertEqual(out["role"], "owner")

    def test_usage_idempotency_scoped_to_workspace(self):
        other = make_user(self.svc, "other@example.com")
        wid2 = self.svc.list_workspaces(other)[1]["workspaces"][0]["id"]
        s1, _ = self.svc.record_usage(self.owner, self.wid, 1,
                                      idempotency_key="same")
        s2, out2 = self.svc.record_usage(other, wid2, 1,
                                         idempotency_key="same")
        self.assertEqual((s1, s2), (201, 201))
        self.assertNotIn("deduplicated", out2)

    def test_checkout_url_validation(self):
        status, _ = self.svc.checkout(self.owner, self.wid, "starter",
                                      success_url="javascript:alert(1)")
        self.assertEqual(status, 400)
        status, _ = self.svc.checkout(
            self.owner, self.wid, "starter", provider="stripe",
            success_url="https://example.invalid/success",
            cancel_url="https://example.com/cancel")
        self.assertEqual(status, 400)

    def _webhook(self, payload):
        ref=payload.get("provider_ref")
        if ref:
            from backend.saas import gst_breakdown
            import time as _t
            with self.svc.lock:
                self.svc.db.execute("INSERT OR REPLACE INTO checkout_orders VALUES(?,?,?,?,?,'pending',?,?,NULL)",
                    (ref,self.wid,payload.get("plan","pro"),"razorpay",gst_breakdown(payload.get("plan","pro"))["amount_paise"],_t.time(),_t.time()+3600))
                self.svc.db.commit()
        body = json.dumps(payload).encode()
        sig = hmac.new(b"whsec", body, hashlib.sha256).hexdigest()
        self.svc.billing["razorpay"] = RazorpayProvider(
            webhook_secret="whsec")
        return self.svc.billing_webhook("razorpay", body, sig, payload)

    def test_webhook_success_requires_amount_and_ref(self):
        base = {"event": "payment.captured", "workspace_id": self.wid,
                "plan": "pro", "currency": "INR", "id": "evt1"}
        self.assertEqual(self._webhook(base)[0], 400)  # no amount/ref
        bad = {**base, "amount_paise": 999900.5, "provider_ref": "pay1"}
        self.assertEqual(self._webhook(bad)[0], 400)  # float truncation
        good = {**base, "amount_paise": 1179882, "provider_ref": "pay1"}
        # amount must equal ex-GST+GST paise for pro
        from backend.saas import gst_breakdown
        good["amount_paise"] = gst_breakdown("pro")["amount_paise"]
        status, out = self._webhook(good)
        self.assertEqual(status, 200, out)
        self.assertTrue(out["activated"])

    def test_admin_numeric_params_and_csv_safe(self):
        admin = make_user(self.svc, "admin@example.com")
        status, _ = self.svc.handle("GET", ["admin", "metrics"], {},
                                    token=admin,
                                    headers={"_query": {"window_hours": "abc"}})
        self.assertEqual(status, 200)
        status, _ = self.svc.handle("POST", ["admin", "retention-purge"],
                                    {"days": "abc"}, token=admin)
        self.assertEqual(status, 200)
        self.assertEqual(_csv_safe("=2+2"), "'=2+2")
        self.assertEqual(_csv_safe("plain"), "plain")

    def test_suspend_deleted_and_self_blocked(self):
        admin = make_user(self.svc, "admin@example.com")
        uid = self.svc._user(admin)["id"]
        status, _ = self.svc.admin.suspend_user(
            self.svc._user(admin), uid, True)
        self.assertEqual(status, 409)
        victim = make_user(self.svc, "victim@example.com")
        vid = self.svc._user(victim)["id"]
        self.svc.delete_user(victim)
        status, _ = self.svc.admin.suspend_user(
            self.svc._user(admin), vid, False)
        self.assertEqual(status, 409)

    def test_create_order_idempotent_race_safe(self):
        o1 = self.svc.admin.create_order(self.wid, "pro", 9999,
                                         idempotency_key="k-race")
        o2 = self.svc.admin.create_order(self.wid, "pro", 9999,
                                         idempotency_key="k-race")
        self.assertEqual(o1["id"], o2["id"])

    def test_observability_nan_safe(self):
        self.assertEqual(evaluate_alerts(
            {"total_requests": float("nan"), "error_rate_pct": float("nan"),
             "latency_ms": {"p95": float("inf")},
             "signin": {"failed": float("nan")}}), [])


class ProviderRetry(unittest.TestCase):
    def test_cancellation_not_retried(self):
        sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "agent"))
        from src.provider_resilience import retry_with_reconnect
        calls = {"n": 0}

        async def op():
            calls["n"] += 1
            raise asyncio.CancelledError()

        with self.assertRaises(asyncio.CancelledError):
            asyncio.run(retry_with_reconnect(op, sleeper=lambda s: asyncio.sleep(0)))
        self.assertEqual(calls["n"], 1)


if __name__ == "__main__":
    unittest.main()
