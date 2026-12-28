import json, unittest
from backend.email_templates import TEMPLATE_KINDS, render
from backend.saas import EmailSender

SAMPLE = dict(name="<script>alert(1)</script>", code="123456", account_email="a@example.com",
              workspace="Acme", plan="Pro", role="admin", inviter="Owner",
              action_url="https://example.com/go", amount="₹9,999", receipt_id="r1",
              invoice_id="inv1", due_date="01 Jan 2027", date="28 Dec 2026",
              method="Razorpay", renewal="28 Jan 2027", percent=80, used=200, included=250)
class TemplateTests(unittest.TestCase):
    def test_every_template_premium_and_safe(self):
        for kind in TEMPLATE_KINDS:
            tpl = render(kind, **SAMPLE)
            self.assertTrue(tpl["subject"] and len(tpl["preheader"]) <= 90, kind)
            self.assertIn("AI Twin", tpl["html"]); self.assertIn("Viswatra", tpl["text"])
            self.assertNotIn("<script>alert", tpl["html"], kind)  # escaped
            self.assertIn("prefers-color-scheme:dark", tpl["html"])
            self.assertIn("max-width:560px", tpl["html"])
    def test_otp_large_code_and_expiry(self):
        tpl = render("otp", code="654321")
        self.assertIn("654321", tpl["html"]); self.assertIn("32px", tpl["html"])
        self.assertIn("10 minutes", tpl["text"])
    def test_sender_payload_and_idempotency(self):
        seen = {}
        def transport(url, headers, payload, timeout):
            seen.update(headers=headers, payload=json.loads(payload)); return 200
        sender = EmailSender("re_test", "otp@example.com", "AI Twin", transport=transport)
        self.assertTrue(sender.send_template("a@example.com", "receipt", idempotency_key="receipt:1", **SAMPLE))
        self.assertEqual(seen["headers"]["Idempotency-Key"], "receipt:1")
        self.assertIn("html", seen["payload"]); self.assertIn("text", seen["payload"])
    def test_sender_fail_closed(self):
        self.assertFalse(EmailSender().send_template("a@example.com", "welcome"))
        self.assertFalse(EmailSender("k", "otp@example.com").send_template("bad", "welcome"))
if __name__ == "__main__": unittest.main()
