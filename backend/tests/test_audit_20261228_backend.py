"""Audit 2026-12-28 backend tests: disclosure invariant + agent-only
confirmation, unified consent revocation, RBAC/metrics, security
headers, tamper-evident audit trail, transactions, OpenAPI.

Offline, fake LiveKit minter, no real keys/credits. From repo root:
    agent/.venv/bin/python -m unittest \
        backend.tests.test_audit_20261228_backend -v
"""
import hashlib
import http.client
import json
import sys
import tempfile
import threading
import time
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from backend.app import (  # noqa: E402
    SECURITY_HEADERS, BackendApp, BackendConfig, ConfigError,
    build_openapi_spec, make_handler, sign_agent_request,
)
from backend.tests.test_backend import (  # noqa: E402
    AGENT_TOKEN, AGENT_TOKEN_B, KEY, TOKEN_A, TOKEN_B, FakeMinter, call,
    create_session, grant_consent, make_app,
)

ADMIN = "test-admin-token-0123456789abcd"
OPERATOR = "test-operator-token-0123456789"
MEMBER = "test-member-token-0123456789ab"
AGENT_SECRET = "test-agent-signing-secret-0123456789"


def make_rbac_app(tmp_path, **overrides):
    config = BackendConfig(
        tokens={TOKEN_A: "owner-a", TOKEN_B: "owner-b"},
        principals={
            ADMIN: {"owner": "owner-a", "role": "admin"},
            OPERATOR: {"owner": "owner-a", "role": "operator"},
            MEMBER: {"owner": "owner-a", "role": "member"},
        },
        agent_tokens={AGENT_TOKEN: "owner-a", AGENT_TOKEN_B: "owner-b"},
        agent_secrets={"owner-a": AGENT_SECRET},
        encryption_key=KEY, data_dir=tmp_path / "data",
        livekit_url="wss://example.livekit.cloud", **overrides)
    return BackendApp(config, token_minter=FakeMinter())


class Audit20261228Case(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp_path = Path(self._tmp.name)
        self.app = make_rbac_app(self.tmp_path)

    def tearDown(self):
        self._tmp.cleanup()

    def session(self, **kwargs):
        status, body = create_session(self.app, **kwargs)
        self.assertEqual(status, 201, body)
        return body["session_id"]

    def get_session(self, sid, token=TOKEN_A):
        status, body = call(self.app, "GET", f"/v1/sessions/{sid}",
                            token=token)
        self.assertEqual(status, 200, body)
        return body

    def disclose(self, sid, token=AGENT_TOKEN):
        return call(self.app, "POST", f"/v1/sessions/{sid}/events",
                    token=token,
                    payload={"type": "disclosure_playback_confirmed"})

    def events(self, sid, token=TOKEN_A):
        status, body = call(self.app, "GET", f"/v1/sessions/{sid}/events",
                            token=token)
        self.assertEqual(status, 200, body)
        return body["events"]


class DisclosureInvariantTests(Audit20261228Case):
    def test_no_active_without_disclosure_any_role(self):
        sid = self.session()
        call(self.app, "POST", f"/v1/sessions/{sid}/transition",
             payload={"to": "consented"})
        for token in (TOKEN_A, ADMIN, OPERATOR):
            status, body = call(
                self.app, "POST", f"/v1/sessions/{sid}/transition",
                token=token, payload={"to": "active"})
            self.assertEqual(status, 409, (token, body))
            self.assertFalse(body["disclosure_given"])
        record = self.get_session(sid)
        self.assertEqual(record["status"], "consented")
        self.assertFalse(record["disclosure_given"])

    def test_store_write_boundary_enforces_invariant(self):
        sid = self.session()
        record = self.get_session(sid)
        with self.assertRaises(ValueError):
            self.app.store.put("owner-a", "sessions",
                               {**record, "status": "active"})
        self.disclose(sid)
        record = self.get_session(sid)
        self.assertTrue(record["disclosure_given"])
        with self.assertRaises(ValueError):  # cannot un-give disclosure
            self.app.store.put("owner-a", "sessions",
                               {**record, "status": "paused",
                                "disclosure_given": False})

    def test_owner_and_rbac_roles_cannot_confirm_disclosure(self):
        sid = self.session()
        for token in (TOKEN_A, ADMIN, OPERATOR, MEMBER):
            status, body = self.disclose(sid, token=token)
            self.assertEqual(status, 403, (token, body))
        # Rejected attempts record nothing and change nothing.
        self.assertEqual(self.events(sid), [])
        record = self.get_session(sid)
        self.assertEqual(record["status"], "created")
        self.assertFalse(record["disclosure_given"])
        self.assertIsNone(record["disclosure_confirmed_at"])

    def test_agent_of_other_owner_cannot_confirm(self):
        sid = self.session()
        self.assertEqual(self.disclose(sid, token=AGENT_TOKEN_B)[0], 404)
        self.assertFalse(self.get_session(sid)["disclosure_given"])

    def test_agent_token_confirms_and_activates_atomically(self):
        sid = self.session()
        status, event = self.disclose(sid)
        self.assertEqual(status, 201, event)
        self.assertEqual(event["status"], "active")
        record = self.get_session(sid)
        self.assertTrue(record["disclosure_given"])
        self.assertEqual(record["status"], "active")
        self.assertEqual([e["type"] for e in self.events(sid)],
                         ["disclosure_playback_confirmed"])
        self.assertEqual(self.events(sid)[0]["actor_role"], "agent")

    def test_agent_hmac_signature_confirms(self):
        sid = self.session()
        path = f"/v1/sessions/{sid}/events"
        body = json.dumps(
            {"type": "disclosure_playback_confirmed"}).encode()
        ts = int(time.time())
        headers = {
            "x-agent-timestamp": str(ts),
            "x-agent-signature": sign_agent_request(
                AGENT_SECRET, method="POST", path=path, timestamp=ts,
                body=body),
        }
        status, event = self.app.handle("POST", path, headers, body)
        self.assertEqual(status, 201, event)
        self.assertTrue(self.get_session(sid)["disclosure_given"])

    def test_agent_hmac_rejects_bad_stale_and_tampered(self):
        sid = self.session()
        path = f"/v1/sessions/{sid}/events"
        body = json.dumps(
            {"type": "disclosure_playback_confirmed"}).encode()
        now = int(time.time())
        cases = [
            # wrong secret
            (now, sign_agent_request("x" * 32, method="POST", path=path,
                                     timestamp=now, body=body), body),
            # stale timestamp, valid signature
            (now - 3600, sign_agent_request(
                AGENT_SECRET, method="POST", path=path,
                timestamp=now - 3600, body=body), body),
            # signature for a different body (tampered payload)
            (now, sign_agent_request(AGENT_SECRET, method="POST",
                                     path=path, timestamp=now,
                                     body=b"{}"), body),
            # owner token misused as the signing secret
            (now, sign_agent_request(TOKEN_A, method="POST", path=path,
                                     timestamp=now, body=body), body),
        ]
        for ts, signature, sent in cases:
            status, _ = self.app.handle("POST", path, {
                "x-agent-timestamp": str(ts),
                "x-agent-signature": signature}, sent)
            self.assertEqual(status, 401, (ts, signature))
        self.assertFalse(self.get_session(sid)["disclosure_given"])
        self.assertEqual(self.events(sid), [])

    def test_agent_credential_must_be_separate_from_owner(self):
        with self.assertRaises(ConfigError):
            BackendConfig(tokens={TOKEN_A: "owner-a"},
                          agent_tokens={TOKEN_A: "owner-a"})
        with self.assertRaises(ConfigError):
            BackendConfig(tokens={TOKEN_A: "owner-a"},
                          agent_secrets={"owner-a": TOKEN_A})
        with self.assertRaises(ConfigError):
            BackendConfig(principals={MEMBER: {"owner": "o",
                                               "role": "superuser"}})


class ConsentRevocationTests(Audit20261228Case):
    def test_revoke_terminates_live_session_and_requires_ack(self):
        consent = grant_consent(self.app)
        status, body = call(self.app, "POST", "/v1/sessions",
                            payload={"consent_id": consent["id"]})
        sid = body["session_id"]
        self.disclose(sid)
        self.assertEqual(self.get_session(sid)["status"], "active")

        status, revoked = call(self.app, "DELETE",
                               f"/v1/consents/{consent['id']}")
        self.assertEqual(status, 200, revoked)
        self.assertTrue(revoked["agent_ack_required"])
        self.assertEqual(len(revoked["affected_sessions"]), 1)
        affected = revoked["affected_sessions"][0]
        self.assertEqual(affected["session_id"], sid)
        self.assertEqual(affected["previous_status"], "active")
        self.assertEqual(affected["status"], "terminated")
        self.assertTrue(affected["command_id"])
        record = self.get_session(sid)
        self.assertEqual(record["status"], "terminated")
        self.assertEqual(record["termination_reason"], "consent_revoked")
        self.assertTrue(record["agent_ack_required"])

        revoked_events = [e for e in self.events(sid)
                          if e["type"] == "consent_revoked"]
        self.assertEqual(len(revoked_events), 1)
        self.assertTrue(revoked_events[0]["payload"]["requires_agent_ack"])
        # Agent can observe the event with its own credential.
        self.assertEqual(
            [e["type"] for e in self.events(sid, token=AGENT_TOKEN)],
            ["disclosure_playback_confirmed", "consent_revoked"])

        # Owner cannot ack; only the agent can.
        status, _ = call(self.app, "POST", f"/v1/sessions/{sid}/events",
                         payload={"type": "consent_revocation_ack"})
        self.assertEqual(status, 403)
        self.assertTrue(self.get_session(sid)["agent_ack_required"])
        status, ack = call(self.app, "POST", f"/v1/sessions/{sid}/events",
                           token=AGENT_TOKEN,
                           payload={"type": "consent_revocation_ack",
                                    "command_id": revoked_events[0]
                                    ["payload"]["command_id"]})
        self.assertEqual(status, 201, ack)
        self.assertTrue(ack["acknowledged"])
        self.assertFalse(ack["agent_ack_required"])
        self.assertFalse(self.get_session(sid)["agent_ack_required"])
        # Terminated stays terminated; disclosure cannot resurrect it.
        self.disclose(sid)
        self.assertEqual(self.get_session(sid)["status"], "terminated")

    def test_revoke_created_session_and_idempotent(self):
        consent = grant_consent(self.app)
        _, body = call(self.app, "POST", "/v1/sessions",
                       payload={"consent_id": consent["id"]})
        sid = body["session_id"]
        status, revoked = call(self.app, "DELETE",
                               f"/v1/consents/{consent['id']}")
        self.assertEqual(status, 200, revoked)
        self.assertEqual(self.get_session(sid)["status"], "terminated")
        # Re-revoke: no duplicate event, no affected sessions.
        status, again = call(self.app, "DELETE",
                             f"/v1/consents/{consent['id']}")
        self.assertEqual(status, 200, again)
        self.assertEqual(again["affected_sessions"], [])
        self.assertEqual(
            len([e for e in self.events(sid)
                 if e["type"] == "consent_revoked"]), 1)

    def test_revoke_with_other_active_grant_keeps_session(self):
        first = grant_consent(self.app)
        grant_consent(self.app)  # second active grant, same subject
        _, body = call(self.app, "POST", "/v1/sessions",
                       payload={"consent_id": first["id"]})
        sid = body["session_id"]
        self.disclose(sid)
        status, revoked = call(self.app, "DELETE",
                               f"/v1/consents/{first['id']}")
        self.assertEqual(status, 200, revoked)
        self.assertEqual(revoked["affected_sessions"], [])
        self.assertEqual(self.get_session(sid)["status"], "active")

    def test_revoke_terminal_session_emits_no_event(self):
        consent = grant_consent(self.app)
        _, body = call(self.app, "POST", "/v1/sessions",
                       payload={"consent_id": consent["id"]})
        sid = body["session_id"]
        call(self.app, "POST", f"/v1/sessions/{sid}/transition",
             payload={"to": "completed"})
        status, revoked = call(self.app, "DELETE",
                               f"/v1/consents/{consent['id']}")
        self.assertEqual(revoked["affected_sessions"], [])
        self.assertEqual(self.events(sid), [])

    def test_consent_revoked_event_cannot_be_forged(self):
        sid = self.session()
        for token in (TOKEN_A, AGENT_TOKEN):
            status, _ = call(self.app, "POST",
                             f"/v1/sessions/{sid}/events", token=token,
                             payload={"type": "consent_revoked"})
            self.assertEqual(status, 403)


class RbacTests(Audit20261228Case):
    def test_metrics_admin_only(self):
        for token in (MEMBER, OPERATOR, AGENT_TOKEN):
            self.assertEqual(
                call(self.app, "GET", "/v1/metrics", token=token)[0], 403)
        for token in (ADMIN, TOKEN_A):  # admin, and owner above admin
            self.assertEqual(
                call(self.app, "GET", "/v1/metrics", token=token)[0], 200)

    def test_audit_and_export_admin_only(self):
        for path in ("/v1/audit", "/v1/export"):
            for token in (MEMBER, OPERATOR, AGENT_TOKEN):
                self.assertEqual(
                    call(self.app, "GET", path, token=token)[0], 403, path)
            self.assertEqual(
                call(self.app, "GET", path, token=ADMIN)[0], 200, path)

    def test_member_read_only_operator_runs_sessions(self):
        sid = self.session()
        self.assertEqual(call(self.app, "GET", "/v1/sessions",
                              token=MEMBER)[0], 200)
        self.assertEqual(call(self.app, "GET", f"/v1/sessions/{sid}",
                              token=MEMBER)[0], 200)
        for method, path, payload in (
                ("POST", "/v1/sessions", {"consent_subject": "subject-1"}),
                ("POST", "/v1/consents", {"subject": "x"}),
                ("POST", f"/v1/sessions/{sid}/transition",
                 {"to": "consented"}),
                ("DELETE", f"/v1/sessions/{sid}", None),
                ("POST", "/v1/retention/cleanup", {})):
            self.assertEqual(
                call(self.app, method, path, token=MEMBER,
                     payload=payload)[0], 403, (method, path))
        # Operator can run the session lifecycle but not delete/admin.
        self.assertEqual(call(
            self.app, "POST", f"/v1/sessions/{sid}/transition",
            token=OPERATOR, payload={"to": "consented"})[0], 200)
        self.assertEqual(call(self.app, "DELETE", f"/v1/sessions/{sid}",
                              token=OPERATOR)[0], 403)
        self.assertEqual(call(self.app, "DELETE", f"/v1/sessions/{sid}",
                              token=ADMIN)[0], 200)

    def test_agent_scope_is_narrow(self):
        sid = self.session()
        for method, path, payload in (
                ("GET", "/v1/sessions", None),
                ("POST", "/v1/sessions", {"consent_subject": "subject-1"}),
                ("GET", "/v1/consents", None),
                ("POST", "/v1/consents", {"subject": "x"}),
                ("GET", "/v1/notes", None),
                ("GET", "/v1/openapi.json", None),
                ("POST", f"/v1/sessions/{sid}/transition",
                 {"to": "consented"})):
            self.assertEqual(
                call(self.app, method, path, token=AGENT_TOKEN,
                     payload=payload)[0], 403, (method, path))
        # Allowed: read session/events, post events and notes.
        self.assertEqual(call(self.app, "GET", f"/v1/sessions/{sid}",
                              token=AGENT_TOKEN)[0], 200)
        self.assertEqual(call(self.app, "POST", "/v1/notes",
                              token=AGENT_TOKEN,
                              payload={"title": "n", "body": "b",
                                       "session_id": sid})[0], 201)

    def test_env_principals_and_agent_parsing(self):
        config = BackendConfig.from_env({
            "BACKEND_PRINCIPALS_JSON": json.dumps(
                {MEMBER: {"owner": "owner-a", "role": "member"}}),
            "BACKEND_AGENT_TOKEN": AGENT_TOKEN,
            "BACKEND_AGENT_OWNER_ID": "owner-a",
            "BACKEND_AGENT_SIGNING_SECRET": AGENT_SECRET,
        })
        self.assertEqual(config.principals[MEMBER]["role"], "member")
        self.assertEqual(config.agent_tokens[AGENT_TOKEN], "owner-a")
        self.assertEqual(config.agent_secrets["owner-a"], AGENT_SECRET)
        self.assertTrue(config.auth_configured)
        text = repr(config)
        for secret in (MEMBER, AGENT_TOKEN, AGENT_SECRET):
            self.assertNotIn(secret, text)
        with self.assertRaises(ConfigError):  # agent reuses owner token
            BackendConfig.from_env({
                "BACKEND_API_TOKEN": TOKEN_A,
                "BACKEND_AGENT_TOKEN": TOKEN_A})


class AuditTrailTests(Audit20261228Case):
    def test_chain_valid_and_records_key_actions(self):
        consent = grant_consent(self.app)
        _, body = call(self.app, "POST", "/v1/sessions",
                       payload={"consent_id": consent["id"]})
        sid = body["session_id"]
        self.disclose(sid)
        call(self.app, "DELETE", f"/v1/consents/{consent['id']}")
        status, audit = call(self.app, "GET", "/v1/audit", token=ADMIN)
        self.assertEqual(status, 200, audit)
        self.assertTrue(audit["chain_valid"])
        actions = [e["action"] for e in audit["entries"]]
        for expected in ("consent.created", "session.created",
                         "disclosure.confirmed", "consent.revoked"):
            self.assertIn(expected, actions)
        seqs = [e["seq"] for e in audit["entries"]]
        self.assertEqual(seqs, list(range(1, len(seqs) + 1)))
        # No raw ids/subjects/secrets in the trail.
        blob = json.dumps(audit)
        self.assertNotIn(sid, blob)
        self.assertNotIn("subject-1", blob)
        self.assertNotIn(TOKEN_A, blob)

    def test_tampering_breaks_chain(self):
        self.session()
        self.assertTrue(self.app.audit.verify("owner-a"))
        digest = hashlib.sha256(b"owner-a").hexdigest()
        path = (self.tmp_path / "data" / digest / "audit" / "audit.jsonl")
        lines = path.read_text().splitlines()
        entry = json.loads(lines[0])
        entry["action"] = "session.created.forged"
        lines[0] = json.dumps(entry, sort_keys=True)
        path.write_text("\n".join(lines) + "\n")
        self.assertFalse(self.app.audit.verify("owner-a"))
        _, audit = call(self.app, "GET", "/v1/audit", token=ADMIN)
        self.assertFalse(audit["chain_valid"])


class TransactionTests(Audit20261228Case):
    def test_failed_revoke_rolls_back_everything(self):
        consent = grant_consent(self.app)
        _, body = call(self.app, "POST", "/v1/sessions",
                       payload={"consent_id": consent["id"]})
        sid = body["session_id"]
        self.disclose(sid)
        audit_before = len(self.app.audit.entries("owner-a"))
        real_put = self.app.store.put
        calls = {"n": 0}

        def failing_put(owner, kind, record):
            calls["n"] += 1
            if calls["n"] == 2:  # consent written, session write fails
                raise OSError("simulated disk failure")
            return real_put(owner, kind, record)

        self.app.store.put = failing_put
        try:
            status, _ = call(self.app, "DELETE",
                             f"/v1/consents/{consent['id']}")
        finally:
            self.app.store.put = real_put
        self.assertEqual(status, 500)
        # Consent still active, session still active, no event, no audit.
        _, listing = call(self.app, "GET", "/v1/consents")
        self.assertEqual(listing["consents"][0]["status"], "active")
        self.assertEqual(self.get_session(sid)["status"], "active")
        self.assertNotIn("consent_revoked",
                         [e["type"] for e in self.events(sid)])
        self.assertEqual(len(self.app.audit.entries("owner-a")),
                         audit_before)
        self.assertTrue(self.app.audit.verify("owner-a"))

    def test_expected_version_compare_and_swap(self):
        sid = self.session()
        version = self.get_session(sid)["version"]
        status, _ = call(self.app, "POST",
                         f"/v1/sessions/{sid}/transition",
                         payload={"to": "consented",
                                  "expected_version": version + 5})
        self.assertEqual(status, 409)
        self.assertEqual(self.get_session(sid)["status"], "created")
        status, body = call(self.app, "POST",
                            f"/v1/sessions/{sid}/transition",
                            payload={"to": "consented",
                                     "expected_version": version})
        self.assertEqual(status, 200, body)
        self.assertEqual(body["version"], version + 1)

    def test_concurrent_transitions_exactly_one_wins(self):
        sid = self.session()
        self.disclose(sid)
        call(self.app, "POST", f"/v1/sessions/{sid}/transition",
             payload={"to": "paused"})
        version = self.get_session(sid)["version"]
        results = []

        def attempt(target):
            results.append(call(
                self.app, "POST", f"/v1/sessions/{sid}/transition",
                payload={"to": target, "expected_version": version})[0])

        threads = [threading.Thread(target=attempt, args=(t,))
                   for t in ("active", "terminated")]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(sorted(results), [200, 409])
        record = self.get_session(sid)
        self.assertIn(record["status"], ("active", "terminated"))
        if record["status"] == "active":
            self.assertTrue(record["disclosure_given"])


class OpenApiAndHeadersTests(Audit20261228Case):
    def test_openapi_endpoint_and_checked_in_file(self):
        self.assertEqual(call(self.app, "GET", "/v1/openapi.json",
                              token=None)[0], 401)
        status, spec = call(self.app, "GET", "/v1/openapi.json",
                            token=MEMBER)
        self.assertEqual(status, 200)
        self.assertEqual(spec["openapi"], "3.1.0")
        for path in ("/v1/sessions", "/v1/sessions/{id}/transition",
                     "/v1/sessions/{id}/events", "/v1/consents/{id}",
                     "/v1/metrics", "/v1/audit", "/v1/openapi.json"):
            self.assertIn(path, spec["paths"])
        self.assertEqual(
            spec["paths"]["/v1/metrics"]["get"]["x-required-role"],
            "admin")
        checked_in = json.loads(
            (Path(__file__).resolve().parents[1]
             / "openapi.json").read_text())
        self.assertEqual(checked_in, build_openapi_spec())
        self.assertEqual(spec, checked_in)

    def test_security_headers_on_real_http(self):
        server = ThreadingHTTPServer(("127.0.0.1", 0),
                                     make_handler(self.app))
        thread = threading.Thread(target=server.serve_forever,
                                  daemon=True)
        thread.start()
        try:
            for path, headers in (
                    ("/health", {}),
                    ("/v1/metrics",
                     {"Authorization": f"Bearer {MEMBER}"})):  # 403 too
                conn = http.client.HTTPConnection(
                    "127.0.0.1", server.server_address[1], timeout=5)
                conn.request("GET", path, headers=headers)
                response = conn.getresponse()
                response.read()
                for name, value in SECURITY_HEADERS.items():
                    self.assertEqual(response.getheader(name), value,
                                     (path, name))
                conn.close()
        finally:
            server.shutdown()
            server.server_close()

    def test_health_reports_agent_credential_without_secrets(self):
        status, body = call(self.app, "GET", "/health", token=None)
        self.assertEqual(status, 200)
        self.assertTrue(body["agent_credential_configured"])
        self.assertNotIn(AGENT_TOKEN, json.dumps(body))
        bare = make_app(self.tmp_path / "bare")
        # make_app configures agent tokens; strip to check False path.
        bare.config.agent_tokens = {}
        bare.config.agent_secrets = {}
        _, body = call(bare, "GET", "/health", token=None)
        self.assertFalse(body["agent_credential_configured"])


if __name__ == "__main__":
    unittest.main()
