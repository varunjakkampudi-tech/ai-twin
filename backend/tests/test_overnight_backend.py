"""Overnight audit (workstream A) backend hardening tests. Offline."""
import base64
import http.client
import json
import sys
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from backend.app import (BackendApp, BackendConfig, ConfigError,  # noqa: E402
                         make_handler, route_template)

TOKEN = "test-token-owner-a-0123456789"
KEY = bytes(range(32))


def make_app(tmp):
    config = BackendConfig(
        tokens={TOKEN: "owner-a"}, encryption_key=KEY,
        data_dir=Path(tmp), livekit_url="wss://example.livekit.cloud",
        livekit_api_key="key", livekit_api_secret="secret")
    return BackendApp(config, token_minter=lambda **kw: "jwt-token")


def call(app, method, path, payload=None):
    body = json.dumps(payload).encode() if payload is not None else b""
    return app.handle(method, path, {"authorization": f"Bearer {TOKEN}"}, body)


class OvernightBackendTests(unittest.TestCase):
    def setUp(self):
        import tempfile
        self._tmp = tempfile.TemporaryDirectory()
        self.app = make_app(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def test_config_repr_hides_secrets(self):
        text = repr(self.app.config)
        self.assertNotIn(TOKEN, text)
        self.assertNotIn("secret", text)

    def test_route_templates_cover_new_resources(self):
        self.assertEqual(route_template("/v1/memory/search"),
                         "/v1/memory/search")
        self.assertEqual(route_template("/v1/brief"), "/v1/brief")
        self.assertEqual(route_template("/v1/meeting-link"),
                         "/v1/meeting-link")

    def test_env_int_errors_are_config_errors(self):
        with self.assertRaises(ConfigError):
            BackendConfig.from_env({"BACKEND_TOKEN_TTL_SECONDS": "soon"})

    def test_direct_config_clamps_ttl(self):
        config = BackendConfig(token_ttl_seconds=999_999)
        self.assertLessEqual(config.token_ttl_seconds, 3600)

    def test_session_display_name_validation(self):
        status, consent = call(self.app, "POST", "/v1/consents",
                               {"subject": "client@example.com"})
        self.assertEqual(status, 201, consent)
        status, payload = call(
            self.app, "POST", "/v1/sessions",
            {"consent_subject": "client@example.com",
             "display_name": {"not": "a string"}})
        self.assertEqual(status, 400, payload)
        status, payload = call(
            self.app, "POST", "/v1/sessions",
            {"consent_subject": "client@example.com",
             "display_name": "Bad\nName"})
        self.assertEqual(status, 400, payload)

    def test_retention_bool_rejected(self):
        status, _payload = call(self.app, "POST", "/v1/retention/cleanup",
                                {"retention_days": True})
        self.assertEqual(status, 400)

    def test_security_headers_and_server_version(self):
        server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(self.app))
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            conn = http.client.HTTPConnection(
                "127.0.0.1", server.server_address[1], timeout=5)
            conn.request("GET", "/health")
            response = conn.getresponse()
            response.read()
            self.assertEqual(response.status, 200)
            self.assertEqual(response.getheader("Content-Security-Policy"),
                             "default-src 'none'")
            self.assertEqual(response.getheader("X-Frame-Options"), "DENY")
            self.assertNotIn("Python", response.getheader("Server") or "")
            conn.close()
        finally:
            server.shutdown()
            server.server_close()


if __name__ == "__main__":
    unittest.main()
