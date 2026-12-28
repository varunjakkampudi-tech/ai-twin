"""Backend-agent integration regression (in-process backend).

The real BackendApp (backend/app.py) is driven through the real
agent BackendSyncClient via an opener adapter - no sockets, no
credits. This pins the cross-component contract that unit tests
with fake openers cannot: signed agent disclosure, authoritative
consent polling, control takeover/resume ack separation, consent
revocation + ack, chunked note dedupe, and outbox replay.
"""
import json
import os
import sys
import tempfile
import unittest
import urllib.parse
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from backend.app import BackendApp, BackendConfig  # noqa: E402

from src.backend_sync import BackendSyncClient  # noqa: E402
from src.config import Config  # noqa: E402
from src.consent import ConsentError  # noqa: E402
from src.pipeline import TwinRuntime  # noqa: E402

OWNER_TOKEN = "test-owner-token-0123456789abcd"
AGENT_SECRET = "test-agent-secret-0123456789abcd"
KEY = bytes(range(32))


class FakeResponse:
    def __init__(self, status, body):
        self.status = status
        self._body = json.dumps(body or {}).encode("utf-8")

    def read(self, _n=None):
        return self._body

    def close(self):
        pass


class InProcessOpener:
    """urllib opener adapter onto BackendApp.handle (no network)."""

    def __init__(self, app):
        self.app = app
        self.down = False
        self.requests = []

    def __call__(self, request, timeout=None):
        if self.down:
            raise ConnectionError("backend down (mock)")
        self.requests.append(request)
        path = urllib.parse.urlparse(request.full_url).path
        headers = {k.lower(): v for k, v in request.header_items()}
        status, body = self.app.handle(
            request.get_method(), path, headers, request.data or b"")
        return FakeResponse(status, body)


class BackendAgentIntegrationTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.app = BackendApp(
            BackendConfig(
                tokens={OWNER_TOKEN: "owner-a"},
                agent_secrets={"owner-a": AGENT_SECRET},
                encryption_key=KEY,
                data_dir=self.tmp / "data",
                livekit_url="wss://example.livekit.cloud"),
            token_minter=lambda **kw: "fake-jwt")
        self.opener = InProcessOpener(self.app)
        status, consent = self.call(
            "POST", "/v1/consents",
            {"subject": "client-1", "scopes": ["meeting", "notes"]})
        self.assertEqual(status, 201, consent)
        self.consent_id = consent["id"]
        status, session = self.call(
            "POST", "/v1/sessions", {"consent_subject": "client-1"})
        self.assertEqual(status, 201, session)
        self.session_id = session.get("session_id") or session["id"]
        self.client = BackendSyncClient(
            base_url="https://backend.example",
            session_id=self.session_id, agent_secret=AGENT_SECRET,
            opener=self.opener,
            outbox_path=str(self.tmp / "outbox.jsonl"),
            sleeper=lambda _s: None, consent_cache_ttl_s=0)

    def tearDown(self):
        self._tmp.cleanup()

    def call(self, method, path, payload=None):
        body = json.dumps(payload).encode() if payload is not None \
            else b""
        return self.app.handle(
            method, path,
            {"authorization": f"Bearer {OWNER_TOKEN}"}, body)

    def get_session(self):
        status, body = self.call(
            "GET", f"/v1/sessions/{self.session_id}")
        self.assertEqual(status, 200, body)
        return body

    def event_types(self):
        status, body = self.call(
            "GET", f"/v1/sessions/{self.session_id}/events")
        self.assertEqual(status, 200, body)
        return [e["type"] for e in body["events"]]

    def runtime(self):
        return TwinRuntime(
            Config(consent_required=True,
                   sessions_dir=str(self.tmp / "sessions"),
                   consent_subject="client-1"),
            consent_subject="client-1", backend_sync=self.client)

    def disclose(self):
        self.assertTrue(self.client.disclosure_confirmed(
            {"agent_session_id": "agent-1"}))
        record = self.get_session()
        self.assertTrue(record["disclosure_given"])
        self.assertEqual(record["status"], "active")

    def test_signed_disclosure_and_authoritative_consent(self):
        session = self.client.require_consent({"client-1"}, force=True)
        self.assertEqual(session["id"], self.session_id)
        self.disclose()
        self.assertIn("disclosure_playback_confirmed",
                      self.event_types())
        # Replay is idempotent at the agent layer (same key).
        self.assertTrue(self.client.disclosure_confirmed(
            {"agent_session_id": "agent-1"}))
        self.assertEqual(self.get_session()["status"], "active")

    def test_control_takeover_resume_ack_separate_from_consent(self):
        self.disclose()
        runtime = self.runtime()
        status, body = self.call(
            "POST", f"/v1/sessions/{self.session_id}/control",
            {"action": "takeover", "source": "studio"})
        self.assertEqual(status, 200, body)
        self.assertFalse(body["agent_acknowledged"])
        # Watchdog poll: paused + ack owed must NOT read as consent
        # revocation; audio suppresses and the control ack is sent.
        runtime._require_consent({"client-1"}, force=True)
        self.assertTrue(runtime.is_audio_suppressed())
        self.assertFalse(runtime.consent_revoked)
        self.assertEqual(runtime.ack_states()["control_ack"], "sent")
        self.assertEqual(runtime.ack_states()["consent_ack"], "none")
        self.assertIn("takeover_ack", self.event_types())

        status, body = self.call(
            "POST", f"/v1/sessions/{self.session_id}/control",
            {"action": "resume", "source": "studio"})
        self.assertEqual(status, 200, body)
        runtime._require_consent({"client-1"}, force=True)
        self.assertFalse(runtime.is_audio_suppressed())
        self.assertEqual(
            self.event_types().count("takeover_ack"), 2)
        self.assertNotIn("consent_revocation_ack", self.event_types())

    def test_consent_revocation_fails_closed_and_acks(self):
        self.disclose()
        runtime = self.runtime()
        status, _body = self.call(
            "DELETE", f"/v1/consents/{self.consent_id}")
        self.assertEqual(status, 200)
        with self.assertRaises(ConsentError):
            self.client.require_consent({"client-1"}, force=True)
        runtime.suppress_audio("consent_revoked")
        self.assertTrue(runtime.ack_consent_revocation())
        self.assertEqual(runtime.ack_states()["consent_ack"], "sent")
        types = self.event_types()
        self.assertIn("consent_revoked", types)
        self.assertIn("consent_revocation_ack", types)
        record = self.get_session()
        self.assertEqual(record["status"], "terminated")
        for field in ("consent_ack_required", "agent_ack_required"):
            if field in record:
                self.assertFalse(record[field], field)

    def test_emergency_stop_control_ack_not_consent_ack(self):
        self.disclose()
        runtime = self.runtime()
        status, body = self.call(
            "POST", f"/v1/sessions/{self.session_id}/control",
            {"action": "emergency_stop", "source": "studio"})
        self.assertEqual(status, 200, body)
        with self.assertRaises(ConsentError):
            self.client.require_consent({"client-1"}, force=True)
        runtime.suppress_audio("consent_revoked")
        # No revocation command is owed; the control command is.
        self.assertTrue(runtime.ack_consent_revocation())
        self.assertTrue(runtime.ack_pending_control())
        types = self.event_types()
        self.assertIn("takeover_ack", types)
        self.assertNotIn("consent_revocation_ack", types)
        record = self.get_session()
        for field in ("control_ack_required",
                      "takeover_ack_required",
                      "revocation_ack_required",
                      "agent_ack_required"):
            if field in record:
                self.assertFalse(record[field], field)

    def test_chunked_notes_dedupe_on_replay(self):
        self.disclose()
        note = {"title": "Session notes",
                "body": "తెలుగు గమనికలు. " * 3000}
        self.assertTrue(self.client.post_note(note))
        status, body = self.call("GET", "/v1/notes")
        self.assertEqual(status, 200, body)
        first_count = len(body["notes"])
        self.assertGreaterEqual(first_count, 2)  # chunked
        # Same logical note replayed: no duplicate chunks.
        self.assertTrue(self.client.post_note(note))
        status, body = self.call("GET", "/v1/notes")
        self.assertEqual(len(body["notes"]), first_count)

    def test_outbox_replay_after_backend_down(self):
        self.disclose()
        self.opener.down = True
        self.assertFalse(self.client.post_event(
            "session_finished", {"reason": "done"},
            idempotency_key="finish-1"))
        self.assertEqual(self.client.outbox_pending(), 1)
        self.opener.down = False
        self.assertEqual(self.client.flush_outbox(), 0)
        self.assertEqual(
            self.event_types().count("session_finished"), 1)
        # Second flush is a no-op, never a duplicate.
        self.assertEqual(self.client.flush_outbox(), 0)
        self.assertEqual(
            self.event_types().count("session_finished"), 1)


if __name__ == "__main__":
    unittest.main()
