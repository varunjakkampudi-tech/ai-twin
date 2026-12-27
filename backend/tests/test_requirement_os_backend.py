"""Backend Requirement OS endpoints: memory search, brief, pre-brief."""
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from backend.app import BackendApp, BackendConfig

TOKEN = "test-token-owner-a-0123456789"
KEY = bytes(range(32))
AUTH = {"Authorization": f"Bearer {TOKEN}"}


class RequirementOSBackendTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        cfg = BackendConfig(tokens={TOKEN: "owner-a"},
                            data_dir=Path(self.tmp.name), encryption_key=KEY)
        self.app = BackendApp(cfg)

    def tearDown(self):
        self.tmp.cleanup()

    def call(self, method, path, payload=None):
        body = json.dumps(payload).encode() if payload is not None else b""
        return self.app.handle(method, path, AUTH, body)

    def test_memory_search_over_encrypted_notes(self):
        status, _ = self.call("POST", "/v1/notes", {
            "title": "Booking website",
            "body": "Clinic needs online booking within 3 weeks"})
        self.assertEqual(status, 201)
        status, payload = self.call("POST", "/v1/memory/search",
                                    {"query": "booking"})
        self.assertEqual(status, 200)
        self.assertTrue(payload["results"])
        self.assertIn("booking", payload["results"][0]["snippet"].lower())

    def test_brief_endpoint(self):
        status, payload = self.call("POST", "/v1/brief", {
            "client": "Sunrise Clinic",
            "transcript": "We need a website with booking. Budget ₹80,000. "
                          "Within 3 weeks. I am the owner. Send proposal."})
        self.assertEqual(status, 200)
        self.assertEqual(payload["brief"]["budget_amount_inr"], 80000)
        self.assertIn("Proposal outline", payload["proposal_outline"])
        self.assertTrue(payload["crm_export"]["tasks"])

    def test_prebrief_endpoint_and_bad_mode(self):
        status, payload = self.call("POST", "/v1/prebrief", {
            "invite_text": "Title: Ads call\nZoom\nAgenda: leads campaign",
            "mode": "participate"})
        self.assertEqual(status, 200)
        self.assertEqual(payload["template"], "ads")
        status, _ = self.call("POST", "/v1/prebrief", {
            "invite_text": "x", "mode": "shout"})
        self.assertEqual(status, 400)


if __name__ == "__main__":
    unittest.main()
