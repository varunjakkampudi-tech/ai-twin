"""Audit #3 backend tests: consent, lifecycle, framing, metrics, export,
CORS for studio integration, and consent subject/id aliases.

No network beyond a loopback server on an ephemeral port, no real keys,
fake LiveKit minter (shared helpers from test_backend). From repo root:
    agent/.venv/bin/python -m unittest discover -s backend/tests -v
"""
import contextlib
import http.client
import io
import json
import socket
import sys
import tempfile
import threading
import unittest
from datetime import datetime, timedelta, timezone
from email.message import Message
from http.server import ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from backend.app import (  # noqa: E402
    DEFAULT_CORS_ORIGINS, MAX_BODY_BYTES, BackendConfig, ConfigError,
    format_structured_log, make_handler, normalize_origin,
    parse_cors_origins, route_template, validate_framing,
)
from backend.tests.test_backend import (  # noqa: E402
    AGENT_TOKEN, CONSENT_SUBJECT, TOKEN_A, TOKEN_B, call,
    create_session, grant_consent,
    make_app,
)

REPO_ROOT = Path(__file__).resolve().parents[2]


def iso_in(**kwargs):
    return (datetime.now(timezone.utc) + timedelta(**kwargs)).isoformat(
        timespec="seconds")


class Audit3Case(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp_path = Path(self._tmp.name)
        self.app = make_app(self.tmp_path)

    def tearDown(self):
        self._tmp.cleanup()

    def session(self, **kwargs):
        status, body = create_session(self.app, **kwargs)
        self.assertEqual(status, 201, body)
        return body

    def get_session(self, session_id, token=TOKEN_A):
        status, body = call(self.app, "GET", f"/v1/sessions/{session_id}",
                            token=token)
        self.assertEqual(status, 200, body)
        return body

    def confirm_disclosure(self, session_id):
        status, event = call(
            self.app, "POST", f"/v1/sessions/{session_id}/events",
            token=AGENT_TOKEN,
            payload={"type": "disclosure_playback_confirmed"})
        self.assertEqual(status, 201, event)
        return event

    def transition(self, session_id, to, token=TOKEN_A):
        return call(self.app, "POST",
                    f"/v1/sessions/{session_id}/transition", token=token,
                    payload={"to": to})


class GitignoreTests(unittest.TestCase):
    def test_backend_data_dir_is_gitignored(self):
        lines = (REPO_ROOT / ".gitignore").read_text().splitlines()
        self.assertIn("backend-data/", lines)


class AuthTests(Audit3Case):
    def test_non_ascii_bearer_is_401_not_type_error(self):
        for header in ("Bearer tökén-üñïçødé-0123456789",
                       "Bearer \U0001f600\U0001f600\U0001f600",
                       "bearer " + TOKEN_A):  # scheme case-insensitive
            status, _ = self.app.handle(
                "GET", "/v1/notes", {"authorization": header}, b"")
            self.assertIn(status, (200, 401))
        status, _ = self.app.handle(
            "GET", "/v1/notes",
            {"authorization": "Bearer tökén-üñïçødé-0123456789"}, b"")
        self.assertEqual(status, 401)
        # Bytes header values must not crash either.
        status, _ = self.app.handle(
            "GET", "/v1/notes",
            {"authorization": "Bearer tökén".encode("latin-1")}, b"")
        self.assertEqual(status, 401)


class FramingUnitTests(unittest.TestCase):
    def headers(self, **items):
        message = Message()
        for key, value in items.items():
            message[key.replace("_", "-")] = value
        return message

    def test_validate_framing(self):
        self.assertEqual(validate_framing(self.headers()), (0, None, None))
        self.assertEqual(
            validate_framing(self.headers(Content_Length="12")),
            (12, None, None))
        self.assertEqual(
            validate_framing(
                self.headers(Content_Length=str(MAX_BODY_BYTES)))[0],
            MAX_BODY_BYTES)
        for raw, expected in (("abc", 400), ("-1", 400), ("1.5", 400),
                              ("+5", 400), ("5 5", 400), ("", 400),
                              (str(MAX_BODY_BYTES + 1), 413)):
            length, status, _ = validate_framing(
                self.headers(Content_Length=raw))
            self.assertIsNone(length, raw)
            self.assertEqual(status, expected, raw)
        length, status, _ = validate_framing(
            self.headers(Transfer_Encoding="chunked"))
        self.assertIsNone(length)
        self.assertEqual(status, 411)
        # Duplicate Content-Length is ambiguous framing: reject.
        message = self.headers(Content_Length="5")
        message["Content-Length"] = "5"
        self.assertEqual(validate_framing(message)[1], 400)


class ConsentTests(Audit3Case):
    def test_create_list_and_revoke(self):
        status, consent = call(
            self.app, "POST", "/v1/consents",
            payload={"subject": "person-1",
                     "scopes": ["notes", "meeting", "notes"],
                     "expires_at": iso_in(days=7)})
        self.assertEqual(status, 201, consent)
        self.assertEqual(consent["subject"], "person-1")
        self.assertEqual(consent["scopes"], ["notes", "meeting"])  # deduped
        self.assertEqual(consent["status"], "active")
        self.assertTrue(consent["verified"])
        self.assertIsNone(consent["revoked_at"])

        status, listing = call(self.app, "GET", "/v1/consents")
        self.assertEqual(status, 200)
        self.assertEqual([c["id"] for c in listing["consents"]],
                         [consent["id"]])
        # Owner-scoped: B sees nothing and cannot revoke A's grant.
        self.assertEqual(
            call(self.app, "GET", "/v1/consents", token=TOKEN_B)[1]
            ["consents"], [])
        self.assertEqual(call(self.app, "DELETE",
                              f"/v1/consents/{consent['id']}",
                              token=TOKEN_B)[0], 404)

        status, revoked = call(self.app, "DELETE",
                               f"/v1/consents/{consent['id']}")
        self.assertEqual(status, 200, revoked)
        self.assertTrue(revoked["revoked"])
        self.assertIsNotNone(revoked["revoked_at"])
        # Soft revoke: audit trail stays listed, marked revoked.
        listing = call(self.app, "GET", "/v1/consents")[1]["consents"]
        self.assertEqual(listing[0]["status"], "revoked")
        # Re-revoke is idempotent; unknown id is 404.
        self.assertEqual(call(self.app, "DELETE",
                              f"/v1/consents/{consent['id']}")[0], 200)
        self.assertEqual(
            call(self.app, "DELETE", "/v1/consents/" + "0" * 32)[0], 404)

    def test_consent_validation(self):
        bad_payloads = (
            {},
            {"subject": "", "scopes": ["meeting"]},
            {"subject": "  ", "scopes": ["meeting"]},
            {"subject": 42, "scopes": ["meeting"]},
            {"subject": "x" * 201, "scopes": ["meeting"]},
            {"subject": "p", "scopes": []},
            {"subject": "p", "scopes": "meeting"},
            {"subject": "p", "scopes": ["meeting", "recording"]},
            {"subject": "p", "scopes": ["meeting"],
             "expires_at": "next week"},
            {"subject": "p", "scopes": ["meeting"], "expires_at": 123},
        )
        for payload in bad_payloads:
            status, _ = call(self.app, "POST", "/v1/consents",
                             payload=payload)
            self.assertEqual(status, 400, payload)
        # Unauthenticated grant is refused.
        self.assertEqual(call(self.app, "POST", "/v1/consents", token=None,
                              payload={"subject": "p",
                                       "scopes": ["meeting"]})[0], 401)
        # expires_at with Z suffix is accepted and normalised.
        status, consent = call(
            self.app, "POST", "/v1/consents",
            payload={"subject": "p", "scopes": ["meeting"],
                     "expires_at": "2027-06-01T00:00:00Z"})
        self.assertEqual(status, 201, consent)
        self.assertTrue(consent["expires_at"].endswith("+00:00"))

    def test_session_requires_active_full_consent(self):
        # No consent_subject at all, and unknown subject.
        self.assertEqual(call(self.app, "POST", "/v1/sessions",
                              payload={})[0], 403)
        self.assertEqual(call(self.app, "POST", "/v1/sessions",
                              payload={"consent_subject": "nobody"})[0], 403)
        self.assertEqual(call(self.app, "POST", "/v1/sessions",
                              payload={"consent_subject": 42})[0], 403)
        # Partial scope (meeting only) is not enough.
        call(self.app, "POST", "/v1/consents",
             payload={"subject": "partial", "scopes": ["meeting"]})
        self.assertEqual(
            call(self.app, "POST", "/v1/sessions",
                 payload={"consent_subject": "partial"})[0], 403)
        # Expired full consent is not enough.
        grant_consent(self.app, subject="expired",
                      expires_at=iso_in(days=-1))
        self.assertEqual(
            call(self.app, "POST", "/v1/sessions",
                 payload={"consent_subject": "expired"})[0], 403)
        # Revoked full consent is not enough.
        consent = grant_consent(self.app, subject="revoked-one")
        call(self.app, "DELETE", f"/v1/consents/{consent['id']}")
        self.assertEqual(
            call(self.app, "POST", "/v1/sessions",
                 payload={"consent_subject": "revoked-one"})[0], 403)
        # Another owner's consent never authorises this owner.
        grant_consent(self.app, subject="shared-name", token=TOKEN_B)
        self.assertEqual(
            call(self.app, "POST", "/v1/sessions",
                 payload={"consent_subject": "shared-name"})[0], 403)
        # Active, unexpired, both scopes: works, disclosure unconfirmed.
        body = self.session()
        self.assertEqual(body["status"], "created")
        self.assertFalse(body["disclosure_given"])
        self.assertEqual(body["consent_subject"], CONSENT_SUBJECT)
        record = self.get_session(body["session_id"])
        self.assertEqual(record["status"], "created")
        self.assertFalse(record["disclosure_given"])
        self.assertIsNone(record["disclosure_confirmed_at"])


class LifecycleTests(Audit3Case):
    def test_valid_transition_chain(self):
        sid = self.session()["session_id"]
        self.assertEqual(self.transition(sid, "consented")[0], 200)
        # P0: no active before agent-confirmed disclosure.
        self.assertEqual(self.transition(sid, "active")[0], 409)
        self.confirm_disclosure(sid)
        self.assertEqual(self.get_session(sid)["status"], "active")
        for target in ("paused", "active", "completed"):
            status, body = self.transition(sid, target)
            self.assertEqual(status, 200, body)
            self.assertEqual(body["status"], target)
            self.assertEqual(self.get_session(sid)["status"], target)

    def test_early_states_can_end_and_terminal_is_final(self):
        for first, end in ((None, "terminated"), ("consented", "completed"),
                           ("consented", "terminated")):
            sid = self.session()["session_id"]
            if first:
                self.assertEqual(self.transition(sid, first)[0], 200)
            self.assertEqual(self.transition(sid, end)[0], 200)
            # Terminal: nothing leaves completed/terminated.
            for target in ("created", "consented", "active", "paused",
                           "completed", "terminated"):
                self.assertEqual(self.transition(sid, target)[0], 409)
        # Paused can terminate/complete too.
        sid = self.session()["session_id"]
        self.transition(sid, "consented")
        self.confirm_disclosure(sid)
        self.transition(sid, "paused")
        self.assertEqual(self.transition(sid, "terminated")[0], 200)

    def test_invalid_transitions_are_409(self):
        sid = self.session()["session_id"]
        for target in ("active", "paused", "created"):  # skip / self
            status, body = self.transition(sid, target)
            self.assertEqual(status, 409, body)
            self.assertEqual(body["status"], "created")
        self.transition(sid, "consented")
        self.assertEqual(self.transition(sid, "paused")[0], 409)
        self.assertEqual(self.transition(sid, "created")[0], 409)
        self.assertEqual(self.transition(sid, "active")[0], 409)
        self.confirm_disclosure(sid)
        self.assertEqual(self.transition(sid, "consented")[0], 409)
        self.assertEqual(self.transition(sid, "active")[0], 409)

    def test_transition_validation_and_isolation(self):
        sid = self.session()["session_id"]
        self.assertEqual(self.transition(sid, "bogus")[0], 400)
        self.assertEqual(call(self.app, "POST",
                              f"/v1/sessions/{sid}/transition",
                              payload={})[0], 400)
        self.assertEqual(self.transition("0" * 32, "consented")[0], 404)
        self.assertEqual(
            self.transition(sid, "consented", token=TOKEN_B)[0], 404)
        self.assertEqual(self.get_session(sid)["status"], "created")

    def test_disclosure_event_activates_from_created_and_consented(self):
        for via_consented in (False, True):
            sid = self.session()["session_id"]
            if via_consented:
                self.transition(sid, "consented")
            status, event = call(
                self.app, "POST", f"/v1/sessions/{sid}/events",
                token=AGENT_TOKEN,
                payload={"type": "disclosure_playback_confirmed",
                         "payload": {"channel": "voice"}})
            self.assertEqual(status, 201, event)
            self.assertEqual(event["status"], "active")
            self.assertTrue(event["disclosure_given"])
            self.assertIsNotNone(event["disclosure_confirmed_at"])
            record = self.get_session(sid)
            self.assertEqual(record["status"], "active")
            self.assertTrue(record["disclosure_given"])
            self.assertEqual(record["disclosure_confirmed_at"],
                             event["disclosure_confirmed_at"])

    def test_other_events_do_not_change_session_state(self):
        sid = self.session()["session_id"]
        status, _ = call(self.app, "POST", f"/v1/sessions/{sid}/events",
                         payload={"type": "note.taken", "payload": {}})
        self.assertEqual(status, 201)
        record = self.get_session(sid)
        self.assertEqual(record["status"], "created")
        self.assertFalse(record["disclosure_given"])
        self.assertIsNone(record["disclosure_confirmed_at"])

    def test_disclosure_event_does_not_resurrect_terminal(self):
        sid = self.session()["session_id"]
        self.transition(sid, "terminated")
        status, event = call(
            self.app, "POST", f"/v1/sessions/{sid}/events",
            token=AGENT_TOKEN,
            payload={"type": "disclosure_playback_confirmed"})
        self.assertEqual(status, 201, event)  # event still recorded
        record = self.get_session(sid)
        self.assertEqual(record["status"], "terminated")
        self.assertFalse(record["disclosure_given"])


class DeleteAndExportTests(Audit3Case):
    def test_delete_session_cascades_events_and_linked_notes(self):
        sid = self.session()["session_id"]
        other_sid = self.session(subject="subject-2")["session_id"]
        for session_id in (sid, sid, other_sid):
            call(self.app, "POST", f"/v1/sessions/{session_id}/events",
                 payload={"type": "note.taken"})
        _, linked = call(self.app, "POST", "/v1/notes",
                         payload={"title": "linked", "body": "b",
                                  "session_id": sid})
        _, other_linked = call(self.app, "POST", "/v1/notes",
                               payload={"title": "other", "body": "b",
                                        "session_id": other_sid})
        _, unlinked = call(self.app, "POST", "/v1/notes",
                           payload={"title": "free", "body": "b"})

        # Cross-owner delete is 404 and deletes nothing.
        self.assertEqual(call(self.app, "DELETE", f"/v1/sessions/{sid}",
                              token=TOKEN_B)[0], 404)
        self.assertEqual(self.get_session(sid)["id"], sid)

        status, body = call(self.app, "DELETE", f"/v1/sessions/{sid}")
        self.assertEqual(status, 200, body)
        self.assertTrue(body["deleted"])
        self.assertEqual(body["deleted_events"], 2)
        self.assertEqual(body["deleted_notes"], 1)
        self.assertEqual(call(self.app, "GET", f"/v1/sessions/{sid}")[0],
                         404)
        self.assertEqual(
            call(self.app, "GET", f"/v1/sessions/{sid}/events")[0], 404)
        self.assertEqual(call(self.app, "GET",
                              f"/v1/notes/{linked['id']}")[0], 404)
        # Other session, its event/note and the unlinked note survive.
        self.assertEqual(self.get_session(other_sid)["id"], other_sid)
        events = call(self.app, "GET",
                      f"/v1/sessions/{other_sid}/events")[1]["events"]
        self.assertEqual(len(events), 1)
        self.assertEqual(call(self.app, "GET",
                              f"/v1/notes/{other_linked['id']}")[0], 200)
        self.assertEqual(call(self.app, "GET",
                              f"/v1/notes/{unlinked['id']}")[0], 200)
        # Second delete is 404.
        self.assertEqual(call(self.app, "DELETE", f"/v1/sessions/{sid}")[0],
                         404)

    def test_export_is_owner_scoped_all_kinds(self):
        sid = self.session()["session_id"]
        call(self.app, "POST", f"/v1/sessions/{sid}/events",
             payload={"type": "note.taken"})
        call(self.app, "POST", "/v1/notes",
             payload={"title": "n", "body": "b", "session_id": sid})
        call(self.app, "POST", "/v1/knowledge",
             payload={"title": "k", "body": "b"})
        # Owner B has one note of their own.
        call(self.app, "POST", "/v1/notes", token=TOKEN_B,
             payload={"title": "b-note", "body": "b"})

        status, export = call(self.app, "GET", "/v1/export")
        self.assertEqual(status, 200, export)
        self.assertIn("exported_at", export)
        self.assertEqual(len(export["sessions"]), 1)
        self.assertEqual(len(export["events"]), 1)
        self.assertEqual(len(export["notes"]), 1)
        self.assertEqual(len(export["knowledge"]), 1)
        self.assertEqual(len(export["consents"]), 1)
        self.assertEqual(export["consents"][0]["subject"], CONSENT_SUBJECT)

        status, export_b = call(self.app, "GET", "/v1/export",
                                token=TOKEN_B)
        self.assertEqual(status, 200)
        self.assertEqual(export_b["sessions"], [])
        self.assertEqual(export_b["events"], [])
        self.assertEqual(export_b["consents"], [])
        self.assertEqual([n["title"] for n in export_b["notes"]],
                         ["b-note"])
        self.assertEqual(call(self.app, "GET", "/v1/export",
                              token=None)[0], 401)
        self.assertEqual(call(self.app, "POST", "/v1/export",
                              payload={})[0], 405)


class MetricsAndLogTests(Audit3Case):
    def test_metrics_counters_by_route_and_status(self):
        self.assertEqual(call(self.app, "GET", "/v1/metrics",
                              token=None)[0], 401)
        sid = self.session()["session_id"]
        call(self.app, "GET", f"/v1/sessions/{sid}")
        call(self.app, "GET", "/v1/sessions/" + "0" * 32)
        call(self.app, "GET", "/v1/notes", token="wrong-token-0123456789")
        status, metrics = call(self.app, "GET", "/v1/metrics")
        self.assertEqual(status, 200, metrics)
        counters = metrics["by_route_status"]
        self.assertEqual(counters["POST /v1/consents"], {"201": 1})
        self.assertEqual(counters["POST /v1/sessions"], {"201": 1})
        # Record ids are templated away, never metric keys.
        self.assertEqual(counters["GET /v1/sessions/{id}"],
                         {"200": 1, "404": 1})
        self.assertNotIn(sid, json.dumps(counters))
        self.assertEqual(counters["GET /v1/notes"], {"401": 1})
        self.assertEqual(counters["GET /v1/metrics"],
                         {"401": 1, "200": 1})  # includes this call
        self.assertEqual(
            metrics["requests_total"],
            sum(sum(s.values()) for s in counters.values()))

    def test_route_template_bounds_cardinality(self):
        self.assertEqual(route_template("/v1/notes/abc?token=secret"),
                         "/v1/notes/{id}")
        self.assertEqual(route_template("/v1/sessions/x/transition"),
                         "/v1/sessions/{id}/transition")
        self.assertEqual(route_template("/v1/whatever/evil"), "unmatched")
        self.assertEqual(route_template("/health?x=1"), "/health")

    def test_structured_log_is_redacted(self):
        line = format_structured_log(
            "http_request", method="POST",
            path="/v1/notes/" + "a" * 32 + "?token=SECRET",
            status=201, duration_ms=1.23456)
        record = json.loads(line)
        self.assertEqual(record["route"], "/v1/notes/{id}")
        self.assertEqual(record["method"], "POST")
        self.assertEqual(record["status"], 201)
        self.assertNotIn("SECRET", line)
        self.assertNotIn("a" * 32, line)
        self.assertEqual(set(record),
                         {"ts", "event", "method", "route", "status",
                          "duration_ms"})


class RealServerTests(Audit3Case):
    """Raw-socket framing proofs against a real loopback server."""

    def setUp(self):
        super().setUp()
        self.handler = make_handler(self.app)
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), self.handler)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever,
                                       daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        super().tearDown()

    def raw_exchange(self, request: bytes, timeout=5) -> bytes:
        with socket.create_connection(("127.0.0.1", self.port),
                                      timeout=timeout) as sock:
            sock.sendall(request)
            chunks = []
            while True:
                chunk = sock.recv(65536)
                if not chunk:
                    break
                chunks.append(chunk)
                if b"\r\n\r\n" in b"".join(chunks):
                    head, _, body = b"".join(chunks).partition(b"\r\n\r\n")
                    for line in head.split(b"\r\n"):
                        if line.lower().startswith(b"content-length:"):
                            if len(body) >= int(line.split(b":")[1]):
                                return b"".join(chunks)
            return b"".join(chunks)

    def test_oversized_body_rejected_before_it_is_sent(self):
        # Declare a huge body, send only the headers (+2 bytes). If the
        # handler read the body first it would block waiting for the
        # rest; a 413 arriving now proves it never read it.
        request = (
            "POST /v1/notes HTTP/1.1\r\nHost: 127.0.0.1\r\n"
            f"Authorization: Bearer {TOKEN_A}\r\n"
            "Content-Type: application/json\r\n"
            f"Content-Length: {MAX_BODY_BYTES + 100000}\r\n\r\n{{}}"
        ).encode()
        response = self.raw_exchange(request, timeout=5)
        self.assertTrue(response.startswith(b"HTTP/1.1 413"), response)
        self.assertIn(b"connection: close", response.lower())
        # The framing rejection is counted in metrics too.
        _, metrics = call(self.app, "GET", "/v1/metrics")
        self.assertEqual(
            metrics["by_route_status"]["POST /v1/notes"], {"413": 1})

    def test_invalid_negative_and_chunked_framing_rejected(self):
        cases = (
            (b"Content-Length: abc\r\n", b"HTTP/1.1 400"),
            (b"Content-Length: -5\r\n", b"HTTP/1.1 400"),
            (b"Transfer-Encoding: chunked\r\n", b"HTTP/1.1 411"),
        )
        for framing, expected in cases:
            request = (b"POST /v1/notes HTTP/1.1\r\nHost: 127.0.0.1\r\n"
                       + framing + b"\r\n")
            response = self.raw_exchange(request)
            self.assertTrue(response.startswith(expected),
                            (framing, response))

    def test_expect_100_oversized_refused_without_inviting_body(self):
        request = (
            "POST /v1/notes HTTP/1.1\r\nHost: 127.0.0.1\r\n"
            f"Authorization: Bearer {TOKEN_A}\r\n"
            "Expect: 100-continue\r\n"
            f"Content-Length: {MAX_BODY_BYTES + 1}\r\n\r\n"
        ).encode()
        response = self.raw_exchange(request)
        self.assertTrue(response.startswith(b"HTTP/1.1 413"), response)
        self.assertNotIn(b"100 Continue", response)

    def test_socket_timeout_drops_stalled_client(self):
        self.assertGreater(self.handler.timeout, 0)
        self.handler.timeout = 0.2  # shrink for the test only
        try:
            with socket.create_connection(("127.0.0.1", self.port),
                                          timeout=5) as sock:
                sock.sendall(b"GET /health HTTP/1.1\r\nHost: x\r\n")
                # Never finish the headers: server must time out and
                # close rather than hold the connection open.
                self.assertEqual(sock.recv(4096), b"")
        finally:
            self.handler.timeout = 10

    def test_handler_logs_structured_redacted_line(self):
        captured = io.StringIO()
        with contextlib.redirect_stderr(captured):
            conn = http.client.HTTPConnection("127.0.0.1", self.port,
                                              timeout=5)
            conn.request(
                "POST", "/v1/notes",
                body=json.dumps({"title": "t", "body": "SECRET-BODY"}),
                headers={"Authorization": f"Bearer {TOKEN_A}",
                         "Content-Type": "application/json"})
            resp = conn.getresponse()
            self.assertEqual(resp.status, 201)
            resp.read()
            conn.close()
        output = captured.getvalue()
        self.assertNotIn(TOKEN_A, output)
        self.assertNotIn("SECRET-BODY", output)
        self.assertNotIn("Authorization", output)
        (line,) = [ln for ln in output.splitlines() if ln.strip()]
        record = json.loads(line)
        self.assertEqual(record["event"], "http_request")
        self.assertEqual(record["route"], "/v1/notes")
        self.assertEqual(record["status"], 201)


class ConsentAliasTests(Audit3Case):
    def test_consents_accept_subject_and_consent_subject(self):
        status, consent = call(
            self.app, "POST", "/v1/consents",
            payload={"consent_subject": "alias-person",
                     "scopes": ["meeting", "notes"]})
        self.assertEqual(status, 201, consent)
        self.assertEqual(consent["subject"], "alias-person")
        self.assertEqual(consent["consent_subject"], "alias-person")
        self.assertEqual(consent["consent_id"], consent["id"])
        # Minimal {subject} / {consent_subject}: scopes default to the
        # full meeting+notes grant.
        for payload in ({"subject": "minimal-1"},
                        {"consent_subject": "minimal-2"},
                        {"subject": "both", "consent_subject": "both"}):
            status, consent = call(self.app, "POST", "/v1/consents",
                                   payload=payload)
            self.assertEqual(status, 201, consent)
            self.assertEqual(consent["scopes"], ["meeting", "notes"])
        # Disagreeing aliases are rejected, not silently merged.
        status, _ = call(
            self.app, "POST", "/v1/consents",
            payload={"subject": "one", "consent_subject": "two",
                     "scopes": ["meeting", "notes"]})
        self.assertEqual(status, 400)

    def test_session_accepts_and_validates_consent_id(self):
        consent = grant_consent(self.app, subject="by-id")
        # consent_id alone identifies the grant and subject.
        status, body = call(self.app, "POST", "/v1/sessions",
                            payload={"consent_id": consent["id"]})
        self.assertEqual(status, 201, body)
        self.assertEqual(body["consent_id"], consent["id"])
        self.assertEqual(body["consent_subject"], "by-id")
        # consent_id + matching subject also works.
        status, body = call(
            self.app, "POST", "/v1/sessions",
            payload={"consent_id": consent["consent_id"],
                     "consent_subject": "by-id"})
        self.assertEqual(status, 201, body)
        record = self.get_session(body["session_id"])
        self.assertEqual(record["consent_id"], consent["id"])
        # Mismatched subject, unknown/malformed id: 403, no fallback to
        # another grant even when the named subject has one.
        grant_consent(self.app, subject="other-person")
        for payload in (
                {"consent_id": consent["id"],
                 "consent_subject": "other-person"},
                {"consent_id": "0" * 32, "consent_subject": "by-id"},
                {"consent_id": "not-an-id"},
                {"consent_id": 42},
                {"consent_id": None, "consent_subject": "nobody"}):
            # consent_id None counts as omitted; subject alone decides.
            expected = 403
            status, _ = call(self.app, "POST", "/v1/sessions",
                             payload=payload)
            self.assertEqual(status, expected, payload)

    def test_session_consent_id_rejects_inactive_or_foreign(self):
        partial = call(self.app, "POST", "/v1/consents",
                       payload={"subject": "partial",
                                "scopes": ["meeting"]})[1]
        expired = grant_consent(self.app, subject="expired",
                                expires_at=iso_in(days=-1))
        revoked = grant_consent(self.app, subject="revoked")
        call(self.app, "DELETE", f"/v1/consents/{revoked['id']}")
        foreign = grant_consent(self.app, subject="foreign",
                                token=TOKEN_B)
        for consent in (partial, expired, revoked, foreign):
            status, _ = call(self.app, "POST", "/v1/sessions",
                             payload={"consent_id": consent["id"]})
            self.assertEqual(status, 403, consent)


class CorsConfigTests(unittest.TestCase):
    def test_defaults_and_env_parsing(self):
        self.assertEqual(DEFAULT_CORS_ORIGINS,
                         ("http://localhost:4173",
                          "http://127.0.0.1:4173"))
        self.assertEqual(BackendConfig.from_env({}).cors_origins,
                         DEFAULT_CORS_ORIGINS)
        cfg = BackendConfig.from_env({
            "BACKEND_CORS_ORIGINS":
                " https://studio.example.com/ , http://localhost:5173 "})
        self.assertEqual(cfg.cors_origins,
                         ("https://studio.example.com",
                          "http://localhost:5173"))
        # Set-but-empty disables CORS; unset keeps defaults.
        self.assertEqual(BackendConfig.from_env(
            {"BACKEND_CORS_ORIGINS": ""}).cors_origins, ())
        self.assertEqual(parse_cors_origins(""), ())
        self.assertEqual(normalize_origin("HTTP://LOCALHOST:80"),
                         "http://localhost")
        self.assertIsNone(normalize_origin("https://x.example/path"))
        self.assertIsNone(normalize_origin("*"))

    def test_invalid_origins_fail_loud(self):
        for raw in ("*", "null", "localhost:4173",
                    "https://x.example/path", "ftp://x.example",
                    "https://user@x.example", "https://x.example:bad"):
            with self.assertRaises(ConfigError, msg=raw):
                BackendConfig.from_env({"BACKEND_CORS_ORIGINS": raw})
            with self.assertRaises(ConfigError, msg=raw):
                BackendConfig(cors_origins=(raw,))


class CorsHttpTests(Audit3Case):
    """Real loopback HTTP: preflight + actual-response CORS headers."""

    def setUp(self):
        super().setUp()
        self.server = ThreadingHTTPServer(
            ("127.0.0.1", 0), make_handler(self.app))
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever,
                                       daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        super().tearDown()

    def request(self, method, path, headers=None, body=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port,
                                          timeout=5)
        conn.request(method, path, body=body, headers=headers or {})
        resp = conn.getresponse()
        data = resp.read()
        result = (resp.status,
                  {k.lower(): v for k, v in resp.getheaders()}, data)
        conn.close()
        return result

    def preflight(self, origin, method="POST",
                  request_headers="authorization, content-type"):
        headers = {"Origin": origin,
                   "Access-Control-Request-Method": method}
        if request_headers is not None:
            headers["Access-Control-Request-Headers"] = request_headers
        return self.request("OPTIONS", "/v1/sessions", headers=headers)

    def test_preflight_allowed_default_origins_no_auth_needed(self):
        for origin in DEFAULT_CORS_ORIGINS:
            status, headers, body = self.preflight(origin)
            self.assertEqual(status, 204, (origin, headers))
            self.assertEqual(body, b"")
            self.assertEqual(headers["access-control-allow-origin"],
                             origin)
            self.assertEqual(headers["access-control-allow-headers"],
                             "Authorization, Content-Type")
            self.assertEqual(headers["access-control-allow-methods"],
                             "GET, POST, PUT, PATCH, DELETE, OPTIONS")
            self.assertEqual(headers["vary"], "Origin")
            self.assertNotIn("access-control-allow-credentials", headers)

    def test_preflight_rejected_origin_method_or_headers(self):
        cases = (
            ("https://evil.example", "POST",
             "authorization, content-type"),
            ("http://localhost:9999", "POST", "authorization"),
            (DEFAULT_CORS_ORIGINS[0], "TRACE", "authorization"),
            (DEFAULT_CORS_ORIGINS[0], "POST", "x-custom-header"),
        )
        for origin, method, request_headers in cases:
            status, headers, _ = self.preflight(
                origin, method=method, request_headers=request_headers)
            self.assertEqual(status, 403, (origin, method, headers))
            self.assertNotIn("access-control-allow-origin", headers)
            self.assertEqual(headers["vary"], "Origin")

    def test_actual_response_cors_only_for_listed_origin(self):
        auth = {"Authorization": f"Bearer {TOKEN_A}"}
        status, headers, _ = self.request(
            "GET", "/v1/notes",
            headers={**auth, "Origin": DEFAULT_CORS_ORIGINS[0]})
        self.assertEqual(status, 200)
        self.assertEqual(headers["access-control-allow-origin"],
                         DEFAULT_CORS_ORIGINS[0])
        self.assertEqual(headers["vary"], "Origin")
        # Unlisted origin: request still served (browser blocks reading
        # it), but no allow-origin header is emitted.
        status, headers, _ = self.request(
            "GET", "/v1/notes",
            headers={**auth, "Origin": "https://evil.example"})
        self.assertEqual(status, 200)
        self.assertNotIn("access-control-allow-origin", headers)
        self.assertEqual(headers["vary"], "Origin")
        # Errors carry CORS too, so the studio can read the 401.
        status, headers, _ = self.request(
            "GET", "/v1/notes",
            headers={"Origin": DEFAULT_CORS_ORIGINS[1]})
        self.assertEqual(status, 401)
        self.assertEqual(headers["access-control-allow-origin"],
                         DEFAULT_CORS_ORIGINS[1])
        # No Origin at all: no allow-origin, Vary still set.
        status, headers, _ = self.request("GET", "/health")
        self.assertEqual(status, 200)
        self.assertNotIn("access-control-allow-origin", headers)
        self.assertEqual(headers["vary"], "Origin")

    def test_custom_origins_replace_defaults(self):
        app = make_app(self.tmp_path / "custom",
                       cors_origins=("https://studio.example.com",))
        server = ThreadingHTTPServer(("127.0.0.1", 0),
                                     make_handler(app))
        thread = threading.Thread(target=server.serve_forever,
                                  daemon=True)
        thread.start()
        try:
            port = server.server_address[1]

            def preflight(origin):
                conn = http.client.HTTPConnection("127.0.0.1", port,
                                                  timeout=5)
                conn.request("OPTIONS", "/v1/notes", headers={
                    "Origin": origin,
                    "Access-Control-Request-Method": "GET"})
                resp = conn.getresponse()
                resp.read()
                result = (resp.status,
                          resp.getheader("Access-Control-Allow-Origin"))
                conn.close()
                return result

            self.assertEqual(
                preflight("https://studio.example.com"),
                (204, "https://studio.example.com"))
            self.assertEqual(preflight(DEFAULT_CORS_ORIGINS[0]),
                             (403, None))
        finally:
            server.shutdown()
            server.server_close()


if __name__ == "__main__":
    unittest.main(verbosity=2)
