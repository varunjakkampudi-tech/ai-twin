"""Coverage-boost tests (CI ratchet): Redis RESP client against a fake
loopback server, cache fallback paths, Postgres adapter with a fake
psycopg connection, and SaaS helper edge cases. No network beyond
loopback, no real Redis/Postgres, no secrets."""
import json
import socket
import sys
import threading
import types
import unittest
from unittest import mock

from backend import saas_helpers
from backend.cache import Cache, _RespClient
from backend.postgres import PostgresConnection, _Cursor, _Row, translate


class FakeRedis(threading.Thread):
    """Minimal RESP server: enough commands for _RespClient."""

    def __init__(self):
        super().__init__(daemon=True)
        self.store = {}
        self.counters = {}
        self.commands = []
        self.sock = socket.socket()
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(1)
        self.port = self.sock.getsockname()[1]

    def run(self):
        while True:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            threading.Thread(target=self.handle, args=(conn,),
                             daemon=True).start()

    def handle(self, conn):
        buf = b""
        with conn:
            while True:
                while b"\r\n" not in buf:
                    chunk = conn.recv(4096)
                    if not chunk:
                        return
                    buf += chunk
                line, buf = buf.split(b"\r\n", 1)
                if not line.startswith(b"*"):
                    continue
                args = []
                for _ in range(int(line[1:])):
                    while b"\r\n" not in buf:
                        buf += conn.recv(4096)
                    header, buf = buf.split(b"\r\n", 1)
                    size = int(header[1:])
                    while len(buf) < size + 2:
                        buf += conn.recv(4096)
                    args.append(buf[:size].decode())
                    buf = buf[size + 2:]
                self.commands.append(args)
                conn.sendall(self.reply(args))

    def reply(self, args):
        cmd = args[0].upper()
        if cmd in ("PING", "AUTH", "SELECT", "EXPIRE"):
            return b"+OK\r\n" if cmd != "EXPIRE" else b":1\r\n"
        if cmd == "SETEX":
            self.store[args[1]] = args[3]
            return b"+OK\r\n"
        if cmd == "GET":
            value = self.store.get(args[1])
            if value is None:
                return b"$-1\r\n"
            data = value.encode()
            return b"$%d\r\n%s\r\n" % (len(data), data)
        if cmd == "DEL":
            return b":%d\r\n" % (1 if self.store.pop(args[1], None) else 0)
        if cmd == "INCR":
            self.counters[args[1]] = self.counters.get(args[1], 0) + 1
            return b":%d\r\n" % self.counters[args[1]]
        if cmd == "BOOM":
            return b"-ERR unknown command\r\n"
        if cmd == "LIST":
            return b"*2\r\n$1\r\na\r\n:7\r\n"
        return b"-ERR unhandled\r\n"

    def close(self):
        self.sock.close()


class RedisCacheTests(unittest.TestCase):
    def setUp(self):
        self.server = FakeRedis()
        self.server.start()
        url = f"redis://user:pass@127.0.0.1:{self.server.port}/2"
        self.cache = Cache(url)

    def tearDown(self):
        self.server.close()

    def test_redis_round_trip_and_counter(self):
        self.assertEqual(self.cache.backend, "redis")
        self.cache.set("ns", "k1", {"ok": True}, 60)
        self.assertEqual(self.cache.get("ns", "k1"), {"ok": True})
        self.assertIsNone(self.cache.get("ns", "missing"))
        self.assertEqual(self.cache.incr_window("ns", "hits", 60), 1)
        self.assertEqual(self.cache.incr_window("ns", "hits", 60), 2)
        self.cache.delete("ns", "k1")
        self.assertIsNone(self.cache.get("ns", "k1"))
        stats = self.cache.stats()
        self.assertEqual(stats["backend"], "redis")
        self.assertIn("max_entries", stats)
        # AUTH (with user) and SELECT ran on connect; keys are hashed.
        sent = [c[0] for c in self.server.commands]
        self.assertIn("AUTH", sent)
        self.assertIn("SELECT", sent)
        self.assertNotIn("k1", str(self.server.store.keys()))

    def test_resp_error_and_array_replies(self):
        client = self.cache._redis
        with self.assertRaises(ConnectionError):
            client._call("BOOM")
        self.assertEqual(client._call("LIST"), ["a", 7])

    def test_from_env(self):
        self.assertEqual(Cache.from_env({}).backend, "memory")
        self.assertEqual(
            Cache.from_env({"REDIS_URL": "  "}).backend, "memory")


class FailingClient:
    def get(self, key):
        raise ConnectionError("down")

    def setex(self, key, ttl, value):
        raise ConnectionError("down")

    def delete(self, key):
        raise ConnectionError("down")

    def pipeline(self):
        raise ConnectionError("down")


class CacheFallbackTests(unittest.TestCase):
    def test_redis_failure_falls_back_to_memory(self):
        cache = Cache(client=FailingClient())
        self.assertEqual(cache.backend, "redis")
        cache.set("ns", "k", [1, 2], 60)  # setex fails -> memory
        self.assertEqual(cache.backend, "memory")
        self.assertEqual(cache.get("ns", "k"), [1, 2])
        cache.delete("ns", "k")
        self.assertIsNone(cache.get("ns", "k"))

    def test_get_and_incr_failure_fall_back(self):
        cache = Cache(client=FailingClient())
        self.assertIsNone(cache.get("ns", "k"))
        self.assertEqual(cache.backend, "memory")
        cache = Cache(client=FailingClient())
        self.assertIsNone(cache.incr_window("ns", "k", 60))
        self.assertEqual(cache.backend, "memory")
        cache = Cache(client=FailingClient())
        cache.delete("ns", "k")
        self.assertEqual(cache.backend, "memory")

    def test_bad_redis_url_rejected(self):
        with self.assertRaises(ValueError):
            _RespClient("http://127.0.0.1:6379/0")
        with self.assertRaises(ValueError):
            _RespClient("redis:///0")


class PostgresTests(unittest.TestCase):
    def test_translate(self):
        self.assertEqual(translate("PRAGMA journal_mode"),
                         "SELECT 1 WHERE false")
        self.assertEqual(translate("BEGIN IMMEDIATE"), "BEGIN")
        self.assertIn("ON CONFLICT DO NOTHING", translate(
            "INSERT INTO schema_migrations VALUES(?)"))
        self.assertEqual(
            translate("CREATE TABLE t (x REAL)"),
            "CREATE TABLE t (x DOUBLE PRECISION)")

    def test_cursor_row(self):
        class Cur:
            rowcount = 3

            def fetchone(self):
                return {"id": 1}

            def fetchall(self):
                return [{"id": 1}, {"id": 2}]

        cursor = _Cursor(Cur())
        self.assertEqual(cursor.rowcount, 3)
        row = cursor.fetchone()
        self.assertIsInstance(row, _Row)
        self.assertEqual(row["id"], 1)
        self.assertEqual(sorted(row.keys()), ["id"])
        self.assertEqual([r["id"] for r in cursor], [1, 2])

        class Empty:
            rowcount = 0

            def fetchone(self):
                return None

            def fetchall(self):
                return []

        self.assertIsNone(_Cursor(Empty()).fetchone())

    def test_bad_url_fail_closed(self):
        with self.assertRaises(RuntimeError):
            PostgresConnection("sqlite:///tmp/x.db")

    def test_connection_with_fake_psycopg(self):
        executed = []

        class FakeCursor:
            rowcount = 1

            def execute(self, sql, args=()):
                executed.append((sql, args))

            def fetchone(self):
                return {"c": 1}

            def fetchall(self):
                return []

        class FakeConn:
            def __init__(self):
                self.committed = self.rolled = self.closed = False

            def cursor(self):
                return FakeCursor()

            def commit(self):
                self.committed = True

            def rollback(self):
                self.rolled = True

            def close(self):
                self.closed = True

        fake_conn = FakeConn()
        fake_psycopg = types.ModuleType("psycopg")
        fake_rows = types.ModuleType("psycopg.rows")
        fake_rows.dict_row = object()
        fake_psycopg.rows = fake_rows
        fake_psycopg.connect = lambda url, **kw: fake_conn
        with mock.patch.dict(sys.modules, {"psycopg": fake_psycopg,
                                           "psycopg.rows": fake_rows}):
            conn = PostgresConnection("postgresql://u@127.0.0.1/db")
        self.assertEqual(conn.execute(
            "SELECT * FROM t WHERE id=?", (7,)).fetchone()["c"], 1)
        conn.executescript("CREATE TABLE a (x REAL); ; INSERT INTO a "
                           "VALUES(?)")
        self.assertIn("DOUBLE PRECISION", executed[1][0])
        conn.commit()
        conn.rollback()
        conn.close()
        self.assertTrue(fake_conn.committed and fake_conn.rolled
                        and fake_conn.closed)

    def test_missing_driver_fail_closed(self):
        with mock.patch.dict(sys.modules, {"psycopg": None}):
            with self.assertRaises(RuntimeError):
                PostgresConnection("postgres://u@127.0.0.1/db")


class SaasHelpersTests(unittest.TestCase):
    def test_safe_https_url(self):
        self.assertEqual(
            saas_helpers._safe_https_url("https://example.com/ok"),
            "https://example.com/ok")
        for bad in ("http://example.com", "https://user:pw@example.com",
                    "https://127.0.0.1/x", "https://example.com/#frag",
                    "", None, 42, "https://example.com/" + "x" * 600):
            self.assertEqual(saas_helpers._safe_https_url(bad), "", bad)

    def test_no_redirect_handler(self):
        handler = saas_helpers._NoRedirect()
        self.assertIsNone(handler.redirect_request(
            None, None, 302, "Found", {}, "https://evil.example"))

    def test_outbound_allowlist(self):
        self.assertEqual(
            saas_helpers._assert_outbound_url(
                "https://api.stripe.com/v1/x"),
            "https://api.stripe.com/v1/x")
        for bad in ("http://api.stripe.com", "https://evil.example",
                    "https://api.stripe.com@evil.example", ""):
            with self.assertRaises(ValueError):
                saas_helpers._assert_outbound_url(bad)

    def test_urlopen_no_redirect_uses_opener(self):
        request = types.SimpleNamespace(
            full_url="https://api.razorpay.com/v1/orders")
        opener = mock.Mock()
        opener.open.return_value = "response"
        with mock.patch.object(saas_helpers.urllib.request,
                               "build_opener", return_value=opener):
            self.assertEqual(
                saas_helpers._urlopen_no_redirect(request, 5), "response")
        opener.open.assert_called_once_with(request, timeout=5)

    def test_nested_secret(self):
        self.assertTrue(saas_helpers._nested_secret(
            {"a": [{"token": "x"}]}))
        self.assertTrue(saas_helpers._nested_secret(
            ("ok", "Bearer abcdefgh")))
        self.assertTrue(saas_helpers._nested_secret("api_key=abcdef"))
        self.assertFalse(saas_helpers._nested_secret(
            {"a": ["plain", 3, None]}))
        deep = current = {}
        for _ in range(12):
            current["a"] = {}
            current = current["a"]
        self.assertTrue(saas_helpers._nested_secret(deep))

    def test_bounded_int_and_gst(self):
        self.assertEqual(saas_helpers._bounded_int(True, 5, 1, 10), 5)
        self.assertEqual(saas_helpers._bounded_int("nope", 5, 1, 10), 5)
        self.assertEqual(saas_helpers._bounded_int(99, 5, 1, 10), 10)
        breakdown = saas_helpers.gst_breakdown("starter")
        self.assertEqual(breakdown["amount_paise"],
                         int(round(breakdown["amount_inr"] * 100)))
        self.assertEqual(json.loads(json.dumps(breakdown)), breakdown)


if __name__ == "__main__":
    unittest.main()
