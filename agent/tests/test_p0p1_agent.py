"""Audit P0/P1 agent fixes (2026-12-28, second pass).

- CONSENT_REQUIRED=false rejected in production (APP_ENV/TWIN_ENV).
- meeting_link: malformed IPv6 / invalid port never valid, never
  raise; fragments stripped from every returned URL.
- backend_sync consent watchdog: consent ack and control
  (takeover/resume) ack are separate states; a control ack owed
  without a transition is still sent once; queued room acks are
  never overwritten.

All offline, mocks only, no credits.
"""
import json
import os
import tempfile
import unittest
from types import SimpleNamespace

from src.backend_sync import BackendSyncClient, session_ack_states
from src.config import Config, ConfigError
from src.consent import ConsentError
from src.meeting_link import parse_meeting_link
from src.pipeline import TwinRuntime

SECRET = "test-agent-secret-0123456789"
TOKEN = "test-backend-token-0123456789"


class ProductionConsentTests(unittest.TestCase):
    def test_consent_false_rejected_in_production_both_vars(self):
        for env in ({"APP_ENV": "production",
                     "CONSENT_REQUIRED": "false"},
                    {"TWIN_ENV": "production",
                     "CONSENT_REQUIRED": "0"},
                    {"APP_ENV": " Production ",
                     "CONSENT_REQUIRED": "no"},
                    {"APP_ENV": "development",
                     "TWIN_ENV": "production",
                     "CONSENT_REQUIRED": "off"},
                    {"APP_ENV": "prod", "CONSENT_REQUIRED": "false"}):
            with self.assertRaises(ConfigError, msg=str(env)):
                Config.from_env(env)

    def test_consent_true_and_default_allowed_in_production(self):
        cfg = Config.from_env({"APP_ENV": "production"})
        self.assertTrue(cfg.is_production)
        self.assertTrue(cfg.consent_required)
        cfg = Config.from_env({"TWIN_ENV": "production",
                               "CONSENT_REQUIRED": "true"})
        self.assertTrue(cfg.consent_required)

    def test_consent_false_still_allowed_outside_production(self):
        for env in ({"CONSENT_REQUIRED": "false"},
                    {"APP_ENV": "development",
                     "CONSENT_REQUIRED": "false"},
                    {"TWIN_ENV": "staging",
                     "CONSENT_REQUIRED": "false"}):
            cfg = Config.from_env(env)
            self.assertFalse(cfg.is_production)
            self.assertFalse(cfg.consent_required)

    def test_direct_config_bypass_still_rejected_live_and_start(self):
        cfg = Config(app_env="production", consent_required=False)
        with self.assertRaises(ConfigError):
            cfg.require_live()
        with tempfile.TemporaryDirectory() as tmp:
            runtime = TwinRuntime(Config(
                app_env="production", consent_required=False,
                sessions_dir=tmp))
            with self.assertRaises(ConsentError):
                runtime.start()


class MeetingLinkHardeningTests(unittest.TestCase):
    def test_malformed_ipv6_never_raises_never_valid(self):
        for url in ("https://[::1/abc-defg-hij",
                    "https://[::ffff:999.1.1.1]/x",
                    "join https://[v1.fe80::]/meet please",
                    "https://meet.google.com]/abc-defg-hij"):
            plan = parse_meeting_link(url)
            self.assertFalse(plan.valid, url)
            self.assertEqual(plan.platform, "unknown", url)

    def test_invalid_port_never_valid(self):
        for url in ("https://meet.google.com:99999/abc-defg-hij",
                    "https://meet.google.com:65536/abc-defg-hij",
                    "https://meet.google.com:abc/abc-defg-hij",
                    "https://meet.google.com:0/abc-defg-hij",
                    "https://meet.google.com:-1/abc-defg-hij",
                    "https://meet.google.com:/abc-defg-hij",
                    "https://zoom.us:99999/j/12345678901",
                    "https://teams.microsoft.com:xyz/meet/123"):
            plan = parse_meeting_link(url)
            self.assertFalse(plan.valid, url)

    def test_valid_explicit_port_still_valid(self):
        plan = parse_meeting_link(
            "https://meet.google.com:443/abc-defg-hij")
        self.assertTrue(plan.valid)
        self.assertEqual(plan.platform, "google_meet")

    def test_fragment_stripped_valid_and_invalid(self):
        plan = parse_meeting_link(
            "https://meet.google.com/abc-defg-hij#token=secret123")
        self.assertTrue(plan.valid)
        self.assertNotIn("#", plan.url)
        self.assertNotIn("secret123", plan.url)
        plan = parse_meeting_link(
            "https://zoom.us/j/12345678901?pwd=s3cret#fragsecret")
        self.assertTrue(plan.valid)
        self.assertNotIn("#", plan.url)
        self.assertNotIn("fragsecret", plan.url)
        self.assertNotIn("s3cret", plan.url)
        bad = parse_meeting_link("https://example.com/meeting#secret")
        self.assertFalse(bad.valid)
        self.assertNotIn("#", bad.url)
        self.assertNotIn("secret", bad.url)


class FakeResponse:
    def __init__(self, status=200, body=None):
        self.status = status
        self._body = json.dumps(body or {}).encode("utf-8")

    def read(self, _n=None):
        return self._body

    def close(self):
        pass


class RouterOpener:
    def __init__(self, handler):
        self.handler = handler
        self.requests = []

    def __call__(self, request, timeout=None):
        self.requests.append(request)
        status, body = self.handler(request)
        return FakeResponse(status, body)

    def posted_types(self):
        types = []
        for request in self.requests:
            if request.get_method() == "POST" and request.data:
                types.append(json.loads(request.data)["type"])
        return types


def make_client(opener, tmp):
    return BackendSyncClient(
        base_url="https://backend.example", api_token=TOKEN,
        session_id="sess-1", agent_secret=SECRET, opener=opener,
        outbox_path=os.path.join(tmp, "outbox.jsonl"),
        sleeper=lambda _s: None, consent_cache_ttl_s=0)


def session_router(session):
    def handler(request):
        url = request.full_url
        if request.get_method() == "GET" and url.endswith(
                "/sessions/sess-1"):
            return 200, dict(session)
        if request.get_method() == "GET" and url.endswith(
                "/sessions/sess-1/events"):
            return 200, {"events": []}
        if request.get_method() == "GET" and "/consents/" in url:
            return 200, {"id": "consent-1", "subject": "client-1",
                         "status": "active",
                         "scopes": ["meeting", "notes"],
                         "expires_at": None, "revoked_at": None}
        if request.get_method() == "POST":
            return 201, {"id": "evt-1"}
        return 404, {"error": "not found"}
    return handler


BASE_SESSION = {"id": "sess-1", "status": "active",
                "consent_subject": "client-1",
                "consent_id": "consent-1", "room": "ai-twin-abc"}


class SeparateAckStateTests(unittest.TestCase):
    def test_session_ack_states_separation(self):
        paused = {**BASE_SESSION, "status": "paused",
                  "agent_ack_required": True,
                  "control_action": "takeover"}
        self.assertEqual(
            session_ack_states(paused),
            {"consent_ack_required": False,
             "control_ack_required": True})
        revoked = {**BASE_SESSION, "status": "terminated",
                   "agent_ack_required": True,
                   "consent_revoked_at": "2026-12-28T00:00:00+00:00",
                   "termination_reason": "consent_revoked"}
        self.assertEqual(
            session_ack_states(revoked),
            {"consent_ack_required": True,
             "control_ack_required": False})
        explicit = {**BASE_SESSION, "consent_ack_required": True,
                    "control_ack_required": True}
        self.assertEqual(
            session_ack_states(explicit),
            {"consent_ack_required": True,
             "control_ack_required": True})
        self.assertEqual(
            session_ack_states(BASE_SESSION),
            {"consent_ack_required": False,
             "control_ack_required": False})

    def test_control_ack_required_is_not_consent_revocation(self):
        # Regression: /control takeover sets paused + legacy
        # agent_ack_required; the watchdog used to read that as
        # consent revoked and kill the meeting.
        for session in (
                {**BASE_SESSION, "status": "paused",
                 "agent_ack_required": True,
                 "control_action": "takeover"},
                {**BASE_SESSION, "status": "active",
                 "agent_ack_required": True,
                 "control_action": "resume"},
                {**BASE_SESSION, "status": "paused",
                 "control_ack_required": True,
                 "control_action": "takeover"}):
            with tempfile.TemporaryDirectory() as tmp:
                client = make_client(
                    RouterOpener(session_router(session)), tmp)
                returned = client.require_consent({"client-1"},
                                                  force=True)
                self.assertTrue(returned["control_ack_required"])
                self.assertFalse(returned["consent_ack_required"])

    def test_consent_ack_required_still_fails_closed(self):
        for session in (
                {**BASE_SESSION, "status": "terminated",
                 "agent_ack_required": True,
                 "consent_revoked_at": "2026-12-28T00:00:00+00:00",
                 "termination_reason": "consent_revoked"},
                {**BASE_SESSION, "consent_ack_required": True}):
            with tempfile.TemporaryDirectory() as tmp:
                client = make_client(
                    RouterOpener(session_router(session)), tmp)
                with self.assertRaises(ConsentError):
                    client.require_consent({"client-1"}, force=True)

    def _runtime(self, opener, tmp):
        client = make_client(opener, tmp)
        return TwinRuntime(
            Config(consent_required=False, sessions_dir=tmp),
            backend_sync=client)

    def test_control_ack_without_transition_sent_once(self):
        session = {**BASE_SESSION, "status": "paused",
                   "control_ack_required": True,
                   "control_action": "takeover", "version": 3,
                   "updated_at": "2026-12-28T00:00:00+00:00"}
        opener = RouterOpener(session_router(session))
        with tempfile.TemporaryDirectory() as tmp:
            runtime = self._runtime(opener, tmp)
            runtime.set_external_takeover(True)  # already paused
            opener.requests.clear()
            # Same control key polled repeatedly: one ack only.
            for _ in range(3):
                runtime._sync_external_takeover(dict(session))
            self.assertEqual(opener.posted_types(), ["takeover_ack"])
            self.assertEqual(runtime.ack_states()["control_ack"],
                             "sent")
            self.assertEqual(runtime.ack_states()["consent_ack"],
                             "none")
            # A new control version is a new obligation.
            runtime._sync_external_takeover(
                {**session, "version": 4,
                 "updated_at": "2026-12-28T00:01:00+00:00"})
            self.assertEqual(opener.posted_types(),
                             ["takeover_ack", "takeover_ack"])

    def test_consent_and_control_acks_do_not_satisfy_each_other(self):
        opener = RouterOpener(session_router(BASE_SESSION))
        with tempfile.TemporaryDirectory() as tmp:
            runtime = self._runtime(opener, tmp)
            self.assertTrue(runtime.ack_takeover(True))
            self.assertEqual(runtime.ack_states()["consent_ack"],
                             "none")
            self.assertFalse(runtime._consent_ack_sent)
            self.assertTrue(runtime.ack_consent_revocation())
            self.assertEqual(opener.posted_types(),
                             ["takeover_ack",
                              "consent_revocation_ack"])
            # Consent ack once-only does not block later control acks.
            self.assertTrue(runtime.ack_consent_revocation())
            self.assertTrue(runtime.ack_takeover(False))
            self.assertEqual(opener.posted_types(),
                             ["takeover_ack", "consent_revocation_ack",
                              "takeover_ack"])

    def test_queued_room_acks_never_overwritten(self):
        opener = RouterOpener(session_router(BASE_SESSION))
        with tempfile.TemporaryDirectory() as tmp:
            runtime = self._runtime(opener, tmp)
            runtime.set_external_takeover(True)
            runtime.set_external_takeover(False)
            first = runtime.consume_external_takeover_ack()
            second = runtime.consume_external_takeover_ack()
            self.assertEqual(first["state"], "takeover")
            self.assertEqual(second["state"], "resumed")
            self.assertIsNone(runtime.consume_external_takeover_ack())


if __name__ == "__main__":
    unittest.main()
