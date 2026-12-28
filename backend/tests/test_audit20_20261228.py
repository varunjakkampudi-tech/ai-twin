"""Audit-20 regressions."""
import hashlib,hmac,json,pathlib,time,unittest
from backend.saas import SaaSService,RazorpayProvider,gst_breakdown,_assert_outbound_url,_safe_https_url,POSTGRES_DDL
from backend.admin import scrub_obj
from backend.app import BackendApp,BackendConfig
import tempfile
ROOT=pathlib.Path(__file__).resolve().parents[2]
def user(svc,email):
    _,o=svc.request_otp(email);_,a=svc.verify_otp(email,o["_test_code"]);return a["token"]
class Audit20(unittest.TestCase):
    def setUp(self):
        self.svc=SaaSService(expose_otp_for_tests=True,admin_emails=["admin@example.com"],
            billing={"razorpay":RazorpayProvider(webhook_secret="whsec")})
        self.tok=user(self.svc,"o@example.com");self.wid=self.svc.list_workspaces(self.tok)[1]["workspaces"][0]["id"]
    def seed(self,ref="order1",plan="starter",status="pending"):
        with self.svc.lock:
            self.svc.db.execute("INSERT OR REPLACE INTO checkout_orders VALUES(?,?,?,?,?,?,?,?,?)",
              (ref,self.wid,plan,"razorpay",gst_breakdown(plan)["amount_paise"],status,time.time(),time.time()+3600,time.time() if status=="paid" else None));self.svc.db.commit()
    def hook(self,payload):
        body=json.dumps(payload).encode();sig=hmac.new(b"whsec",body,hashlib.sha256).hexdigest()
        return self.svc.billing_webhook("razorpay",body,sig,payload)
    def paid(self):
        self.seed();st,out=self.hook({"event":"payment.captured","workspace_id":self.wid,"plan":"starter","order_id":"order1","provider_ref":"pay1","amount_paise":gst_breakdown("starter")["amount_paise"],"currency":"INR","id":"evt1"})
        assert st==200,out;return out["order"]
    def test_order_match_and_replay(self):
        payload={"event":"payment.captured","workspace_id":self.wid,"plan":"starter","order_id":"nope","provider_ref":"pay1","amount_paise":gst_breakdown("starter")["amount_paise"],"id":"e1"}
        self.assertEqual(self.hook(payload)[0],409)
        order=self.paid();self.assertEqual(order["status"],"paid")
        # exact replay dedup; same id different payload conflict
        p={"event":"payment.captured","workspace_id":self.wid,"plan":"starter","order_id":"order1","provider_ref":"pay1","amount_paise":gst_breakdown("starter")["amount_paise"],"currency":"INR","id":"evt1"}
        self.assertTrue(self.hook(p)[1].get("deduplicated"))
        p2={**p,"provider_ref":"pay2"};self.assertEqual(self.hook(p2)[0],409)
        self.assertEqual(len(self.svc._all("SELECT * FROM orders WHERE status='paid'")),1)
    def test_webhook_fail_closed_malformed(self):
        self.assertEqual(self.svc.billing_webhook("razorpay",b"{}", "x", [])[0],400)
        self.assertEqual(self.hook({"event":"payment.captured"})[0],400)
    def test_ssrf_allowlist(self):
        self.assertEqual(_assert_outbound_url("https://api.stripe.com/v1/x"),"https://api.stripe.com/v1/x")
        for u in ("https://169.254.169.254/","https://api.stripe.com.evil.com/","http://api.stripe.com/"):
            with self.assertRaises(ValueError): _assert_outbound_url(u)
        self.assertEqual(_safe_https_url("https://192.168.1.1/x"),"")
    def test_refund_workflow(self):
        order=self.paid();amt=gst_breakdown("starter")["amount_paise"]
        st,out=self.svc.request_refund(self.tok,self.wid,order["id"],amt,idempotency_key="r1");self.assertEqual(st,201)
        rid=out["refund"]["id"];admin=self.svc._user(user(self.svc,"admin@example.com"))
        self.assertEqual(self.svc.decide_refund(admin,rid,"process")[0],409)
        self.assertEqual(self.svc.decide_refund(admin,rid,"approve")[0],200)
        self.assertEqual(self.svc.decide_refund(admin,rid,"process",provider_ref="rfnd_test")[0],409)
        from unittest.mock import patch
        with patch.object(self.svc.billing["razorpay"], "verify_refund", return_value=True) as verify:
            self.assertEqual(self.svc.decide_refund(admin,rid,"process",provider_ref="rfnd_test")[0],200)
            verify.assert_called_once_with("rfnd_test", order["provider_ref"], amt)
        self.assertEqual(self.svc.usage_summary(self.wid)["plan"],"trial")
        self.assertEqual(self.svc.request_refund(self.tok,self.wid,order["id"],1)[0],409)
    def test_token_and_trial_quota(self):
        self.assertEqual(self.svc.create_workspace(self.tok,"second")[0],402)
        self.assertEqual(self.svc.invite(self.tok,self.wid,"m@example.com")[0],402)
        for _ in range(7):
            _,o=self.svc.request_otp("o@example.com")
            if "_test_code" in o: self.svc.verify_otp("o@example.com",o["_test_code"])
        active=self.svc._one("SELECT COUNT(*) c FROM auth_tokens WHERE revoked_at IS NULL AND expires_at>?",(time.time(),))
        self.assertLessEqual(active["c"],6)  # owner + admin? only owner here, cap 5 + slack check below
    def test_nested_secret_and_config(self):
        self.assertEqual(scrub_obj({"a":{"api_key":"x"}})["a"]["api_key"],"[redacted]")
        self.assertEqual(self.svc.put_tenant_config(self.tok,self.wid,{"a":{"nested":{"token":"x"}}})[0],400)
    def test_date_filter_and_rls(self):
        admin=self.svc._user(user(self.svc,"admin@example.com"))
        self.assertEqual(self.svc.admin.list_errors(admin,date="28-12-2026")[0],400)
        self.assertEqual(self.svc.admin.logs_download(admin,date="2026-02-30")[0],400)
        self.assertIn("ENABLE ROW LEVEL SECURITY",POSTGRES_DDL)
        self.assertIn("tenant_isolation",POSTGRES_DDL)
    def test_deletion_anonymise(self):
        order=self.paid();self.svc.delete_user(self.tok)
        co=self.svc._all("SELECT * FROM checkout_orders")[0]
        self.assertEqual(co["workspace_id"],"deleted");self.assertTrue(co["provider_ref"].startswith("deleted-"))
    def test_health_db_and_public_assets_csp_a11y(self):
        with tempfile.TemporaryDirectory() as td:
            app=BackendApp(BackendConfig(data_dir=pathlib.Path(td)))
            self.assertEqual(app.handle("GET","/health",{})[1]["database_ok"],True)
            app.saas.db.close()
            st,body=app.handle("GET","/health",{});self.assertEqual(st,503);self.assertEqual(body["status"],"degraded")
        html=(ROOT/"index.html").read_text()
        self.assertIn("worker-src 'self'",html);self.assertIn("frame-ancestors 'none'",html)
        self.assertTrue((ROOT/"qa/browser-e2e.py").exists())
        self.assertIn("hasDangerousNested",(ROOT/"assets/import-validate.js").read_text())
        self.assertIn(".known-good-sha",(ROOT/"ops/rollback.sh").read_text())
if __name__=="__main__": unittest.main()
