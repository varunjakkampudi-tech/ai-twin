"""Focused follow-up regressions for audit findings H07/H11/H12/H17/H18/M17."""
import tempfile
import time
import unittest
from pathlib import Path

from backend.saas import RazorpayProvider, SaaSService, StripeProvider
from backend.tests import test_audit16_billing as billing
AMT = billing.AMT


class FollowupTests(unittest.TestCase):
    def fixture(self):
        fixture = billing.Billing16()
        fixture.setUp()
        self.addCleanup(fixture.svc.db.close)
        return fixture

    def test_h07_missing_historical_keys(self):
        with tempfile.TemporaryDirectory() as directory:
            path = str(Path(directory) / "saas.sqlite3")
            svc = SaaSService(db_path=path)
            svc.db.execute("INSERT INTO billing_events VALUES('b','w','razorpay','paid',1,NULL,1,'','')")
            svc.db.execute("INSERT INTO usage_events VALUES('u','w','meeting',1,NULL,1,'{}')")
            svc.db.commit()
            svc.db.close()
            svc = SaaSService(db_path=path)
            self.assertEqual(svc._one("SELECT idempotency_key FROM billing_events")["idempotency_key"], "legacy:b")
            self.assertEqual(svc._one("SELECT idempotency_key FROM usage_events")["idempotency_key"], "legacy:u")
            svc.db.close()

    def test_h11_newer_partially_refunded_purchase_survives(self):
        f = self.fixture()
        f.pay("old", eid="e1")
        f.pay("new", eid="e2")
        self.assertEqual(f.refund_hook(AMT // 2, "r2", ref="new")[0], 200)
        self.assertEqual(f.refund_hook(AMT, "r1", ref="old")[0], 200)
        self.assertEqual(f.sub()["status"], "active")
        self.assertEqual(f.checkout_status("new"), "partially_refunded")

    def test_h12_fractional_refund_accounting(self):
        f = self.fixture()
        f.pay()
        status, out = f.refund_hook(12345, "fractional")
        self.assertEqual(status, 200)
        self.assertEqual(out["order"]["amount_inr"], round(12345 / 118, 2))
        rec = f.svc.admin.billing_reconciliation({"email": "admin@example.com"})[1]
        self.assertTrue(rec["balanced"])
        self.assertEqual(rec["net_collected_paise"], AMT - 12345)
        orders = f.svc.admin.list_orders({"email": "admin@example.com"})[1]
        self.assertEqual(orders["revenue_inr"], round((AMT - 12345) / 118, 2))

    def test_h17_unknown_delivery_quarantined(self):
        f = self.fixture()
        s = f.svc
        _, enqueued = s.enqueue_outbox("mail", {}, "key")
        s.db.execute("UPDATE outbox_events SET status='processing',claimed_at=?,attempts=1", (time.time() - 9999,))
        s.db.commit()
        seen = []
        result = s.process_outbox(lambda k, p: seen.append(k))
        self.assertEqual((result["dead"], result["delivered"], seen), (1, 0, []))
        admin = {"email": "admin@example.com"}
        self.assertEqual(s.admin_outbox(admin, "retry", enqueued["outbox_id"])[0], 409)
        self.assertEqual(s.admin_outbox(admin, "retry", enqueued["outbox_id"], reconciled=True)[0], 200)

    def test_h18_obsolete_late_payment_does_not_overwrite_plan(self):
        f = self.fixture()
        f.seed("old")
        f.pay("new", "pro", "new1")
        status, out = f.hook({"event": "payment.captured", "workspace_id": f.wid,
            "plan": "starter", "order_id": "old", "provider_ref": "pay_old",
            "amount_paise": AMT, "currency": "INR", "id": "old1"})
        self.assertEqual(status, 200)
        self.assertTrue(out["requires_review"])
        self.assertFalse(out["activated"])
        self.assertEqual(f.sub()["plan"], "pro")

    def test_m17_authenticated_replay_returns_same_booking_credential(self):
        f = self.fixture()
        s = f.svc
        start = time.time() + 3600
        st, a = s.create_booking(f.tok, f.wid, start, start + 60, idempotency_key="retry")
        self.assertEqual(st, 201)
        st, b = s.create_booking(f.tok, f.wid, start, start + 60, idempotency_key="retry")
        self.assertEqual(st, 200)
        self.assertEqual(a["booking"]["id"], b["booking"]["id"])
        self.assertEqual(a["booking_token"], b["booking_token"])
        self.assertEqual(s.create_booking(f.tok, f.wid, start, start + 120, idempotency_key="retry")[0], 409)
        self.assertEqual(s.booking_action(f.tok, f.wid, a["booking"]["id"], "confirm", b["booking_token"])[0], 200)

    def test_h09_provider_refund_proof_matches_amount_and_payment(self):
        r = RazorpayProvider("test_id", "test_secret",
            transport=lambda url, headers, data: (200, {"id": "rfnd_123", "payment_id": "pay_123", "amount": 123, "currency": "INR", "status": "processed"}))
        self.assertTrue(r.verify_refund("rfnd_123", "pay_123", 123))
        self.assertFalse(r.verify_refund("rfnd_123", "pay_456", 123))
        self.assertFalse(r.verify_refund("rfnd_123", "pay_123", 124))
        s = StripeProvider("test_key", transport=lambda url, headers, data: (200, {"id": "re_123", "payment_intent": "pi_123", "amount": 123, "currency": "inr", "status": "succeeded"}))
        self.assertTrue(s.verify_refund("re_123", "pi_123", 123))
        self.assertFalse(s.verify_refund("re_123", "pi_456", 123))
