import os, sqlite3, sys, tempfile, time, unittest
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "ops"))
from backend.saas import SaaSService

def svc(admin=None):
    s = SaaSService(expose_otp_for_tests=True, admin_emails=admin or ["boss@example.com"])
    return s

def login(s, email):
    _, out = s.request_otp(email, "client-a")
    st, out = s.verify_otp(email, out["_test_code"])
    assert st == 200, out
    wid = s.list_workspaces(out["token"])[1]["workspaces"][0]["id"]
    return out["token"], wid

class Audit23(unittest.TestCase):
    def test_otp_per_email_rotating_client(self):
        s = svc()
        for i in range(3):
            self.assertEqual(s.request_otp("a@example.com", f"ip-{i}")[0], 200)
        self.assertEqual(s.request_otp("a@example.com", "ip-new")[0], 429)
        self.assertEqual(s.request_otp("a+tag@example.com", "ip-x")[0], 429)

    def test_booking_ttl_token_duplicate_expiry_release(self):
        s = svc(); tok, wid = login(s, "u@example.com")
        start = time.time() + 3600
        st, out = s.create_booking(tok, wid, start, start + 1800, ttl_seconds=60, idempotency_key="b1")
        self.assertEqual(st, 201); bid = out["booking"]["id"]
        # duplicate overlap + slot conflict
        self.assertEqual(s.create_booking(tok, wid, start + 60, start + 900)[0], 409)
        # idempotent replay
        st2, out2 = s.create_booking(tok, wid, start, start + 1800, idempotency_key="b1")
        self.assertTrue(out2["deduplicated"])
        # wrong token cannot confirm
        self.assertEqual(s.booking_action(tok, wid, bid, "confirm", "wrong")[0], 403)
        self.assertEqual(s.booking_action(tok, wid, bid, "confirm", out["booking_token"])[1]["booking"]["status"], "confirmed")
        # expiry releases held slot
        st, out3 = s.create_booking(tok, wid, start + 7200, start + 9000, ttl_seconds=60)
        self.assertEqual(st, 201)
        with s.lock:
            s.db.execute("UPDATE bookings SET expires_at=? WHERE id=?", (time.time() - 1, out3["booking"]["id"])); s.db.commit()
        self.assertEqual(s._release_expired_bookings(), 1)
        self.assertEqual(s.create_booking(tok, wid, start + 7200, start + 9000)[0], 201)

    def test_outbox_dlq_and_retry(self):
        s = svc(); tok, _ = login(s, "boss@example.com")
        admin = s._user(tok)
        s.enqueue_outbox("email", {"x": 1}, "k1")
        self.assertTrue(s.enqueue_outbox("email", {"x": 1}, "k1")[1]["deduplicated"])
        self.assertEqual(s.enqueue_outbox("email", {"api_key": "x"})[0], 400)
        for _ in range(5):
            with s.lock:
                s.db.execute("UPDATE outbox_events SET next_attempt_at=0"); s.db.commit()
            s.process_outbox(lambda k, p: (_ for _ in ()).throw(RuntimeError("boom")), max_attempts=5)
        st, out = s.admin_outbox(admin)
        self.assertEqual(len(out["dead_letter"]), 1)
        oid = out["dead_letter"][0]["id"]
        self.assertEqual(s.admin_outbox(admin, "retry", oid)[0], 200)
        self.assertEqual(s.process_outbox(lambda k, p: None)["delivered"], 1)

    def test_feedback_and_flags(self):
        s = svc(); tok, wid = login(s, "boss@example.com"); admin = s._user(tok)
        self.assertEqual(s.submit_feedback(tok, 5, "great", wid)[0], 201)
        self.assertEqual(s.submit_feedback(tok, 9)[0], 400)
        self.assertEqual(s.admin.feature_flags(admin, {"name": "new_ui", "enabled": True, "rollout_pct": 0})[0], 200)
        self.assertFalse(s.admin.flag_enabled("new_ui", "user-1"))
        self.assertEqual(s.admin.feature_flags(admin, {"name": "x", "enabled": "yes"})[0], 400)
        self.assertEqual(s.admin.feature_flags(admin, {"name": "ok_flag", "enabled": True, "rollout_pct": 101})[0], 400)

    def test_refund_fail_retry_and_reconciliation(self):
        s = svc(); tok, wid = login(s, "boss@example.com"); admin = s._user(tok)
        order = s.admin.create_order(wid, "starter", 3499, status="paid", idempotency_key="o1")
        st, out = s.request_refund(tok, wid, order["id"], 10000, "x", "r1")
        self.assertEqual(st, 201); rid = out["refund"]["id"]
        self.assertEqual(s.decide_refund(admin, rid, "approve")[0], 200)
        st, out = s.decide_refund(admin, rid, "fail", failure_reason="gateway timeout")
        self.assertEqual(out["refund"]["status"], "failed")
        self.assertEqual(out["refund"]["failure_reason"], "gateway timeout")
        rec = s.admin.billing_reconciliation(admin)[1]
        self.assertEqual(rec["refund_failed"], [rid])
        self.assertEqual(s.decide_refund(admin, rid, "retry")[1]["refund"]["status"], "requested")

    def test_retention_purge_releases_and_deletes(self):
        s = svc(); tok, wid = login(s, "boss@example.com"); admin = s._user(tok)
        s.submit_feedback(tok, 4, "old", wid)
        with s.lock:
            s.db.execute("UPDATE feedback SET created_at=?", (time.time() - 200 * 86400,)); s.db.commit()
        out = s.admin.retention_purge(admin, 90)[1]
        self.assertEqual(out["purged"]["feedback"], 1)

    def test_sqlite_backup_snapshot(self):
        import backup as bk
        with tempfile.TemporaryDirectory() as td:
            db = os.path.join(td, "saas.sqlite3")
            c = sqlite3.connect(db); c.execute("CREATE TABLE t(x)"); c.execute("INSERT INTO t VALUES(42)"); c.commit(); c.close()
            data = bk._sqlite_snapshot(__import__("pathlib").Path(db))
            snap = os.path.join(td, "snap.db"); open(snap, "wb").write(data)
            self.assertEqual(sqlite3.connect(snap).execute("SELECT x FROM t").fetchone()[0], 42)

if __name__ == "__main__":
    unittest.main()
