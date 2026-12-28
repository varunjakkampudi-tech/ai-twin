"""Control endpoint + note-chunk dedupe tests (offline)."""
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from backend.tests.test_backend import TOKEN_A, call, create_session, make_app  # noqa: E402


class ControlDedupeCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.app = make_app(Path(self._tmp.name))

    def tearDown(self):
        self._tmp.cleanup()

    def test_control_takeover_and_stop(self):
        status, session = create_session(self.app)
        self.assertIn(status, (200, 201), session)
        sid = session.get("id") or session.get("session_id")
        status, body = call(self.app, "POST", f"/v1/sessions/{sid}/control",
                            token=TOKEN_A, payload={"action": "emergency_stop",
                                                    "source": "studio"})
        self.assertEqual(status, 200, body)
        self.assertTrue(body["acknowledged"])
        self.assertFalse(body["agent_acknowledged"])
        self.assertEqual(body["state"], "terminated")

    def test_control_bad_action(self):
        status, session = create_session(self.app)
        sid = session.get("id") or session.get("session_id")
        status, _ = call(self.app, "POST", f"/v1/sessions/{sid}/control",
                         token=TOKEN_A, payload={"action": "explode"})
        self.assertEqual(status, 400)

    def test_note_chunk_dedupe(self):
        payload = {"title": "Notes (part 1/2)", "body": "hello",
                   "chunk_id": "abc123", "chunk_index": 1, "chunk_count": 2}
        s1, b1 = call(self.app, "POST", "/v1/notes", token=TOKEN_A,
                      payload=payload)
        s2, b2 = call(self.app, "POST", "/v1/notes", token=TOKEN_A,
                      payload=payload)
        self.assertEqual(s1, 201, b1)
        self.assertEqual(s2, 200, b2)
        self.assertEqual(b1["id"], b2["id"])
        self.assertTrue(b2["deduplicated"])


if __name__ == "__main__":
    unittest.main()
