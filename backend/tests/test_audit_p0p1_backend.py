"""Backend P0/P1 audit fixes: control RBAC, split bound acks, consent
expiry/participant consent, scoped expiring tokens, agent scope,
tenant config/cost ledger, event idempotency. Offline, fake minter.
"""
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from backend.app import BackendApp, BackendConfig  # noqa: E402
from backend.security import required_role  # noqa: E402
from backend.tests.test_backend import (  # noqa: E402
    AGENT_TOKEN, KEY, TOKEN_A, TOKEN_B, FakeMinter, call, grant_consent,
)

ADMIN = "test-admin-token-0123456789abcd"
OPERATOR = "test-operator-token-0123456789"
MEMBER = "test-member-token-0123456789ab"


def make_app(tmp_path, **overrides):
    config = BackendConfig(
        tokens={TOKEN_A: "owner-a", TOKEN_B: "owner-b"},
        principals={
            ADMIN: {"owner": "owner-a", "role": "admin"},
            OPERATOR: {"owner": "owner-a", "role": "operator"},
            MEMBER: {"owner": "owner-a", "role": "member"},
        },
        agent_tokens={AGENT_TOKEN: "owner-a"},
        encryption_key=KEY, data_dir=tmp_path / "data",
        livekit_url="wss://example.livekit.cloud", **overrides)
    return BackendApp(config, token_minter=FakeMinter())


class P0P1Case(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp_path = Path(self._tmp.name)
        self.app = make_app(self.tmp_path)

    def tearDown(self):
        self._tmp.cleanup()

    def session(self, **consent_extra):
        consent = grant_consent(self.app, **consent_extra)
        status, body = call(self.app, "POST", "/v1/sessions",
                            payload={"consent_id": consent["id"]})
        self.assertEqual(status, 201, body)
        return consent, body

    def get_session(self, sid, token=TOKEN_A):
        status, body = call(self.app, "GET", f"/v1/sessions/{sid}",
                            token=token)
        self.assertEqual(status, 200, body)
        return body

    def disclose(self, sid):
        status, body = call(
            self.app, "POST", f"/v1/sessions/{sid}/events",
            token=AGENT_TOKEN,
            payload={"type": "disclosure_playback_confirmed"})
        self.assertEqual(status, 201, body)
        return body

    def events(self, sid):
        status, body = call(self.app, "GET",
                            f"/v1/sessions/{sid}/events")
        self.assertEqual(status, 200, body)
        return body["events"]


class ControlRbacAndAckTests(P0P1Case):
    def test_control_operator_only(self):
        self.assertEqual(
            required_role("POST", ["v1", "sessions", "x", "control"]),
            "operator")
        _, body = self.session()
        sid = body["session_id"]
        self.disclose(sid)
        for token in (MEMBER, AGENT_TOKEN):
            status, _ = call(self.app, "POST",
                             f"/v1/sessions/{sid}/control", token=token,
                             payload={"action": "takeover"})
            self.assertEqual(status, 403, token)
        for token in (OPERATOR, ADMIN, TOKEN_A):
            status, result = call(
                self.app, "POST", f"/v1/sessions/{sid}/control",
                token=token, payload={"action": "takeover"})
            self.assertEqual(status, 200, result)
            self.assertTrue(result["command_id"])
            self.assertTrue(result["takeover_ack_required"])
            self.assertFalse(result["revocation_ack_required"])

    def test_control_ack_bound_to_unique_command(self):
        _, body = self.session()
        sid = body["session_id"]
        self.disclose(sid)
        _, first = call(self.app, "POST", f"/v1/sessions/{sid}/control",
                        token=OPERATOR, payload={"action": "takeover"})
        _, second = call(self.app, "POST",
                         f"/v1/sessions/{sid}/control",
                         token=OPERATOR,
                         payload={"action": "emergency_stop"})
        self.assertNotEqual(first["command_id"], second["command_id"])
        # Human cannot ack; agent with stale/missing id cannot ack.
        self.assertEqual(call(
            self.app, "POST", f"/v1/sessions/{sid}/events",
            token=OPERATOR,
            payload={"type": "control_ack",
                     "command_id": second["command_id"]})[0], 403)
        for payload in ({"type": "control_ack"},
                        {"type": "control_ack",
                         "command_id": first["command_id"]}):
            status, _ = call(self.app, "POST",
                             f"/v1/sessions/{sid}/events",
                             token=AGENT_TOKEN, payload=payload)
            self.assertIn(status, (400, 409), payload)
            self.assertTrue(
                self.get_session(sid)["takeover_ack_required"])
        status, ack = call(
            self.app, "POST", f"/v1/sessions/{sid}/events",
            token=AGENT_TOKEN,
            payload={"type": "control_ack",
                     "command_id": second["command_id"]})
        self.assertEqual(status, 201, ack)
        self.assertFalse(ack["takeover_ack_required"])
        self.assertFalse(ack["agent_ack_required"])
        # Replay of the same ack is idempotent, no duplicate event.
        count = len(self.events(sid))
        status, replay = call(
            self.app, "POST", f"/v1/sessions/{sid}/events",
            token=AGENT_TOKEN,
            payload={"type": "control_ack",
                     "command_id": second["command_id"]})
        self.assertEqual(status, 200, replay)
        self.assertTrue(replay["deduplicated"])
        self.assertEqual(len(self.events(sid)), count)

    def test_takeover_and_revocation_acks_are_independent(self):
        consent, body = self.session()
        sid = body["session_id"]
        self.disclose(sid)
        _, control = call(self.app, "POST",
                          f"/v1/sessions/{sid}/control",
                          token=OPERATOR, payload={"action": "takeover"})
        status, revoked = call(self.app, "DELETE",
                               f"/v1/consents/{consent['id']}")
        self.assertEqual(status, 200, revoked)
        record = self.get_session(sid)
        self.assertTrue(record["takeover_ack_required"])
        self.assertTrue(record["revocation_ack_required"])
        self.assertTrue(record["agent_ack_required"])
        revocation_command = revoked["affected_sessions"][0]["command_id"]
        # Acking revocation does not clear takeover, and vice versa.
        status, ack = call(
            self.app, "POST", f"/v1/sessions/{sid}/events",
            token=AGENT_TOKEN,
            payload={"type": "consent_revocation_ack",
                     "command_id": revocation_command})
        self.assertEqual(status, 201, ack)
        self.assertFalse(ack["revocation_ack_required"])
        self.assertTrue(ack["takeover_ack_required"])
        self.assertTrue(ack["agent_ack_required"])
        # Cross-category command ids do not ack.
        status, _ = call(
            self.app, "POST", f"/v1/sessions/{sid}/events",
            token=AGENT_TOKEN,
            payload={"type": "control_ack",
                     "command_id": revocation_command})
        self.assertEqual(status, 409)
        status, ack = call(
            self.app, "POST", f"/v1/sessions/{sid}/events",
            token=AGENT_TOKEN,
            payload={"type": "takeover_ack",
                     "command_id": control["command_id"]})
        self.assertEqual(status, 201, ack)
        self.assertFalse(self.get_session(sid)["agent_ack_required"])

    def test_control_idempotency_key_replays_same_command(self):
        _, body = self.session()
        sid = body["session_id"]
        self.disclose(sid)
        payload = {"action": "takeover", "idempotency_key": "ctl-1"}
        _, first = call(self.app, "POST", f"/v1/sessions/{sid}/control",
                        token=OPERATOR, payload=payload)
        status, second = call(
            self.app, "POST", f"/v1/sessions/{sid}/control",
            token=OPERATOR, payload=payload)
        self.assertEqual(status, 200, second)
        self.assertEqual(first["command_id"], second["command_id"])
        self.assertTrue(second["deduplicated"])
        self.assertEqual(
            len([e for e in self.events(sid)
                 if e["type"] == "takeover_requested"]), 1)
        status, _ = call(
            self.app, "POST", f"/v1/sessions/{sid}/control",
            token=OPERATOR,
            payload={"action": "emergency_stop",
                     "idempotency_key": "ctl-1"})
        self.assertEqual(status, 409)


class ConsentExpiryAndParticipantTests(P0P1Case):
    def _expire(self, consent_id):
        record = self.app.store.get("owner-a", "consents", consent_id)
        past = (datetime.now(timezone.utc)
                - timedelta(minutes=1)).isoformat()
        self.app.store.put("owner-a", "consents",
                           {**record, "expires_at": past})

    def test_consent_status_and_check_enforce_expiry(self):
        consent, body = self.session()
        sid = body["session_id"]
        self.disclose(sid)
        status, result = call(
            self.app, "GET", f"/v1/sessions/{sid}/consent-status",
            token=AGENT_TOKEN)
        self.assertEqual(status, 200, result)
        self.assertTrue(result["active"])
        self._expire(consent["id"])
        # Read-only status reports expiry without mutating.
        _, result = call(self.app, "GET",
                         f"/v1/sessions/{sid}/consent-status")
        self.assertEqual(result["consent_status"], "expired")
        self.assertEqual(self.get_session(sid)["status"], "active")
        # Authoritative check terminates + bound revocation command.
        status, result = call(
            self.app, "POST", f"/v1/sessions/{sid}/consent-check",
            token=AGENT_TOKEN, payload={})
        self.assertEqual(status, 200, result)
        self.assertTrue(result["enforced"])
        self.assertEqual(result["session_status"], "terminated")
        self.assertTrue(result["revocation_ack_required"])
        expired = [e for e in self.events(sid)
                   if e["type"] == "consent_expired"]
        self.assertEqual(len(expired), 1)
        self.assertEqual(expired[0]["payload"]["command_id"],
                         result["command_id"])

    def test_expired_consent_blocks_activation_and_resume(self):
        consent, body = self.session()
        sid = body["session_id"]
        self._expire(consent["id"])
        status, result = call(
            self.app, "POST", f"/v1/sessions/{sid}/events",
            token=AGENT_TOKEN,
            payload={"type": "disclosure_playback_confirmed"})
        self.assertEqual(status, 201, result)
        self.assertEqual(result["status"], "terminated")
        self.assertFalse(result["disclosure_given"])
        self.assertEqual(result["consent_status"], "expired")

    def test_participant_grant_and_verifiable_revoke(self):
        _, body = self.session()
        sid = body["session_id"]
        participant = body["participant_consent_token"]
        self.assertNotIn("participant_credential_hash",
                         self.get_session(sid))
        # Participant is bound to its session only.
        _, other = self.session()
        self.assertEqual(call(
            self.app, "POST",
            f"/v1/sessions/{other['session_id']}/participant-consent",
            token=participant, payload={})[0], 403)
        self.assertEqual(call(self.app, "GET", "/v1/sessions",
                              token=participant)[0], 403)
        status, grant = call(
            self.app, "POST", f"/v1/sessions/{sid}/participant-consent",
            token=participant, payload={})
        self.assertEqual(status, 201, grant)
        self.assertEqual(grant["verification_method"],
                         "participant_credential")
        self.disclose(sid)
        status, revoked = call(
            self.app, "POST",
            f"/v1/sessions/{sid}/participant-consent/revoke",
            token=participant, payload={"reason": "no longer consent"})
        self.assertEqual(status, 200, revoked)
        self.assertEqual(self.get_session(sid)["status"], "terminated")
        receipt = revoked["receipt"]
        self.assertTrue(receipt["proof"])
        status, check = call(
            self.app, "POST",
            f"/v1/consents/{grant['consent_id']}/revocation/verify",
            payload={"receipt": receipt})
        self.assertEqual(status, 200, check)
        self.assertTrue(check["valid"])
        tampered = {**receipt, "revoked_at": "2030-01-01T00:00:00+00:00"}
        _, check = call(
            self.app, "POST",
            f"/v1/consents/{grant['consent_id']}/revocation/verify",
            payload={"receipt": tampered})
        self.assertFalse(check["valid"])
        # Receipt endpoint agrees; cross-tenant cannot see it.
        status, fetched = call(
            self.app, "GET",
            f"/v1/consents/{grant['consent_id']}/revocation")
        self.assertEqual(status, 200, fetched)
        self.assertEqual(fetched["proof"], receipt["proof"])
        self.assertEqual(call(
            self.app, "GET",
            f"/v1/consents/{grant['consent_id']}/revocation",
            token=TOKEN_B)[0], 404)


class IssuedTokenAndAgentScopeTests(P0P1Case):
    def test_operator_token_scoped_expiring_revocable(self):
        _, body = self.session()
        sid = body["session_id"]
        self.disclose(sid)
        # Only admin+ may issue.
        self.assertEqual(call(
            self.app, "POST", "/v1/operator-tokens", token=OPERATOR,
            payload={"session_id": sid})[0], 403)
        status, issued = call(
            self.app, "POST", "/v1/operator-tokens", token=ADMIN,
            payload={"session_id": sid, "scopes": ["control"],
                     "ttl_seconds": 600, "label": "studio"})
        self.assertEqual(status, 201, issued)
        token = issued["token"]
        # Scope: control on its session only.
        self.assertEqual(call(
            self.app, "POST", f"/v1/sessions/{sid}/control",
            token=token, payload={"action": "takeover"})[0], 200)
        self.assertEqual(call(self.app, "GET", f"/v1/sessions/{sid}",
                              token=token)[0], 403)
        _, other = self.session()
        self.assertEqual(call(
            self.app, "POST",
            f"/v1/sessions/{other['session_id']}/control",
            token=token, payload={"action": "takeover"})[0], 403)
        # List never exposes hash/plaintext.
        status, listing = call(self.app, "GET", "/v1/operator-tokens",
                               token=ADMIN)
        self.assertEqual(status, 200, listing)
        self.assertNotIn("token_hash", str(listing))
        self.assertNotIn(token, str(listing))
        # Revocation is effective immediately.
        self.assertEqual(call(
            self.app, "DELETE",
            f"/v1/operator-tokens/{issued['token_id']}",
            token=ADMIN)[0], 200)
        self.assertEqual(call(
            self.app, "POST", f"/v1/sessions/{sid}/control",
            token=token, payload={"action": "resume"})[0], 401)
        # Expiry: backdate the stored record, token stops working.
        _, issued2 = call(self.app, "POST", "/v1/operator-tokens",
                          token=ADMIN, payload={"ttl_seconds": 600})
        record = self.app.store.get(
            "owner-a", "issued_tokens", issued2["token_id"])
        past = (datetime.now(timezone.utc)
                - timedelta(minutes=1)).isoformat()
        self.app.store.put("owner-a", "issued_tokens",
                           {**record, "expires_at": past})
        self.assertEqual(call(self.app, "GET", "/v1/sessions",
                              token=issued2["token"])[0], 401)
        # TTL bounds enforced.
        self.assertEqual(call(
            self.app, "POST", "/v1/operator-tokens", token=ADMIN,
            payload={"ttl_seconds": 10})[0], 400)

    def test_agent_token_session_tenant_scope(self):
        _, body = self.session()
        sid = body["session_id"]
        _, other = self.session()
        # Agent issuance requires a session binding.
        self.assertEqual(call(
            self.app, "POST", "/v1/agent-tokens", token=ADMIN,
            payload={})[0], 400)
        status, issued = call(
            self.app, "POST", "/v1/agent-tokens", token=ADMIN,
            payload={"session_id": sid, "ttl_seconds": 600})
        self.assertEqual(status, 201, issued)
        agent = issued["token"]
        self.assertEqual(call(
            self.app, "POST", f"/v1/sessions/{sid}/events",
            token=agent,
            payload={"type": "disclosure_playback_confirmed"})[0], 201)
        self.assertEqual(call(
            self.app, "POST",
            f"/v1/sessions/{other['session_id']}/events",
            token=agent,
            payload={"type": "disclosure_playback_confirmed"})[0], 403)
        self.assertEqual(call(
            self.app, "POST", "/v1/notes", token=agent,
            payload={"title": "n", "body": "b"})[0], 403)
        self.assertEqual(call(
            self.app, "POST", "/v1/notes", token=agent,
            payload={"title": "n", "body": "b",
                     "session_id": sid})[0], 201)
        # Revoked agent token dies immediately.
        call(self.app, "POST",
             f"/v1/agent-tokens/{issued['token_id']}/revoke",
             token=ADMIN, payload={})
        self.assertEqual(call(self.app, "GET", f"/v1/sessions/{sid}",
                              token=agent)[0], 401)

    def test_static_agent_credential_session_scope_and_expiry(self):
        _, body = self.session()
        sid = body["session_id"]
        scoped = "test-scoped-agent-token-0123456"
        _, other = self.session()
        app = BackendApp(BackendConfig(
            tokens={TOKEN_A: "owner-a"},
            agent_tokens={scoped: {"tenant": "owner-a",
                                   "session_id": sid}},
            encryption_key=KEY,
            data_dir=self.tmp_path / "data"),
            token_minter=FakeMinter())
        self.assertEqual(
            app.config.agent_token_specs[scoped]["session_id"], sid)
        self.assertEqual(call(app, "GET", f"/v1/sessions/{sid}",
                              token=scoped)[0], 200)
        self.assertEqual(call(
            app, "GET", f"/v1/sessions/{other['session_id']}",
            token=scoped)[0], 403)
        expired = "test-expired-agent-token-012345"
        app2 = BackendApp(BackendConfig(
            tokens={TOKEN_A: "owner-a"},
            agent_tokens={expired: {
                "owner": "owner-a",
                "expires_at": "2020-01-01T00:00:00+00:00"}},
            encryption_key=KEY, data_dir=self.tmp_path / "d2"),
            token_minter=FakeMinter())
        self.assertEqual(call(app2, "GET", "/v1/sessions",
                              token=expired)[0], 401)


class TenantConfigCostAndIdempotencyTests(P0P1Case):
    def test_tenant_config_per_tenant(self):
        status, config = call(self.app, "GET", "/v1/tenant/config",
                              token=MEMBER)
        self.assertEqual(status, 200, config)
        self.assertEqual(config["tenant"], "owner-a")
        self.assertEqual(call(
            self.app, "PUT", "/v1/tenant/config", token=OPERATOR,
            payload={"monthly_budget_inr": 1000})[0], 403)
        status, config = call(
            self.app, "PUT", "/v1/tenant/config", token=ADMIN,
            payload={"monthly_budget_inr": 1000,
                     "display_name": "Tenant A"})
        self.assertEqual(status, 200, config)
        self.assertEqual(config["monthly_budget_inr"], 1000)
        # Other tenant sees its own defaults, not tenant A's config.
        _, other = call(self.app, "GET", "/v1/tenant/config",
                        token=TOKEN_B)
        self.assertIsNone(other["monthly_budget_inr"])
        self.assertEqual(call(
            self.app, "PUT", "/v1/tenant/config", token=ADMIN,
            payload={"bogus": 1})[0], 400)

    def test_cost_ledger_append_only_summary(self):
        call(self.app, "PUT", "/v1/tenant/config", token=ADMIN,
             payload={"monthly_budget_inr": 100})
        _, body = self.session()
        sid = body["session_id"]
        status, entry = call(
            self.app, "POST", "/v1/cost-ledger", token=OPERATOR,
            payload={"amount_inr": 12.345, "category": "voice",
                     "session_id": sid, "idempotency_key": "c1"})
        self.assertEqual(status, 201, entry)
        self.assertEqual(entry["amount_paise"], 1235)  # Decimal half-up
        status, replay = call(
            self.app, "POST", "/v1/cost-ledger", token=OPERATOR,
            payload={"amount_inr": 12.345, "category": "voice",
                     "session_id": sid, "idempotency_key": "c1"})
        self.assertEqual(status, 200, replay)
        self.assertTrue(replay["deduplicated"])
        call(self.app, "POST", "/v1/tenant/cost-ledger",
             token=OPERATOR,
             payload={"amount_paise": 765, "category": "llm"})
        self.assertEqual(call(self.app, "GET", "/v1/cost-ledger",
                              token=OPERATOR)[0], 403)
        status, summary = call(self.app, "GET",
                               "/v1/cost-ledger/summary", token=ADMIN)
        self.assertEqual(status, 200, summary)
        self.assertEqual(summary["total_paise"], 2000)
        self.assertEqual(summary["total_inr"], 20.0)
        self.assertEqual(summary["remaining_budget_inr"], 80.0)
        self.assertEqual(summary["by_category"]["voice"]["entries"], 1)
        # Cross-tenant ledger is empty; bad amounts rejected.
        _, other = call(self.app, "GET", "/v1/cost-ledger/summary",
                        token=TOKEN_B)
        self.assertEqual(other["total_paise"], 0)
        self.assertEqual(call(
            self.app, "POST", "/v1/cost-ledger", token=OPERATOR,
            payload={"amount_inr": -1})[0], 400)

    def test_event_idempotency_server_side(self):
        _, body = self.session()
        sid = body["session_id"]
        payload = {"type": "note_marker",
                   "payload": {"text": "hello"},
                   "idempotency_key": "evt-1"}
        status, first = call(self.app, "POST",
                             f"/v1/sessions/{sid}/events",
                             token=OPERATOR, payload=payload)
        self.assertEqual(status, 201, first)
        status, second = call(self.app, "POST",
                              f"/v1/sessions/{sid}/events",
                              token=OPERATOR, payload=payload)
        self.assertEqual(status, 200, second)
        self.assertEqual(first["id"], second["id"])
        self.assertTrue(second["deduplicated"])
        self.assertEqual(len(self.events(sid)), 1)
        # Same key, different payload: conflict, nothing recorded.
        status, _ = call(
            self.app, "POST", f"/v1/sessions/{sid}/events",
            token=OPERATOR,
            payload={"type": "note_marker",
                     "payload": {"text": "changed"},
                     "idempotency_key": "evt-1"})
        self.assertEqual(status, 409)
        self.assertEqual(len(self.events(sid)), 1)
        # Backend command events cannot be forged by anyone.
        for token in (TOKEN_A, AGENT_TOKEN):
            self.assertEqual(call(
                self.app, "POST", f"/v1/sessions/{sid}/events",
                token=token,
                payload={"type": "takeover_requested"})[0], 403)


if __name__ == "__main__":
    unittest.main()
