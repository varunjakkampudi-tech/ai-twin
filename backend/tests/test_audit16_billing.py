"""Audit-16: billing/refund/outbox/late-payment/idempotency regressions."""
import hashlib
import hmac
import json
import time
import unittest

from backend.saas import RazorpayProvider, SaaSService, gst_breakdown

AMT = gst_breakdown("starter")["amount_paise"]


def login(svc, email):
    _, out = svc.request_otp(email)
    _, auth = svc.verify_otp(email, out["_test_code"])
    wid = svc.list_workspaces(auth["token"])[1]["workspaces"][0]["id"]
    return auth["token"], wid


class Billing16(unittest.TestCase):
    def setUp(self):
        self.svc = SaaSService(
            expose_otp_for_tests=True, admin_emails=["admin@example.com"],
            billing={"razorpay": RazorpayProvider(webhook_secret="whsec")})
        self.tok, self.wid = login(self.svc, "o@example.com")

    def seed(self, ref="order1", plan="starter", status="pending",
             expires=None):
        with self.svc.lock:
            self.svc.db.execute(
                "INSERT OR REPLACE INTO checkout_orders VALUES(?,?,?,?,?,?,?,?,?)",
                (ref, self.wid, plan, "razorpay",
                 gst_breakdown(plan)["amount_paise"], status, time.time(),
                 expires if expires is not None else time.time() + 3600,
                 time.time() if status == "paid" else None))
            self.svc.db.commit()

    def hook(self, payload):
        body = json.dumps(payload).encode()
        sig = hmac.new(b"whsec", body, hashlib.sha256).hexdigest()
        return self.svc.billing_webhook("razorpay", body, sig, payload)

    def pay(self, ref="order1", plan="starter", eid="e1", **kw):
        self.seed(ref, plan, **kw)
        st, out = self.hook({
            "event": "payment.captured", "workspace_id": self.wid,
            "plan": plan, "order_id": ref, "provider_ref": "pay_" + ref,
            "amount_paise": gst_breakdown(plan)["amount_paise"],
            "currency": "INR", "id": eid})
        self.assertEqual(st, 200, out)
        return out["order"]

    def refund_hook(self, amount, eid, ref="order1", pref=None, **extra):
        return self.hook({
            "event": "refund.processed", "workspace_id": self.wid,
            "plan": "starter", "order_id": ref,
            "provider_ref": pref or ("rf_" + eid), "amount_paise": amount,
            "currency": "INR", "id": eid, **extra})

    def sub(self):
        return self.svc._one(
            "SELECT * FROM subscriptions WHERE workspace_id=?", (self.wid,))

    def checkout_status(self, ref="order1"):
        return self.svc._one(
            "SELECT status FROM checkout_orders WHERE provider_ref=?",
            (ref,))["status"]

    def test_legacy_truncated_usage_replay_never_charges_twice(self):
        raw = "u" * 250
        self.assertEqual(self.svc.record_usage(self.tok, self.wid, 2,
                                              idempotency_key=raw)[0], 201)
        self.svc.db.execute("UPDATE usage_events SET idempotency_key=?",
                            (self.wid + ":" + raw[:200],))
        self.svc.db.commit()
        status, result = self.svc.record_usage(self.tok, self.wid, 2,
                                               idempotency_key=raw)
        self.assertEqual(status, 200)
        self.assertTrue(result["legacy_key_match"])
        self.assertEqual(self.svc.record_usage(self.tok, self.wid, 3,
                                              idempotency_key=raw)[0], 409)
        self.assertEqual(self.svc._one("SELECT SUM(minutes) n FROM usage_events")["n"], 2)

    def test_mixed_webhook_manual_full_refund_revokes_entitlement(self):
        from unittest.mock import patch
        order = self.pay()
        self.assertEqual(self.refund_hook(AMT // 2, "r1")[0], 200)
        admin_tok, _ = login(self.svc, "admin@example.com")
        admin = self.svc._user(admin_tok)
        status, result = self.svc.request_refund(
            self.tok, self.wid, order["id"], AMT - AMT // 2, idempotency_key="mixed")
        self.assertEqual(status, 201, result)
        rid = result["refund"]["id"]
        self.assertEqual(self.svc.decide_refund(admin, rid, "approve")[0], 200)
        with patch.object(self.svc.billing["razorpay"], "verify_refund", return_value=True):
            self.assertEqual(self.svc.decide_refund(
                admin, rid, "process", provider_ref="rf_mixed")[0], 200)
        self.assertEqual(self.checkout_status(), "refunded")
        self.assertEqual(self.svc.usage_summary(self.wid)["plan"], "trial")
        self.assertEqual(self.sub()["status"], "refunded")

    def test_same_charge_cumulative_updates_and_stale_replays(self):
        self.pay()
        for eid, total in (("r1", AMT // 2), ("r2", AMT),
                           ("r3", AMT // 2), ("r4", AMT)):
            status, result = self.hook({
                "event": "charge.refunded", "workspace_id": self.wid,
                "plan": "starter", "order_id": "order1", "provider_ref": "ch_same",
                "amount": AMT, "amount_refunded": total, "currency": "INR", "id": eid})
            self.assertEqual(status, 200, result)
        self.assertEqual(self.checkout_status(), "refunded")
        self.assertEqual(self.svc._one(
            "SELECT SUM(amount_paise) n FROM checkout_refund_ledger")["n"], AMT)
        self.assertEqual(len(self.svc._all("SELECT * FROM checkout_refund_ledger")), 2)

    # -- late / out-of-order failure ------------------------------------
    def test_failed_upgrade_does_not_past_due_paid_plan(self):
        self.pay()
        self.seed("order2", "pro")
        st, _ = self.hook({
            "event": "payment.failed", "workspace_id": self.wid,
            "plan": "pro", "order_id": "order2", "provider_ref": "pay2",
            "amount_paise": gst_breakdown("pro")["amount_paise"], "id": "f1"})
        self.assertEqual(st, 200)
        self.assertEqual((self.sub()["status"], self.sub()["plan"]),
                         ("active", "starter"))
        self.assertEqual(self.checkout_status("order2"), "failed")

    def test_due_renewal_failure_goes_past_due(self):
        self.pay()
        with self.svc.lock:
            self.svc.db.execute(
                "UPDATE subscriptions SET current_period_end=?",
                (time.time() - 60,))
            self.svc.db.commit()
        self.seed("order2", "starter")
        st, _ = self.hook({
            "event": "payment.failed", "workspace_id": self.wid,
            "plan": "starter", "order_id": "order2", "provider_ref": "pay2",
            "amount_paise": AMT, "id": "f1"})
        self.assertEqual(st, 200)
        self.assertEqual(self.sub()["status"], "past_due")

    def test_late_failure_after_paid_ignored(self):
        self.pay()
        st, out = self.hook({
            "event": "payment.failed", "workspace_id": self.wid,
            "plan": "starter", "order_id": "order1",
            "provider_ref": "pay_order1", "amount_paise": AMT, "id": "f9"})
        self.assertEqual(st, 200)
        self.assertTrue(out.get("ignored"))
        self.assertEqual(self.sub()["status"], "active")
        self.assertEqual(self.checkout_status(), "paid")
        self.assertEqual(
            self.svc._all("SELECT * FROM orders WHERE status='failed'"), [])

    def test_late_success_after_failure_and_expiry_activates(self):
        self.seed(expires=time.time() - 3600)
        st, _ = self.hook({
            "event": "payment.failed", "workspace_id": self.wid,
            "plan": "starter", "order_id": "order1", "provider_ref": "p1",
            "amount_paise": AMT, "id": "f1"})
        self.assertEqual(st, 200)
        st, out = self.hook({
            "event": "payment.captured", "workspace_id": self.wid,
            "plan": "starter", "order_id": "order1", "provider_ref": "p1",
            "amount_paise": AMT, "id": "e2"})
        self.assertEqual(st, 200, out)
        self.assertTrue(out["activated"])
        self.assertEqual(self.checkout_status(), "paid")

    def test_early_renewal_extends_period(self):
        self.pay()
        end1 = self.sub()["current_period_end"]
        self.pay("order2", eid="e2")
        self.assertAlmostEqual(
            self.sub()["current_period_end"] - end1, 30 * 86400, delta=5)

    # -- refunds ---------------------------------------------------------
    def test_partial_refunds_accumulate_to_full(self):
        self.pay()
        self.assertEqual(self.refund_hook(AMT // 2, "r1")[0], 200)
        self.assertEqual(self.checkout_status(), "partially_refunded")
        self.assertEqual(self.svc.usage_summary(self.wid)["plan"], "starter")
        self.assertEqual(self.refund_hook(AMT - AMT // 2, "r2")[0], 200)
        self.assertEqual(self.checkout_status(), "refunded")
        self.assertEqual(self.svc.usage_summary(self.wid)["plan"], "trial")
        # Nothing left to refund.
        self.assertEqual(self.refund_hook(1, "r3")[0], 409)

    def test_over_refund_and_double_full_rejected(self):
        self.pay()
        self.assertEqual(self.refund_hook(int(AMT * 0.6), "r1")[0], 200)
        self.assertEqual(self.refund_hook(int(AMT * 0.6), "r2")[0], 409)
        self.assertEqual(self.checkout_status(), "partially_refunded")

    def test_success_after_refund_does_not_resurrect(self):
        self.pay()
        self.assertEqual(self.refund_hook(AMT, "r1")[0], 200)
        st, _ = self.hook({
            "event": "payment.captured", "workspace_id": self.wid,
            "plan": "starter", "order_id": "order1",
            "provider_ref": "pay_new", "amount_paise": AMT, "id": "e9"})
        self.assertEqual(st, 409)
        self.assertEqual(self.svc.usage_summary(self.wid)["plan"], "trial")
        self.assertEqual(self.checkout_status(), "refunded")
        self.assertEqual(len(self.svc._all(
            "SELECT * FROM orders WHERE status='paid'")), 0)

    def test_webhook_refund_blocks_manual_double_refund(self):
        order = self.pay()
        self.assertEqual(self.refund_hook(AMT, "r1")[0], 200)
        self.assertEqual(self.svc._one(
            "SELECT status FROM orders WHERE id=?", (order["id"],))["status"],
            "refunded")
        self.assertEqual(self.svc.request_refund(
            self.tok, self.wid, order["id"], AMT,
            idempotency_key="m1")[0], 409)

    def test_manual_refund_syncs_checkout_and_webhook_dedups(self):
        order = self.pay()
        admin_tok, _ = login(self.svc, "admin@example.com")
        admin = self.svc._user(admin_tok)
        st, out = self.svc.request_refund(
            self.tok, self.wid, order["id"], AMT // 2, idempotency_key="m1")
        self.assertEqual(st, 201, out)
        rid = out["refund"]["id"]
        self.assertEqual(self.svc.decide_refund(admin, rid, "approve")[0], 200)
        self.assertEqual(self.svc.decide_refund(
            admin, rid, "process", provider_ref="rf_manual1")[0], 409)
        from unittest.mock import patch
        with patch.object(self.svc.billing["razorpay"], "verify_refund", return_value=True) as verify:
            self.assertEqual(self.svc.decide_refund(
                admin, rid, "process", provider_ref="rf_manual1")[0], 200)
            verify.assert_called_once_with("rf_manual1", order["provider_ref"], AMT // 2)
        self.assertEqual(self.checkout_status(), "partially_refunded")
        # Provider webhook confirming the same refund: deduplicated.
        st, out = self.refund_hook(AMT // 2, "r1", pref="rf_manual1")
        self.assertEqual(st, 200)
        self.assertTrue(out.get("deduplicated"))
        # Remaining half can still arrive by webhook, exactly once.
        self.assertEqual(self.refund_hook(AMT - AMT // 2, "r2")[0], 200)
        self.assertEqual(self.checkout_status(), "refunded")
        self.assertEqual(self.refund_hook(1, "r3")[0], 409)

    def test_refund_created_ignored_processed_counts_once(self):
        self.pay()
        st, out = self.hook({
            "event": "refund.created", "workspace_id": self.wid,
            "plan": "starter", "order_id": "order1", "provider_ref": "rf1",
            "amount_paise": AMT, "id": "rc1"})
        self.assertEqual(st, 200)
        self.assertTrue(out.get("ignored"))
        self.assertEqual(self.checkout_status(), "paid")
        self.assertEqual(self.refund_hook(AMT, "rp1", pref="rf1")[0], 200)
        self.assertEqual(self.checkout_status(), "refunded")

    def test_stripe_cumulative_amount_refunded(self):
        self.pay()
        for eid, cumulative in (("r1", AMT // 2), ("r2", AMT)):
            st, out = self.hook({
                "event": "charge.refunded", "workspace_id": self.wid,
                "plan": "starter", "order_id": "order1",
                "provider_ref": "ch_" + eid, "amount": AMT,
                "amount_refunded": cumulative, "currency": "INR", "id": eid})
            self.assertEqual(st, 200, out)
        self.assertEqual(self.checkout_status(), "refunded")
        ledger = self.svc._one(
            "SELECT SUM(amount_paise) s FROM checkout_refund_ledger")
        self.assertEqual(int(ledger["s"]), AMT)

    # -- Stripe async late payment ---------------------------------------
    def test_checkout_completed_unpaid_is_pending_not_failure(self):
        self.seed("cs_1")
        st, out = self.hook({
            "event": "checkout.session.completed", "workspace_id": self.wid,
            "plan": "starter", "order_id": "cs_1", "provider_ref": "cs_1",
            "amount_paise": AMT, "payment_status": "unpaid", "id": "s1"})
        self.assertEqual(st, 200)
        self.assertTrue(out.get("pending_payment"))
        self.assertEqual(self.checkout_status("cs_1"), "pending")
        st, out = self.hook({
            "event": "checkout.session.async_payment_succeeded",
            "workspace_id": self.wid, "plan": "starter", "order_id": "cs_1",
            "provider_ref": "cs_1", "amount_paise": AMT,
            "payment_status": "paid", "id": "s2"})
        self.assertEqual(st, 200, out)
        self.assertTrue(out["activated"])

    # -- checkout idempotency / collision --------------------------------
    def test_checkout_never_replaces_paid_or_other_tenant(self):
        self.pay()

        class Fake:
            name = "razorpay"
            def create_checkout(self, wid, plan, su="", cu=""):
                return {"order_id": "order1", "amount_paise": AMT}
            def verify_webhook(self, body, sig):
                return True
        self.svc.billing["razorpay"] = Fake()
        self.assertEqual(self.svc.checkout(self.tok, self.wid, "starter")[0],
                         409)
        self.assertEqual(self.checkout_status(), "paid")

    def test_checkout_provider_amount_mismatch_rejected(self):
        class Fake:
            name = "razorpay"
            def create_checkout(self, wid, plan, su="", cu=""):
                return {"order_id": "orderX", "amount_paise": 1}
            def verify_webhook(self, body, sig):
                return True
        self.svc.billing["razorpay"] = Fake()
        self.assertEqual(self.svc.checkout(self.tok, self.wid, "starter")[0],
                         502)
        self.assertIsNone(self.svc._one(
            "SELECT * FROM checkout_orders WHERE provider_ref='orderX'"))

    # -- idempotency keys --------------------------------------------------
    def test_long_idempotency_keys_do_not_collide(self):
        order = self.pay()
        prefix = "k" * 250
        st1, _ = self.svc.request_refund(
            self.tok, self.wid, order["id"], 1000,
            idempotency_key=prefix + "A")
        st2, _ = self.svc.request_refund(
            self.tok, self.wid, order["id"], 1000,
            idempotency_key=prefix + "B")
        self.assertEqual((st1, st2), (201, 201))
        # Exact replay of the long key still deduplicates.
        st3, out3 = self.svc.request_refund(
            self.tok, self.wid, order["id"], 1000,
            idempotency_key=prefix + "A")
        self.assertEqual(st3, 200)
        self.assertTrue(out3["deduplicated"])


class Outbox16(unittest.TestCase):
    def setUp(self):
        self.svc = SaaSService(expose_otp_for_tests=True)

    def test_legacy_outbox_key_replay_and_payload_conflict(self):
        raw = "k" * 250
        self.assertEqual(self.svc.enqueue_outbox("mail", {"x": 1}, raw)[0], 201)
        self.svc.db.execute("UPDATE outbox_events SET idempotency_key=?", (raw[:200],))
        self.svc.db.commit()
        self.assertEqual(self.svc.enqueue_outbox("mail", {"x": 1}, raw)[0], 200)
        self.assertEqual(self.svc.enqueue_outbox("mail", {"x": 2}, raw)[0], 409)
        self.assertEqual(len(self.svc._all("SELECT * FROM outbox_events")), 1)

    def test_stale_nonidempotent_claim_cannot_report_delivery(self):
        _, result = self.svc.enqueue_outbox("mail", {}, "lost-claim")
        oid = result["outbox_id"]
        def handler(kind, payload):
            with self.svc.lock:
                self.svc.db.execute("UPDATE outbox_events SET claimed_at=? WHERE id=?",
                                    (time.time() - 9999, oid))
                self.svc.db.commit()
            reaped = self.svc.process_outbox(
                lambda k, p: self.fail("ambiguous delivery replayed"), idempotent_handler=True)
            self.assertEqual(reaped["dead"], 1)
        result = self.svc.process_outbox(handler)
        self.assertEqual(result["delivered"], 0)
        self.assertEqual(result["lost_claim"], 1)
        self.assertEqual(self.svc._one(
            "SELECT status FROM outbox_events WHERE id=?", (oid,))["status"], "dead")

    def test_invalid_payloads_fail_cleanly(self):
        self.assertEqual(self.svc.enqueue_outbox("mail", {"x": {1, 2}})[0],
                         400)
        self.assertEqual(self.svc.enqueue_outbox("mail", [1, 2])[0], 400)
        self.assertEqual(self.svc.enqueue_outbox("", {})[0], 400)
        self.assertEqual(
            self.svc.enqueue_outbox("mail", {"x": "y" * 20000})[0], 413)

    def test_replay_compares_normalised_payload(self):
        self.assertEqual(self.svc.enqueue_outbox(
            "mail", {1: "a"}, idempotency_key="k")[0], 201)
        st, out = self.svc.enqueue_outbox(
            "mail", {"1": "a"}, idempotency_key="k")
        self.assertEqual(st, 200)
        self.assertTrue(out["deduplicated"])

    def test_long_outbox_keys_do_not_collide(self):
        prefix = "k" * 250
        self.assertEqual(self.svc.enqueue_outbox(
            "mail", {"a": 1}, idempotency_key=prefix + "A")[0], 201)
        self.assertEqual(self.svc.enqueue_outbox(
            "mail", {"a": 1}, idempotency_key=prefix + "B")[0], 201)

    def test_stale_claim_counts_attempt_and_dead_letters(self):
        _, r = self.svc.enqueue_outbox("mail", {}, idempotency_key="stale")
        with self.svc.lock:
            self.svc.db.execute(
                "UPDATE outbox_events SET status='processing',claimed_at=?,"
                "attempts=4 WHERE id=?", (time.time() - 9999, r["outbox_id"]))
            self.svc.db.commit()
        seen = []
        out = self.svc.process_outbox(
            lambda k, p: seen.append(k), max_attempts=5)
        self.assertEqual((out["delivered"], out["dead"], seen), (0, 1, []))
        row = self.svc._one("SELECT status,attempts FROM outbox_events "
                            "WHERE id=?", (r["outbox_id"],))
        self.assertEqual((row["status"], row["attempts"]), ("dead", 5))

    def test_stale_claim_under_max_redelivers_only_with_idempotent_handler(self):
        _, r = self.svc.enqueue_outbox("mail", {}, idempotency_key="stale2")
        with self.svc.lock:
            self.svc.db.execute(
                "UPDATE outbox_events SET status='processing',claimed_at=?,"
                "attempts=1,claim_idempotent=1 WHERE id=?", (time.time() - 9999, r["outbox_id"]))
            self.svc.db.commit()
        out = self.svc.process_outbox(lambda k, p: None, max_attempts=5,
                                      idempotent_handler=True)
        self.assertEqual(out["delivered"], 1)
        row = self.svc._one("SELECT status,attempts FROM outbox_events "
                            "WHERE id=?", (r["outbox_id"],))
        # 1 prior + 1 crashed attempt + 1 successful delivery.
        self.assertEqual((row["status"], row["attempts"]), ("delivered", 3))


if __name__ == "__main__":
    unittest.main()
