import json
import unittest

from backend.saas import EmailSender, RazorpayProvider, SaaSService


def login(svc, email):
    _, out = svc.request_otp(email)
    status, out = svc.verify_otp(email, out["_test_code"])
    assert status == 200, out
    return out["token"]


class SaaSTests(unittest.TestCase):
    def setUp(self):
        self.svc = SaaSService(expose_otp_for_tests=True,
                               billing={"razorpay": RazorpayProvider(
                                   webhook_secret="whsec")})

    def test_otp_auth_workspace_and_logout(self):
        token = login(self.svc, "a@example.com")
        status, out = self.svc.list_workspaces(token)
        self.assertEqual(status, 200)
        self.assertEqual(out["workspaces"][0]["role"], "owner")
        self.svc.logout(token)
        self.assertEqual(self.svc.list_workspaces(token)[0], 401)

    def test_otp_wrong_code_and_attempts(self):
        _, out = self.svc.request_otp("b@example.com")
        self.assertEqual(
            self.svc.verify_otp("b@example.com", "000000")[0]
            if out["_test_code"] != "000000" else 401, 401)

    def test_invite_rbac_and_tenant_isolation(self):
        owner = login(self.svc, "owner@example.com")
        wid = self.svc.list_workspaces(owner)[1]["workspaces"][0]["id"]
        with self.svc.lock:
            self.svc.db.execute("UPDATE workspaces SET plan='starter' WHERE id=?",(wid,)); self.svc.db.commit()
        _, invite = self.svc.invite(owner, wid, "mem@example.com", "member")
        member = login(self.svc, "mem@example.com")
        self.assertEqual(
            self.svc.accept_invite(member, invite["invite_token"])[0], 200)
        # member cannot invite or checkout or view analytics
        self.assertEqual(self.svc.invite(member, wid, "x@example.com")[0],
                         403)
        self.assertEqual(self.svc.admin_analytics(member, wid)[0], 403)
        outsider = login(self.svc, "out@example.com")
        self.assertEqual(self.svc.members(outsider, wid)[0], 403)

    def test_metering_cap_idempotency_and_dispatch(self):
        token = login(self.svc, "c@example.com")
        wid = self.svc.list_workspaces(token)[1]["workspaces"][0]["id"]
        self.assertEqual(self.svc.record_usage(
            token, wid, 6, idempotency_key="k1")[0], 201)
        status, out = self.svc.record_usage(
            token, wid, 6, idempotency_key="k1")
        self.assertTrue(out["deduplicated"])
        self.assertEqual(self.svc.record_usage(token, wid, 5)[0], 402)
        _, dispatch = self.svc.dispatch_config(token, wid)
        self.assertEqual(dispatch["usage"]["remaining_minutes"], 4)

    def test_billing_webhook_signature_and_plan_upgrade(self):
        token = login(self.svc, "d@example.com")
        wid = self.svc.list_workspaces(token)[1]["workspaces"][0]["id"]
        # no live keys -> checkout fail-closed
        self.assertEqual(self.svc.checkout(token, wid, "starter")[0], 503)
        from backend.saas import gst_breakdown
        payload = {"workspace_id": wid, "plan": "starter",
                   "event": "payment.captured", "provider_ref": "pay_1",
                   "amount_paise": gst_breakdown("starter")["amount_paise"],
                   "idempotency_key": "evt1"}
        body = json.dumps(payload).encode()
        import hashlib
        import hmac
        sig = hmac.new(b"whsec", body, hashlib.sha256).hexdigest()
        self.assertEqual(self.svc.billing_webhook(
            "razorpay", body, "bad", payload)[0], 401)
        import time as _t
        with self.svc.lock:
            self.svc.db.execute("INSERT OR REPLACE INTO checkout_orders VALUES(?,?,?,?,?,'pending',?,?,NULL)",
                ("pay_1",wid,"starter","razorpay",gst_breakdown("starter")["amount_paise"],_t.time(),_t.time()+3600))
            self.svc.db.commit()
        self.assertEqual(self.svc.billing_webhook(
            "razorpay", body, sig, payload)[0], 200)
        self.assertEqual(self.svc.usage_summary(wid)["included_minutes"],
                         250)

    def test_privacy_export_delete(self):
        token = login(self.svc, "e@example.com")
        self.svc.privacy(token, {"training_opt_out": True})
        self.assertEqual(self.svc.export_user(token)[1]["user"]["email"],
                         "e@example.com")
        self.assertEqual(self.svc.delete_user(token)[0], 200)
        self.assertEqual(self.svc.export_user(token)[0], 401)

    def test_router_plans(self):
        status, out = self.svc.handle("GET", ["plans"], {})
        self.assertEqual(status, 200)
        self.assertEqual(out["plans"]["pro"]["price_inr"], 9999)

class ResendSenderTests(unittest.TestCase):
    def test_fail_closed_without_key_or_sender(self):
        calls = []
        def transport(*args):
            calls.append(args)
            return 200
        for sender in (EmailSender(transport=transport),
                       EmailSender(api_key="re_test", transport=transport),
                       EmailSender(sender="otp@example.com",
                                   transport=transport),
                       EmailSender(api_key="re_test", sender="not-an-email",
                                   transport=transport)):
            self.assertFalse(sender.configured)
            self.assertFalse(sender.send_otp("user@example.com", "123456"))
        self.assertEqual(calls, [])  # never a fake send

    def test_real_resend_api_call_shape(self):
        seen = {}
        def transport(url, headers, payload, timeout):
            seen.update(url=url, headers=headers,
                        payload=json.loads(payload), timeout=timeout)
            return 200
        sender = EmailSender(api_key="re_test",
                             sender="otp@example.com",
                             sender_name="AI Twin", transport=transport)
        self.assertTrue(sender.configured)
        self.assertTrue(sender.send_otp("User@Example.com", "123456"))
        self.assertEqual(seen["url"], "https://api.resend.com/emails")
        self.assertEqual(seen["headers"]["Authorization"], "Bearer re_test")
        self.assertEqual(seen["payload"]["from"],
                         "AI Twin <otp@example.com>")
        self.assertEqual(seen["payload"]["to"], ["user@example.com"])
        self.assertIn("123456", seen["payload"]["text"])
        self.assertGreater(seen["timeout"], 0)

    def test_http_and_network_errors_fail_closed(self):
        for transport in (lambda *a: 422, lambda *a: 500):
            sender = EmailSender(api_key="re_test",
                                 sender="otp@example.com",
                                 transport=transport)
            self.assertFalse(sender.send_otp("user@example.com", "123456"))
        def boom(*args):
            raise TimeoutError("slow")
        sender = EmailSender(api_key="re_test", sender="otp@example.com",
                             transport=boom)
        self.assertFalse(sender.send_otp("user@example.com", "123456"))
        self.assertFalse(sender.send_otp("not-an-email", "123456"))

    def test_from_env_and_header_safety(self):
        sender = EmailSender.from_env({
            "RESEND_API_KEY": "re_test",
            "RESEND_FROM_EMAIL": "otp@example.com",
            "RESEND_FROM_NAME": "AI Twin\r\nBcc: x@example.com",
        })
        self.assertTrue(sender.configured)
        seen = {}
        sender._transport = lambda url, headers, payload, timeout: (
            seen.update(payload=json.loads(payload)) or 201)
        self.assertTrue(sender.send_otp("user@example.com", "123456"))
        self.assertNotIn("\r", seen["payload"]["from"])
        self.assertNotIn("\n", seen["payload"]["from"])

    def test_backend_config_env_and_health_flag(self):
        from backend.app import BackendApp, BackendConfig
        cfg = BackendConfig.from_env({
            "BACKEND_API_TOKEN": "t" * 32,
            "RESEND_API_KEY": "re_test",
            "RESEND_FROM_EMAIL": "otp@example.com",
            "RESEND_FROM_NAME": "AI Twin",
        })
        self.assertTrue(cfg.email_configured)
        self.assertNotIn("re_test", repr(cfg))
        import tempfile
        from pathlib import Path
        cfg.data_dir = Path(tempfile.mkdtemp())
        app = BackendApp(cfg)
        status, body = app.handle("GET", "/health", {}, b"")
        self.assertEqual(status, 200)
        self.assertTrue(body["email_configured"])
        bare = BackendConfig.from_env({})
        self.assertFalse(bare.email_configured)


if __name__ == "__main__":
    unittest.main()
