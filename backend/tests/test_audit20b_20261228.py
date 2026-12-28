import os, time, unittest
from unittest.mock import patch
from backend.saas import SaaSService
from backend.postgres import translate

class Audit20b(unittest.TestCase):
    def setUp(self):
        self.svc = SaaSService(expose_otp_for_tests=True)
        _, r = self.svc.request_otp("a@example.com"); _, v = self.svc.verify_otp("a@example.com", r["_test_code"])
        self.tok = v["token"]; self.ws = self.svc.list_workspaces(self.tok)[1]["workspaces"][0]["id"]
    def test_postgres_translate(self):
        self.assertEqual(translate("SELECT * FROM t WHERE id=?"), "SELECT * FROM t WHERE id=%s")
        self.assertIn("DOUBLE PRECISION", translate("CREATE TABLE t(x REAL)"))
        self.assertEqual(translate("BEGIN IMMEDIATE"), "BEGIN")
    def test_require_postgres_fail_closed(self):
        with patch.dict(os.environ, {"AI_TWIN_REQUIRE_POSTGRES": "1"}, clear=False):
            os.environ.pop("DATABASE_URL", None)
            with self.assertRaises(RuntimeError): SaaSService()
    def test_refund_replay_and_conflict(self):
        o = self.svc.admin.create_order(self.ws, "starter", 3499, status="paid")
        code, r = self.svc.request_refund(self.tok, self.ws, o["id"], 1000, idempotency_key="k1")
        self.assertEqual(code, 201)
        code2, r2 = self.svc.request_refund(self.tok, self.ws, o["id"], 1000, idempotency_key="k1")
        self.assertEqual((code2, r2["deduplicated"]), (200, True))
        code3, _ = self.svc.request_refund(self.tok, self.ws, o["id"], 2000, idempotency_key="k1")
        self.assertEqual(code3, 409)
    def test_refund_process_provider_ref_format(self):
        o = self.svc.admin.create_order(self.ws, "starter", 3499, status="paid")
        _, r = self.svc.request_refund(self.tok, self.ws, o["id"], 1000, idempotency_key="k2")
        rid = r["refund"]["id"]; self.svc.decide_refund({"email":"admin@example.com"}, rid, "approve")
        code, _ = self.svc.decide_refund({"email":"admin@example.com"}, rid, "process", provider_ref="x")
        self.assertEqual(code, 400)
        code, _ = self.svc.decide_refund({"email":"admin@example.com"}, rid, "process", provider_ref="rfnd_123456")
        self.assertEqual(code, 409)
    def test_booking_quota(self):
        now = time.time() + 86400
        for i in range(5):
            code, _ = self.svc.create_booking(self.tok, self.ws, now + i * 7200, now + i * 7200 + 3600, idempotency_key=f"b{i}")
            self.assertEqual(code, 201, i)
        code, r = self.svc.create_booking(self.tok, self.ws, now + 5 * 7200, now + 5 * 7200 + 3600, idempotency_key="b5")
        self.assertEqual(code, 429)
if __name__ == "__main__": unittest.main()
