import unittest

from backend.saas import SaaSService


def login(svc, email):
    _, out = svc.handle("POST", ["auth", "otp"], {"email": email})
    status, out = svc.handle(
        "POST", ["auth", "verify"],
        {"email": email, "code": out["_test_code"]})
    assert status == 200, out
    return out["token"], out["user_id"]


class AdminConsoleTests(unittest.TestCase):
    def setUp(self):
        self.svc = SaaSService(expose_otp_for_tests=True)
        self.admin_token, self.admin_id = login(
            self.svc, "varun.jakkampudi14@gmail.com")
        self.user_token, self.user_id = login(self.svc, "client@example.com")

    def admin(self, method, parts, payload=None, headers=None):
        return self.svc.handle(method, parts, payload or {},
                               token=self.admin_token, headers=headers or {})

    def test_non_admin_forbidden_and_business_email_allowed(self):
        status, _ = self.svc.handle("GET", ["admin", "overview"], {},
                                    token=self.user_token)
        self.assertEqual(status, 403)
        biz_token, _ = login(self.svc, "hello@viswatra.com")
        status, out = self.svc.handle("GET", ["admin", "overview"], {},
                                      token=biz_token)
        self.assertEqual(status, 200)
        self.assertIn("metrics_24h", out)
        self.assertEqual(out["metrics_24h"]["error_rate_target_pct"], 0.5)

    def test_error_rate_alert_and_signin_errors(self):
        for _ in range(30):
            self.svc.admin.record_api("GET", "/v1/saas/plans", 200, 5)
        for _ in range(2):
            self.svc.handle("POST", ["auth", "verify"],
                            {"email": "client@example.com", "code": "000000"})
        status, out = self.admin("GET", ["admin", "metrics"])
        self.assertEqual(status, 200)
        self.assertGreaterEqual(out["signin"]["failed"], 2)
        self.assertTrue(out["error_rate_alert"])
        status, out = self.admin("GET", ["admin", "errors"],
                                 headers={"_query": {"state": "open"}})
        kinds = {e["kind"] for e in out["errors"]}
        self.assertIn("signin", kinds)

    def test_lookup_by_user_id_finds_errors_tickets_orders(self):
        self.svc.admin.record_error("frontend", "boom token=secret123",
                                    user_id=self.user_id)
        status, ticket = self.svc.handle(
            "POST", ["support", "tickets"],
            {"subject": "Help", "body": "Broken", "priority": "high"},
            token=self.user_token)
        self.assertEqual(status, 201)
        order = self.svc.admin.create_order("ws1", "starter", 3499,
                                            user_id=self.user_id)
        status, out = self.admin(
            "GET", ["admin", "lookup"],
            headers={"_query": {"q": self.user_id}})
        self.assertEqual(status, 200)
        self.assertEqual(out["users"][0]["id"], self.user_id)
        self.assertTrue(out["errors"] and out["tickets"] and out["orders"])
        self.assertNotIn("secret123", out["errors"][0]["message"])
        status, inv = self.admin(
            "GET", ["admin", "orders", order["id"], "invoice"])
        self.assertEqual(status, 200)
        self.assertIn(order["invoice_no"], inv["html"])
        self.assertIn("GST", inv["html"])

    def test_ticket_lifecycle_and_privacy(self):
        _, ticket = self.svc.handle(
            "POST", ["support", "tickets"],
            {"subject": "Billing", "body": "Invoice please"},
            token=self.user_token)
        tid = ticket["id"]
        # Another user cannot see it.
        other_token, _ = login(self.svc, "other@example.com")
        status, _ = self.svc.handle(
            "GET", ["support", "tickets", tid], {}, token=other_token)
        self.assertEqual(status, 404)
        status, out = self.admin(
            "POST", ["admin", "tickets", tid],
            {"message": "Fixed, please check", "status": "resolved"})
        self.assertEqual(status, 200)
        self.assertEqual(out["ticket"]["status"], "resolved")
        self.assertEqual(out["messages"][0]["author"], "support")

    def test_analytics_cookies_logs_download(self):
        self.svc.handle("POST", ["consent", "cookies"],
                        {"analytics": True, "marketing": False},
                        token=self.user_token)
        self.svc.handle("POST", ["analytics", "events"],
                        {"name": "page_view", "page": "/studio"},
                        token=self.user_token)
        status, out = self.admin("GET", ["admin", "analytics"])
        self.assertEqual(status, 200)
        self.assertTrue(out["top_events"])
        self.assertTrue(out["cookie_consents"])
        status, logs = self.admin(
            "GET", ["admin", "logs"],
            headers={"_query": {"format": "csv"}})
        self.assertEqual(status, 200)
        self.assertTrue(logs["filename"].endswith(".csv"))
        self.assertIn("route", logs["content"])

    def test_error_ingest_and_resolve(self):
        status, out = self.svc.handle(
            "POST", ["errors"],
            {"kind": "frontend", "message": "Crash", "route": "#/live"},
            token=self.user_token)
        self.assertEqual(status, 201)
        status, out = self.admin(
            "PATCH", ["admin", "errors", out["error_id"]],
            {"state": "resolved", "note": "fixed"})
        self.assertEqual(status, 200)


if __name__ == "__main__":
    unittest.main()
