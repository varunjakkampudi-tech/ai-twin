"""Audit-loop fixes: billing idempotency/reconciliation, privacy
deletion all stores, observability, providers, RBAC evidence."""
import unittest

from backend.observability import evaluate_alerts, rollback_plan
from backend.providers import provider_status
from backend.saas import SaaSService
from backend.security import SECURITY_HEADERS, Principal, required_role


def make():
    svc = SaaSService(db_path=":memory:", expose_otp_for_tests=True)
    _, out = svc.request_otp("owner@example.com")
    _, auth = svc.verify_otp("owner@example.com", out["_test_code"])
    return svc, auth["token"]


class BillingTests(unittest.TestCase):
    def test_order_idempotent_and_reconciliation_balanced(self):
        svc, token = make()
        wid = svc.list_workspaces(token)[1]["workspaces"][0]["id"]
        o1 = svc.admin.create_order(wid, "pro", 9999, idempotency_key="k1")
        o2 = svc.admin.create_order(wid, "pro", 9999, idempotency_key="k1")
        self.assertEqual(o1["id"], o2["id"])
        svc.db.execute("INSERT INTO billing_events(id,workspace_id,provider,event,amount_inr,idempotency_key,created_at) VALUES('e1',?,'razorpay','payment.captured',9999,'k1',0)", (wid,))
        svc.db.commit()
        admin = {"email": "varun.jakkampudi14@gmail.com"}
        status, out = svc.admin.billing_reconciliation(admin)
        self.assertEqual(status, 200)
        self.assertTrue(out["balanced"], out)


class PrivacyTests(unittest.TestCase):
    def test_delete_clears_telemetry_and_tokens(self):
        svc, token = make()
        uid = svc._user(token)["id"]
        svc.admin.record_api("GET", "/v1/saas/plans", 200, 5, user_id=uid)
        svc.db.execute("INSERT INTO analytics_events VALUES('a1',0,'x',?,'','','{}')", (uid,))
        svc.db.commit()
        self.assertEqual(svc.delete_user(token)[0], 200)
        for table in ("api_events", "analytics_events"):
            rows = svc.db.execute(f"SELECT user_id FROM {table}").fetchall()
            self.assertTrue(all(r[0] == "" for r in rows), table)
        self.assertEqual(svc.db.execute(
            "SELECT COUNT(*) FROM auth_tokens WHERE user_id=?", (uid,)).fetchone()[0], 0)

    def test_retention_purge(self):
        svc, _ = make()
        svc.admin.record_api("GET", "/x", 200, 1)
        svc.db.execute("UPDATE api_events SET ts=0"); svc.db.commit()
        status, out = svc.admin.retention_purge(
            {"email": "varun.jakkampudi14@gmail.com"}, days=90)
        self.assertEqual((status, out["purged"]["api_events"]), (200, 1))


class ObservabilityTests(unittest.TestCase):
    def test_alerts_and_rollback(self):
        alerts = evaluate_alerts({"total_requests": 100, "error_rate_pct": 6,
                                  "latency_ms": {"p95": 900},
                                  "signin": {"failed": 12}})
        self.assertEqual({a["kind"] for a in alerts},
                         {"error_rate", "latency_p95", "signin_failures"})
        self.assertTrue(alerts[0]["rollback_recommended"])
        self.assertTrue(rollback_plan("a", "b")["requires_owner_approval"])
        self.assertEqual(evaluate_alerts({"total_requests": 0}), [])

    def test_providers_fail_closed(self):
        st = provider_status({})
        self.assertTrue(all(not v["configured"] for v in st.values()))
        st = provider_status({"DEEPGRAM_API_KEY": "x"})
        self.assertEqual(st["deepgram"]["health"], "unknown")


class RbacEvidenceTests(unittest.TestCase):
    def test_role_matrix(self):
        cases = [(("POST", ["v1", "sessions", "s", "control"]), "operator"),
                 (("GET", ["v1", "metrics"]), "admin"),
                 (("POST", ["v1", "operator-tokens"]), "admin")]
        for (method, parts), role in cases:
            self.assertEqual(required_role(method, parts), role)
        self.assertFalse(Principal("o", "member").has_role("operator"))
        self.assertFalse(Principal("o", "agent").has_role("member"))
        for h in ("Content-Security-Policy", "Strict-Transport-Security",
                   "X-Content-Type-Options", "Referrer-Policy"):
            self.assertIn(h, SECURITY_HEADERS)


if __name__ == "__main__":
    unittest.main()
