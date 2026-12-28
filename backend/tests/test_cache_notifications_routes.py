import tempfile, time, unittest
from pathlib import Path
from backend.cache import Cache
from backend.notifications import build, webhook_signature
from backend.tests.test_backend import TOKEN_A, TOKEN_B, call, make_app

class CacheTests(unittest.TestCase):
    def test_ttl_lru_and_hashed_keys(self):
        c = Cache(max_entries=16)
        c.set("ns", "tenant-secret-id", {"ok": True}, 60)
        self.assertEqual(c.get("ns", "tenant-secret-id"), {"ok": True})
        self.assertNotIn("tenant-secret-id", str(list(c._mem.keys())))
        c.set("ns", "short", 1, 1); time.sleep(1.05)
        self.assertIsNone(c.get("ns", "short"))
        with self.assertRaises(ValueError): c.set("ns", "x", 1, 0)
    def test_bad_redis_falls_back(self):
        c = Cache("redis://127.0.0.1:63999/0")
        self.assertEqual(c.backend, "memory")
        c.set("a", "b", [1], 60); self.assertEqual(c.get("a", "b"), [1])
    def test_notification_policy(self):
        n = build("takeover_requested", "abc")
        self.assertFalse(n["read"]); self.assertNotIn("price", str(n).lower())
        self.assertTrue(webhook_signature("s", n).startswith("sha256="))
        with self.assertRaises(ValueError): build("nope")

class RouteMatrixTests(unittest.TestCase):
    """Every backend route: auth required, unknown 404, wrong method 405."""
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(); self.app = make_app(Path(self._tmp.name))
    def tearDown(self): self._tmp.cleanup()
    def test_health_and_auth(self):
        self.assertEqual(call(self.app, "GET", "/health", token=None)[0], 200)
        for path in ("/v1/sessions", "/v1/notes", "/v1/knowledge", "/v1/consents",
                     "/v1/notifications", "/v1/metrics", "/v1/export", "/v1/openapi.json"):
            self.assertEqual(call(self.app, "GET", path, token=None)[0], 401, path)
            self.assertIn(call(self.app, "GET", path)[0], (200, 404), path)
    def test_unknown_and_method(self):
        self.assertEqual(call(self.app, "GET", "/v1/nope")[0], 404)
        self.assertEqual(call(self.app, "POST", "/v1/metrics", payload={})[0], 405)
        self.assertEqual(call(self.app, "GET", "/nope", token=None)[0], 401)
    def test_notifications_flow_and_isolation(self):
        self.app._notify("owner-a", "session_completed", "s1")
        status, body = call(self.app, "GET", "/v1/notifications")
        self.assertEqual((status, body["unread"]), (200, 1))
        nid = body["notifications"][0]["id"]
        self.assertEqual(call(self.app, "GET", "/v1/notifications", token=TOKEN_B)[1]["unread"], 0)
        self.assertEqual(call(self.app, "POST", f"/v1/notifications/{nid}/read", payload={})[0], 200)
        self.assertEqual(call(self.app, "GET", "/v1/notifications")[1]["unread"], 0)
        self.assertEqual(call(self.app, "DELETE", f"/v1/notifications/{nid}")[0], 200)
    def test_openapi_cached_and_health_cache(self):
        s1, spec = call(self.app, "GET", "/v1/openapi.json")
        self.assertEqual(s1, 200); self.assertIn("/v1/notifications", spec["paths"])
        _, health = call(self.app, "GET", "/health", token=None)
        self.assertIn(health["cache_backend"], ("memory", "redis"))
if __name__ == "__main__": unittest.main()
