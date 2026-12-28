"""Best-effort cache: Redis when configured, bounded in-memory otherwise.

Security rules: keys are SHA-256 hashed (tenant ids / subjects never
appear in Redis), values are JSON only, TTL is mandatory, and callers
must only cache non-secret data. Redis failure never breaks a request:
it falls back to the in-process LRU (fail-open for cache, never for
auth/consent decisions, which are never cached).
"""
from __future__ import annotations
import copy, hashlib, json, re, os, socket, threading, time
from urllib.parse import urlparse, unquote
from collections import OrderedDict

def _key(namespace: str, key: str) -> str:
    if not re.fullmatch(r"[a-z0-9_-]+", namespace): raise ValueError("bad cache namespace")
    return "aitwin:" + namespace + ":" + hashlib.sha256(key.encode()).hexdigest()

class Cache:
    def __init__(self, redis_url: str = "", max_entries: int = 512, client=None):
        self._lock = threading.Lock(); self._mem: OrderedDict = OrderedDict()
        self._max = max(16, max_entries); self._redis = client
        self.backend = "redis" if client else "memory"
        if redis_url and client is None:
            try:
                self._redis = _RespClient(redis_url); self._redis.ping(); self.backend = "redis"
            except Exception:
                self._redis = None; self.backend = "memory"
    @classmethod
    def from_env(cls, env=None):
        env = os.environ if env is None else env
        return cls((env.get("REDIS_URL") or "").strip())
    def get(self, namespace, key):
        k = _key(namespace, key)
        if self._redis:
            try:
                raw = self._redis.get(k)
                return json.loads(raw) if raw else None
            except Exception:
                self._redis = None; self.backend = "memory"
        with self._lock:
            item = self._mem.get(k)
            if not item: return None
            value, expires = item
            if expires <= time.monotonic():
                del self._mem[k]; return None
            self._mem.move_to_end(k); return copy.deepcopy(value)
    def set(self, namespace, key, value, ttl_seconds: int):
        if ttl_seconds <= 0: raise ValueError("cache TTL must be positive")
        k = _key(namespace, key)
        if self._redis:
            try:
                self._redis.setex(k, ttl_seconds, json.dumps(value, separators=(",", ":"))); return
            except Exception:
                self._redis = None; self.backend = "memory"
        with self._lock:
            self._mem[k] = (copy.deepcopy(value), time.monotonic() + ttl_seconds)
            self._mem.move_to_end(k)
            while len(self._mem) > self._max: self._mem.popitem(last=False)
    def delete(self, namespace, key):
        k = _key(namespace, key)
        if self._redis:
            try: self._redis.delete(k)
            except Exception: self._redis = None; self.backend = "memory"
        with self._lock: self._mem.pop(k, None)
    def incr_window(self, namespace, key, ttl_seconds: int) -> int | None:
        """Atomic fixed-window counter (distributed rate limit). None=unavailable."""
        if not self._redis: return None
        k = _key(namespace, key)
        try:
            pipe = self._redis.pipeline(); pipe.incr(k); pipe.expire(k, ttl_seconds, nx=True)
            return int(pipe.execute()[0])
        except Exception:
            self._redis = None; self.backend = "memory"; return None
    def stats(self):
        with self._lock: return {"backend": self.backend, "entries": len(self._mem), "max_entries": self._max}


class _RespClient:
    """Minimal Redis RESP client (stdlib only, 1s timeouts, TLS via rediss)."""
    def __init__(self, url):
        u = urlparse(url)
        if u.scheme not in ("redis", "rediss") or not u.hostname: raise ValueError("bad REDIS_URL")
        self._host, self._port = u.hostname, u.port or 6379
        self._password = unquote(u.password) if u.password else ""
        self._user = unquote(u.username) if u.username else ""
        self._db = int((u.path or "/0").strip("/") or 0)
        self._tls = u.scheme == "rediss"; self._lock = threading.Lock(); self._sock = None; self._buf = b""
    def _connect(self):
        sock = socket.create_connection((self._host, self._port), timeout=1)
        if self._tls:
            import ssl; sock = ssl.create_default_context().wrap_socket(sock, server_hostname=self._host)
        sock.settimeout(1); self._sock, self._buf = sock, b""
        if self._password:
            args = ["AUTH"] + ([self._user] if self._user else []) + [self._password]
            self._cmd(*args)
        if self._db: self._cmd("SELECT", str(self._db))
    def _readline(self):
        while b"\r\n" not in self._buf:
            chunk = self._sock.recv(4096)
            if not chunk: raise ConnectionError("redis closed")
            self._buf += chunk
        line, self._buf = self._buf.split(b"\r\n", 1); return line
    def _read(self):
        line = self._readline(); kind, rest = line[:1], line[1:]
        if kind == b"+": return rest.decode()
        if kind == b":": return int(rest)
        if kind == b"-": raise ConnectionError(rest.decode())
        if kind == b"$":
            n = int(rest)
            if n < 0: return None
            while len(self._buf) < n + 2:
                chunk = self._sock.recv(4096)
                if not chunk: raise ConnectionError("redis closed")
                self._buf += chunk
            data, self._buf = self._buf[:n], self._buf[n+2:]; return data.decode()
        if kind == b"*": return [self._read() for _ in range(int(rest))]
        raise ConnectionError("bad redis reply")
    def _cmd(self, *args):
        if self._sock is None: self._connect()
        parts = [f"*{len(args)}\r\n".encode()]
        for a in args:
            b = str(a).encode(); parts.append(f"${len(b)}\r\n".encode() + b + b"\r\n")
        self._sock.sendall(b"".join(parts)); return self._read()
    def _call(self, *args):
        with self._lock:
            try: return self._cmd(*args)
            except Exception:
                self._sock = None; raise
    def ping(self): return self._call("PING")
    def get(self, k): return self._call("GET", k)
    def setex(self, k, ttl, v): return self._call("SETEX", k, ttl, v)
    def delete(self, k): return self._call("DELETE", k) if False else self._call("DEL", k)
    def pipeline(self): return _Pipe(self)
class _Pipe:
    def __init__(self, client): self.c, self.ops = client, []
    def incr(self, k): self.ops.append(("INCR", k)); return self
    def expire(self, k, ttl, nx=False): self.ops.append(("EXPIRE", k, ttl) + (("NX",) if nx else ())); return self
    def execute(self): return [self.c._call(*op) for op in self.ops]
