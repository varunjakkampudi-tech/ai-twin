import base64
import hashlib
import unittest
from urllib.parse import parse_qs, urlparse

from backend.platform import (
    AuthenticationError, CostReconciler, NotConfiguredError,
    OIDCProviderConfig, OIDCService, PilotInviteService,
    QuotaExceededError, TenantKeyVault, ValidationError, mask_secret)

try:
    import cryptography  # noqa: F401
    HAS_CRYPTOGRAPHY = True
except ImportError:
    HAS_CRYPTOGRAPHY = False

NOW = [1_800_000_000.0]
clock = lambda: NOW[0]  # noqa: E731


def config(**over):
    base = dict(
        name="google", issuer="https://accounts.example.com",
        authorization_endpoint="https://accounts.example.com/o/oauth2/v2/auth",
        token_endpoint="https://oauth2.example.com/token",
        client_id="client-123",
        redirect_uri="https://app.example.com/auth/callback")
    base.update(over)
    return OIDCProviderConfig(**base)


def claims(nonce, **over):
    base = {"iss": "https://accounts.example.com", "aud": "client-123",
            "sub": "user-42", "nonce": nonce, "exp": NOW[0] + 3600,
            "iat": NOW[0] - 10, "email": "Person@Example.com",
            "email_verified": True, "name": "Test Person",
            "groups": ["pilot"]}
    base.update(over)  # may override nonce etc.
    return base


class OIDCTests(unittest.TestCase):
    def setUp(self):
        NOW[0] = 1_800_000_000.0

    def service(self, exchanger=None):
        return OIDCService([config()], code_exchanger=exchanger,
                           clock=clock)

    def test_config_validation(self):
        config().validate()
        for bad in (dict(issuer="http://accounts.example.com"),
                    dict(client_id=""),
                    dict(redirect_uri="https://app.example.com/cb#frag"),
                    dict(scopes=("email",)),
                    dict(name="Bad Name"),
                    dict(token_endpoint="https://user:pw@x.example.com/t")):
            with self.assertRaises(ValidationError, msg=str(bad)):
                config(**bad).validate()
        # localhost http is allowed for development only
        config(redirect_uri="http://localhost:8000/cb").validate()

    def test_authorization_url_pkce_state_nonce(self):
        svc = self.service()
        req = svc.begin_authorization("google", login_hint="a@example.com")
        params = {k: v[0] for k, v in
                  parse_qs(urlparse(req.url).query).items()}
        self.assertEqual(params["response_type"], "code")
        self.assertEqual(params["client_id"], "client-123")
        self.assertEqual(params["scope"], "openid email profile")
        self.assertEqual(params["state"], req.state)
        self.assertEqual(params["nonce"], req.nonce)
        self.assertEqual(params["code_challenge_method"], "S256")
        expected = base64.urlsafe_b64encode(hashlib.sha256(
            req.code_verifier.encode()).digest()).rstrip(b"=").decode()
        self.assertEqual(params["code_challenge"], expected)
        self.assertNotIn(req.code_verifier, req.url)
        other = svc.begin_authorization("google")
        self.assertNotEqual(req.state, other.state)
        self.assertNotEqual(req.nonce, other.nonce)

    def test_unknown_provider_fails_closed(self):
        with self.assertRaises(NotConfiguredError):
            self.service().begin_authorization("github")

    def test_callback_without_exchanger_fails_closed_and_consumes_state(self):
        svc = self.service(exchanger=None)
        req = svc.begin_authorization("google")
        with self.assertRaises(NotConfiguredError):
            svc.handle_callback("google", "code-1", req.state)
        with self.assertRaises(AuthenticationError):  # state single-use
            svc.handle_callback("google", "code-1", req.state)

    def test_callback_success_maps_identity(self):
        seen = {}

        def exchanger(cfg, code, verifier):
            seen.update(code=code, verifier=verifier)
            return {"claims": claims(nonce_holder[0])}

        svc = self.service(exchanger)
        req = svc.begin_authorization("google")
        nonce_holder = [req.nonce]
        identity = svc.handle_callback("google", "code-1", req.state)
        self.assertEqual(seen, {"code": "code-1",
                                "verifier": req.code_verifier})
        self.assertEqual(identity.email, "person@example.com")
        self.assertTrue(identity.email_verified)
        self.assertEqual(identity.display_name, "Test Person")
        self.assertEqual(identity.groups, ("pilot",))
        self.assertTrue(identity.account_id.startswith("oidc_"))
        # deterministic: same issuer+sub -> same account id
        again = OIDCService.map_claims(config(), claims(req.nonce))
        self.assertEqual(identity.account_id, again.account_id)

    def test_callback_rejects_bad_state_expiry_and_claims(self):
        holder = {}
        def exchanger(cfg, code, verifier):
            merged = {"nonce": holder["nonce"]}
            merged.update(holder.get("over", {}))
            return claims(merged.pop("nonce"), **merged)
        svc = self.service(exchanger)
        req = svc.begin_authorization("google")
        holder["nonce"] = req.nonce
        with self.assertRaises(AuthenticationError):
            svc.handle_callback("google", "code", "wrong-state")

        req = svc.begin_authorization("google")
        holder["nonce"] = req.nonce
        NOW[0] += 601  # state TTL exceeded
        with self.assertRaises(AuthenticationError):
            svc.handle_callback("google", "code", req.state)
        NOW[0] -= 601

        for over in (dict(nonce="other"), dict(iss="https://evil.example"),
                     dict(aud="someone-else"), dict(sub=""),
                     dict(exp=NOW[0] - 3600), dict(iat=NOW[0] + 3600),
                     dict(aud=["client-123", "other"], azp="other")):
            req = svc.begin_authorization("google")
            holder["nonce"] = req.nonce
            holder["over"] = over
            with self.assertRaises(AuthenticationError, msg=str(over)):
                svc.handle_callback("google", "code", req.state)
        holder.pop("over")

    def test_unverified_email_not_trusted(self):
        identity = OIDCService.map_claims(
            config(), claims("n", email_verified=False))
        self.assertIsNone(identity.email)
        self.assertFalse(identity.email_verified)


def vault_env(**extra):
    env = {"TEST_MASTER_KEY": base64.b64encode(b"k" * 32).decode(),
           "TEST_MASTER_KEY_2": base64.b64encode(b"z" * 32).decode()}
    env.update(extra)
    return env


@unittest.skipUnless(HAS_CRYPTOGRAPHY, "cryptography not installed")
class TenantKeyVaultTests(unittest.TestCase):
    def setUp(self):
        NOW[0] = 1_800_000_000.0
        self.vault = TenantKeyVault("TEST_MASTER_KEY", environ=vault_env(),
                                    clock=clock)

    def test_put_get_masked_and_no_plaintext_at_rest(self):
        view = self.vault.put("tenant-a", "cartesia", "sk-live-abcdef1234")
        self.assertEqual(view["masked"], "••••••••1234")
        self.assertEqual(view["key_version"], 1)
        self.assertNotIn("ciphertext", view)
        record = self.vault.record_for_storage("tenant-a", "cartesia")
        self.assertNotIn("sk-live-abcdef1234", record.ciphertext)
        self.assertNotIn("sk-live-abcdef1234", repr(record))
        self.assertEqual(record.fingerprint,
                         hashlib.sha256(b"sk-live-abcdef1234").hexdigest())
        self.assertEqual(self.vault.get("tenant-a", "cartesia"),
                         "sk-live-abcdef1234")

    def test_tenant_isolation(self):
        self.vault.put("tenant-a", "openai", "key-for-a-9999")
        with self.assertRaises(KeyError):
            self.vault.get("tenant-b", "openai")
        self.assertEqual(self.vault.list_keys("tenant-b"), [])
        self.assertEqual(len(self.vault.list_keys("tenant-a")), 1)
        # A ciphertext row transplanted to another tenant won't decrypt
        # (AAD binds tenant+provider+version).
        record = self.vault.record_for_storage("tenant-a", "openai")
        from dataclasses import replace
        self.vault._records[("tenant-b", "openai")] = replace(
            record, tenant_id="tenant-b")
        with self.assertRaises(AuthenticationError):
            self.vault.get("tenant-b", "openai")

    def test_rotation_new_secret_and_reencrypt(self):
        self.vault.put("t1", "twilio", "old-secret-1111")
        view = self.vault.rotate("t1", "twilio", "new-secret-2222")
        self.assertEqual((view["key_version"], view["masked"]),
                         (2, "••••••••2222"))
        self.assertEqual(self.vault.get("t1", "twilio"), "new-secret-2222")
        before = self.vault.record_for_storage("t1", "twilio")
        view = self.vault.rotate("t1", "twilio")  # same secret, fresh nonce
        after = self.vault.record_for_storage("t1", "twilio")
        self.assertEqual(view["key_version"], 3)
        self.assertNotEqual(before.nonce, after.nonce)
        self.assertNotEqual(before.ciphertext, after.ciphertext)
        self.assertEqual(self.vault.get("t1", "twilio"), "new-secret-2222")

    def test_master_key_rotation_atomic(self):
        self.vault.put("t1", "a-provider", "secret-one-0001")
        self.vault.put("t2", "b-provider", "secret-two-0002")
        self.assertEqual(self.vault.rotate_master_key("TEST_MASTER_KEY_2"), 2)
        self.assertEqual(self.vault.get("t1", "a-provider"),
                         "secret-one-0001")
        self.assertEqual(self.vault.get("t2", "b-provider"),
                         "secret-two-0002")
        # Old master key can no longer decrypt the rotated records.
        stale = TenantKeyVault("TEST_MASTER_KEY", environ=vault_env(),
                               clock=clock)
        stale._records = dict(self.vault._records)
        with self.assertRaises(AuthenticationError):
            stale.get("t1", "a-provider")

    def test_fail_closed_without_env_or_cipher(self):
        missing = TenantKeyVault("NOPE_NOT_SET", environ={}, clock=clock)
        with self.assertRaises(NotConfiguredError):
            missing.put("t1", "openai", "some-key-1234")
        short = TenantKeyVault("TEST_MASTER_KEY",
                               environ={"TEST_MASTER_KEY": "aGVsbG8="},
                               clock=clock)
        with self.assertRaises(Exception):
            short.put("t1", "openai", "some-key-1234")
        no_cipher = TenantKeyVault("TEST_MASTER_KEY", environ=vault_env(),
                                   clock=clock, _cipher_factory=False)
        with self.assertRaises(NotConfiguredError):
            no_cipher.put("t1", "openai", "some-key-1234")

    def test_validation_delete_and_masking(self):
        with self.assertRaises(ValidationError):
            self.vault.put("", "openai", "key-12345678")
        with self.assertRaises(ValidationError):
            self.vault.put("t1", "Bad Provider", "key-12345678")
        with self.assertRaises(ValidationError):
            self.vault.put("t1", "openai", "  ")
        self.vault.put("t1", "openai", "key-12345678")
        self.assertTrue(self.vault.delete("t1", "openai"))
        self.assertFalse(self.vault.delete("t1", "openai"))
        self.assertEqual(mask_secret("short"), "••••••••")
        self.assertEqual(mask_secret("123456789"), "••••••••6789")


class PilotInviteTests(unittest.TestCase):
    def setUp(self):
        NOW[0] = 1_800_000_000.0
        self.svc = PilotInviteService(quota=2, invite_ttl=3600, clock=clock)

    def test_waitlist_approve_invite_redeem_single_use(self):
        entry = self.svc.join_waitlist("A@Example.com", "A")
        self.assertEqual((entry["status"], entry["position"]),
                         ("pending", 1))
        self.assertEqual(self.svc.join_waitlist("a@example.com")["position"],
                         1)  # idempotent
        with self.assertRaises(ValidationError):
            self.svc.issue_invite("a@example.com")  # not approved yet
        self.svc.approve("a@example.com")
        invite = self.svc.issue_invite("a@example.com")
        code = invite["invite_code"]
        self.assertNotIn(code, repr(self.svc._invites))  # hashed at rest
        with self.assertRaises(AuthenticationError):
            self.svc.redeem(code, "other@example.com")  # wrong email
        out = self.svc.redeem(code, "a@example.com")
        self.assertEqual(out["status"], "redeemed")
        with self.assertRaises(AuthenticationError):  # single-use
            self.svc.redeem(code, "a@example.com")
        self.assertEqual(self.svc.summary()["quota_used"], 1)

    def test_quota_and_rejection_frees_slot(self):
        for email in ("a@example.com", "b@example.com", "c@example.com"):
            self.svc.join_waitlist(email)
        self.svc.approve("a@example.com")
        self.svc.approve("b@example.com")
        self.svc.approve("a@example.com")  # idempotent, no double count
        with self.assertRaises(QuotaExceededError):
            self.svc.approve("c@example.com")
        self.svc.reject("b@example.com")
        self.svc.approve("c@example.com")
        summary = self.svc.summary()
        self.assertEqual((summary["quota_used"],
                          summary["quota_remaining"]), (2, 0))
        self.assertEqual(summary["waitlist"]["rejected"], 1)

    def test_expiry_reissue_revokes_old_and_attempt_lock(self):
        self.svc.join_waitlist("a@example.com")
        self.svc.approve("a@example.com")
        first = self.svc.issue_invite("a@example.com")["invite_code"]
        second = self.svc.issue_invite("a@example.com")["invite_code"]
        with self.assertRaises(AuthenticationError):
            self.svc.redeem(first, "a@example.com")  # revoked by reissue
        NOW[0] += 3601
        with self.assertRaises(AuthenticationError):
            self.svc.redeem(second, "a@example.com")  # expired

        svc = PilotInviteService(quota=1, max_attempts=2, clock=clock)
        svc.join_waitlist("x@example.com")
        svc.approve("x@example.com")
        code = svc.issue_invite("x@example.com")["invite_code"]
        for _ in range(2):
            with self.assertRaises(AuthenticationError):
                svc.redeem(code, "wrong@example.com")
        with self.assertRaises(AuthenticationError):  # locked now
            svc.redeem(code, "x@example.com")

    def test_invalid_email_and_unknown(self):
        with self.assertRaises(ValidationError):
            self.svc.join_waitlist("not-an-email")
        with self.assertRaises(KeyError):
            self.svc.approve("ghost@example.com")


class CostReconcilerTests(unittest.TestCase):
    def test_variance_alert_and_summary(self):
        rec = CostReconciler(alert_threshold_pct=10)
        out = rec.ingest([
            {"provider": "cartesia", "minutes": 100, "charged_inr": 560},
            {"provider": "livekit", "minutes": 100, "charged_inr": 700},
            {"provider": "cartesia", "minutes": 50, "charged_inr": 308},
        ])
        self.assertEqual(out, {"ingested": 3, "deduplicated": 0})
        summary = rec.summary()
        self.assertEqual(summary["modelled_rate_inr_per_minute"], 5.60)
        by_name = {p["provider"]: p for p in summary["providers"]}
        # cartesia: 150 min modelled 840, charged 868 -> +3.33%, no alert
        self.assertEqual(by_name["cartesia"]["modelled_inr"], 840.0)
        self.assertEqual(by_name["cartesia"]["variance_pct"], 3.33)
        self.assertFalse(by_name["cartesia"]["alert"])
        # livekit: 100 min modelled 560, charged 700 -> +25%, alert
        self.assertEqual(by_name["livekit"]["variance_inr"], 140.0)
        self.assertEqual(by_name["livekit"]["variance_pct"], 25.0)
        self.assertEqual(by_name["livekit"]["actual_rate_inr_per_minute"],
                         7.0)
        self.assertTrue(by_name["livekit"]["alert"])
        self.assertEqual(summary["total"]["minutes"], 250.0)
        self.assertEqual(summary["total"]["charged_inr"], 1568.0)
        self.assertIn("livekit", summary["alerts"])

    def test_under_budget_negative_variance_alerts(self):
        rec = CostReconciler(alert_threshold_pct=10)
        rec.ingest([{"provider": "sarvam", "minutes": 100,
                     "charged_inr": 400}])  # modelled 560 -> -28.57%
        provider = rec.summary()["providers"][0]
        self.assertEqual(provider["variance_pct"], -28.57)
        self.assertTrue(provider["alert"])

    def test_atomic_ingest_validation_and_dedupe(self):
        rec = CostReconciler()
        with self.assertRaises(ValidationError):
            rec.ingest([{"provider": "ok", "minutes": 10,
                         "charged_inr": 56},
                        {"provider": "bad", "minutes": -1,
                         "charged_inr": 10}])
        self.assertEqual(rec.summary()["total"]["rows"], 0)  # atomic
        for bad in ({"provider": "Bad Provider", "minutes": 1,
                     "charged_inr": 1},
                    {"provider": "ok", "minutes": 0, "charged_inr": 0},
                    {"provider": "ok", "minutes": 1, "charged_inr": -5},
                    {"provider": "ok", "minutes": "x", "charged_inr": 1}):
            with self.assertRaises(ValidationError, msg=str(bad)):
                rec.ingest([bad])
        row = {"provider": "ok", "minutes": 10, "charged_inr": 56,
               "idempotency_key": "inv-1"}
        self.assertEqual(rec.ingest([row])["ingested"], 1)
        self.assertEqual(rec.ingest([row]),
                         {"ingested": 0, "deduplicated": 1})
        self.assertEqual(rec.summary()["total"]["charged_inr"], 56.0)

    def test_empty_summary(self):
        summary = CostReconciler().summary()
        self.assertEqual(summary["providers"], [])
        self.assertIsNone(summary["total"]["variance_pct"])
        self.assertEqual(summary["alerts"], [])


if __name__ == "__main__":
    unittest.main()
