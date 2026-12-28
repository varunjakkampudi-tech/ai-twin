import os, pathlib, time, unittest
from unittest.mock import patch
from backend.saas import SaaSService

ROOT = pathlib.Path(__file__).resolve().parents[2]

class AuditFinal(unittest.TestCase):
    def setUp(self):
        self.svc = SaaSService(expose_otp_for_tests=True)
        _, r = self.svc.request_otp("a@example.com")
        _, v = self.svc.verify_otp("a@example.com", r["_test_code"])
        self.tok = v["token"]
        self.ws = self.svc.list_workspaces(self.tok)[1]["workspaces"][0]["id"]

    def test_store_extracted_and_reexported(self):
        from backend.app import EncryptedStore as FromApp
        from backend.store import EncryptedStore as FromStore
        self.assertIs(FromApp, FromStore)

    def test_refund_fractional_amount_rejected_not_truncated(self):
        o = self.svc.admin.create_order(self.ws, "starter", 3499, status="paid")
        code, _ = self.svc.request_refund(self.tok, self.ws, o["id"], 1000.9,
                                          idempotency_key="frac")
        self.assertEqual(code, 400)
        code, _ = self.svc.request_refund(self.tok, self.ws, o["id"], float("nan"),
                                          idempotency_key="nan")
        self.assertEqual(code, 400)
        code, _ = self.svc.request_refund(self.tok, self.ws, o["id"], 1000.0,
                                          idempotency_key="whole")
        self.assertEqual(code, 201)

    def test_outbox_idempotency_conflict(self):
        code, _ = self.svc.enqueue_outbox("mail", {"a": 1}, idempotency_key="k")
        self.assertEqual(code, 201)
        code, r = self.svc.enqueue_outbox("mail", {"a": 1}, idempotency_key="k")
        self.assertEqual((code, r["deduplicated"]), (200, True))
        code, _ = self.svc.enqueue_outbox("mail", {"a": 2}, idempotency_key="k")
        self.assertEqual(code, 409)
        code, _ = self.svc.enqueue_outbox("sms", {"a": 1}, idempotency_key="k")
        self.assertEqual(code, 409)

    def test_outbox_invalid_stale_env_does_not_crash(self):
        self.svc.enqueue_outbox("mail", {}, idempotency_key="env")
        with patch.dict(os.environ, {"AI_TWIN_OUTBOX_STALE_SECONDS": "junk"}):
            out = self.svc.process_outbox(lambda kind, payload: None)
        self.assertEqual(out["delivered"], 1)

    def test_outbox_fresh_processing_row_not_reclaimed_or_stolen(self):
        _, r = self.svc.enqueue_outbox("mail", {}, idempotency_key="busy")
        with self.svc.lock:
            self.svc.db.execute(
                "UPDATE outbox_events SET status='processing',claimed_at=?,"
                "claim_token='other-worker' WHERE id=?", (time.time(), r["outbox_id"]))
            self.svc.db.commit()
        seen = []
        out = self.svc.process_outbox(lambda k, p: seen.append(k))
        self.assertEqual((out["delivered"], seen), (0, []))
        row = self.svc._one("SELECT status,claim_token FROM outbox_events WHERE id=?",
                            (r["outbox_id"],))
        self.assertEqual((row["status"], row["claim_token"]),
                         ("processing", "other-worker"))

    def test_saas_token_not_on_window_or_storage(self):
        js = (ROOT / "assets/app.js").read_text(encoding="utf-8")
        self.assertNotIn("window.__saasToken", js)
        self.assertIn("let saasToken = '';", js)
        self.assertNotIn("localStorage.setItem('twin-backend-token'", js)

    def test_overflow_guards_present(self):
        css = (ROOT / "assets/app.css").read_text(encoding="utf-8")
        for needle in (".actions>*", "overflow-wrap:anywhere",
                       "input,select,textarea{min-width:0}"):
            self.assertIn(needle, css)

if __name__ == "__main__":
    unittest.main()
