"""AI Twin backend bridge (audit #2, items 3+10) — safe slice, not full SaaS.

Stdlib-only HTTP layer (``http.server``) plus two pinned dependencies already
present in the agent venv: ``cryptography`` (AES-256-GCM at rest) and
``livekit-api`` (server-side participant-token minting).

What this is: an authenticated, owner-scoped bridge between the studio/agent
and durable server-side storage, so session data no longer lives only in
unencrypted browser storage.

What this is NOT (see README.md): production multi-tenant SaaS. Auth is a
static bearer-token -> owner map from the environment, storage is encrypted
files on one host, and there is no OAuth, Postgres, TLS termination, or
distributed rate limiting here.

Security properties
-------------------
- Fail closed: with no bearer tokens configured every authenticated route
  returns 503; with no encryption key, nothing is written (no plaintext
  fallback); with no LiveKit keys, session creation returns 503.
- Bearer tokens compared with ``hmac.compare_digest`` against every
  configured token (no early exit on match position).
- Per-owner isolation: records live under ``sha256(owner_id)`` and every
  lookup is scoped to the caller's owner directory, so a cross-owner id is
  indistinguishable from a missing one (404, no enumeration oracle).
- AES-256-GCM encryption at rest for session, event, note and knowledge
  record bodies; AAD binds ciphertext to ``owner:kind:id`` so a record file
  copied into another owner's tree will not decrypt. Only non-sensitive
  envelope metadata (id, kind, timestamps) is plaintext.
- Files 0600 in 0700 directories, atomic write-then-rename.
- LiveKit participant tokens are minted server-side only, short TTL
  (default 10 min, capped 60), room-scoped, ``can_update_own_metadata``
  disabled, and carry an AI-disclosure flag in participant metadata.
- Request bodies capped (64 KiB), simple per-owner fixed-window rate limit
  (single-process only), ``Cache-Control: no-store``, no CORS headers
  (cross-origin browser access denied by default), no secrets or bodies in
  logs.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import re
import threading
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

MAX_BODY_BYTES = 64 * 1024
MAX_TEXT_CHARS = 20_000
DEFAULT_TOKEN_TTL_SECONDS = 600
MAX_TOKEN_TTL_SECONDS = 3600
DEFAULT_RETENTION_DAYS = 30
DISCLOSURE_TEXT = (
    "You are speaking with an AI representative, not a human. "
    "The session may be noted for follow-up."
)
_OWNER_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.\-]{0,63}$")
_ID_RE = re.compile(r"^[0-9a-f]{32}$")
_EVENT_TYPE_RE = re.compile(r"^[a-z][a-z0-9_.\-]{0,63}$")
_KINDS = ("sessions", "events", "notes", "knowledge")


class ConfigError(RuntimeError):
    pass


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat(timespec="seconds")


def load_encryption_key(raw: str) -> bytes:
    """Decode a base64 32-byte AES-256 key; raise ConfigError otherwise."""
    try:
        key = base64.b64decode((raw or "").strip(), validate=True)
    except Exception as exc:
        raise ConfigError("encryption key must be base64") from exc
    if len(key) != 32:
        raise ConfigError(f"encryption key must decode to 32 bytes, got {len(key)}")
    return key


@dataclass
class BackendConfig:
    # token -> owner_id. Empty means auth unconfigured (fail closed).
    tokens: dict = field(default_factory=dict)
    encryption_key: bytes | None = None
    data_dir: Path = Path("backend-data")
    livekit_url: str = ""
    livekit_api_key: str = ""
    livekit_api_secret: str = ""
    token_ttl_seconds: int = DEFAULT_TOKEN_TTL_SECONDS
    retention_days: int = DEFAULT_RETENTION_DAYS
    rate_limit_per_minute: int = 120

    @classmethod
    def from_env(cls, env=None) -> "BackendConfig":
        env = os.environ if env is None else env
        tokens: dict = {}
        raw_map = (env.get("BACKEND_TOKENS_JSON") or "").strip()
        if raw_map:
            try:
                parsed = json.loads(raw_map)
            except ValueError as exc:
                raise ConfigError("BACKEND_TOKENS_JSON must be a JSON object") from exc
            if not isinstance(parsed, dict) or not parsed:
                raise ConfigError("BACKEND_TOKENS_JSON must be a non-empty JSON object")
            for token, owner in parsed.items():
                if not isinstance(token, str) or len(token) < 16:
                    raise ConfigError("each backend token must be at least 16 characters")
                if not isinstance(owner, str) or not _OWNER_RE.match(owner):
                    raise ConfigError(f"invalid owner id in BACKEND_TOKENS_JSON: {owner!r}")
                tokens[token] = owner
        single = (env.get("BACKEND_API_TOKEN") or "").strip()
        if single:
            if len(single) < 16:
                raise ConfigError("BACKEND_API_TOKEN must be at least 16 characters")
            owner = (env.get("BACKEND_OWNER_ID") or "owner").strip()
            if not _OWNER_RE.match(owner):
                raise ConfigError("invalid BACKEND_OWNER_ID")
            tokens.setdefault(single, owner)

        raw_key = (env.get("BACKEND_ENCRYPTION_KEY")
                   or env.get("NOTES_ENCRYPTION_KEY") or "").strip()
        ttl = int(env.get("BACKEND_TOKEN_TTL_SECONDS") or DEFAULT_TOKEN_TTL_SECONDS)
        retention = int(env.get("BACKEND_RETENTION_DAYS") or DEFAULT_RETENTION_DAYS)
        if retention <= 0 or retention > 365:
            raise ConfigError("BACKEND_RETENTION_DAYS must be 1..365")
        return cls(
            tokens=tokens,
            encryption_key=load_encryption_key(raw_key) if raw_key else None,
            data_dir=Path(env.get("BACKEND_DATA_DIR") or "backend-data"),
            livekit_url=(env.get("LIVEKIT_URL") or "").strip(),
            livekit_api_key=(env.get("LIVEKIT_API_KEY") or "").strip(),
            livekit_api_secret=(env.get("LIVEKIT_API_SECRET") or "").strip(),
            token_ttl_seconds=max(60, min(ttl, MAX_TOKEN_TTL_SECONDS)),
            retention_days=retention,
            rate_limit_per_minute=int(env.get("BACKEND_RATE_LIMIT_PER_MINUTE") or 120),
        )

    @property
    def livekit_configured(self) -> bool:
        return bool(self.livekit_url and self.livekit_api_key
                    and self.livekit_api_secret)


def livekit_token_minter(config: BackendConfig):
    """Default minter: real LiveKit AccessToken, server-side only."""
    def mint(*, room: str, identity: str, name: str, metadata: dict,
             ttl_seconds: int) -> str:
        from livekit import api  # imported lazily; tests inject a fake
        token = (
            api.AccessToken(config.livekit_api_key, config.livekit_api_secret)
            .with_identity(identity)
            .with_name(name)
            .with_metadata(json.dumps(metadata, separators=(",", ":")))
            .with_ttl(timedelta(seconds=ttl_seconds))
            .with_grants(api.VideoGrants(
                room_join=True,
                room=room,
                can_publish=True,
                can_subscribe=True,
                can_publish_data=True,
                can_update_own_metadata=False,
            ))
        )
        return token.to_jwt()
    return mint


class EncryptedStore:
    """One AES-256-GCM encrypted file per record, scoped per owner."""

    def __init__(self, data_dir: Path, key: bytes):
        self.data_dir = Path(data_dir)
        self._key = key
        self._lock = threading.Lock()

    def _owner_dir(self, owner: str) -> Path:
        digest = hashlib.sha256(owner.encode("utf-8")).hexdigest()
        return self.data_dir / digest

    def _path(self, owner: str, kind: str, record_id: str) -> Path:
        if kind not in _KINDS or not _ID_RE.match(record_id):
            raise ValueError("invalid record reference")
        return self._owner_dir(owner) / kind / f"{record_id}.json.enc"

    def _aad(self, owner: str, kind: str, record_id: str) -> bytes:
        return f"{owner}:{kind}:{record_id}".encode("utf-8")

    def put(self, owner: str, kind: str, record: dict) -> dict:
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
        record_id = record.get("id") or uuid.uuid4().hex
        record = {**record, "id": record_id,
                  "created_at": record.get("created_at") or _iso(_utcnow())}
        nonce = os.urandom(12)
        ciphertext = AESGCM(self._key).encrypt(
            nonce, json.dumps(record).encode("utf-8"),
            self._aad(owner, kind, record_id))
        envelope = {
            "alg": "AES-256-GCM", "version": 1, "kind": kind,
            "id": record_id, "created_at": record["created_at"],
            "nonce": base64.b64encode(nonce).decode(),
            "ciphertext": base64.b64encode(ciphertext).decode(),
        }
        path = self._path(owner, kind, record_id)
        with self._lock:
            path.parent.mkdir(parents=True, exist_ok=True)
            for directory in (self.data_dir, self._owner_dir(owner), path.parent):
                try:
                    os.chmod(directory, 0o700)
                except OSError:
                    pass
            tmp = path.with_suffix(".tmp")
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            try:
                os.write(fd, json.dumps(envelope, indent=2).encode("utf-8"))
            finally:
                os.close(fd)
            os.replace(tmp, path)
        return record

    def get(self, owner: str, kind: str, record_id: str) -> dict | None:
        if not _ID_RE.match(record_id or ""):
            return None
        path = self._path(owner, kind, record_id)
        if not path.is_file():
            return None
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
        try:
            envelope = json.loads(path.read_text(encoding="utf-8"))
            if envelope.get("alg") != "AES-256-GCM" or envelope.get("version") != 1:
                return None
            plaintext = AESGCM(self._key).decrypt(
                base64.b64decode(envelope["nonce"]),
                base64.b64decode(envelope["ciphertext"]),
                self._aad(owner, kind, record_id))
            return json.loads(plaintext.decode("utf-8"))
        except Exception:
            # Tampered / wrong key / transplanted record: treat as absent
            # rather than leaking an oracle or crashing the request.
            return None

    def list(self, owner: str, kind: str) -> list:
        directory = self._owner_dir(owner) / kind
        if not directory.is_dir():
            return []
        records = []
        for path in sorted(directory.glob("*.json.enc")):
            record = self.get(owner, kind, path.name.split(".")[0])
            if record is not None:
                records.append(record)
        records.sort(key=lambda r: r.get("created_at", ""))
        return records

    def delete(self, owner: str, kind: str, record_id: str) -> bool:
        if not _ID_RE.match(record_id or ""):
            return False
        path = self._path(owner, kind, record_id)
        with self._lock:
            if path.is_file():
                path.unlink()
                return True
        return False

    def cleanup_expired(self, owner: str, retention_days: int,
                        now: datetime | None = None) -> dict:
        """Delete this owner's records older than the retention window."""
        if retention_days <= 0:
            raise ValueError("retention_days must be positive")
        cutoff = (now or _utcnow()) - timedelta(days=retention_days)
        deleted = {kind: 0 for kind in _KINDS}
        for kind in _KINDS:
            directory = self._owner_dir(owner) / kind
            if not directory.is_dir():
                continue
            for path in sorted(directory.glob("*.json.enc")):
                try:
                    envelope = json.loads(path.read_text(encoding="utf-8"))
                    created = datetime.fromisoformat(envelope["created_at"])
                except Exception:
                    continue  # never delete what we cannot date
                if created < cutoff and self.delete(
                        owner, kind, path.name.split(".")[0]):
                    deleted[kind] += 1
        return {"deleted": deleted, "total": sum(deleted.values()),
                "cutoff": _iso(cutoff)}


class BackendApp:
    """Transport-independent request handler: handle() -> (status, dict)."""

    def __init__(self, config: BackendConfig, token_minter=None):
        self.config = config
        self.store = (EncryptedStore(config.data_dir, config.encryption_key)
                      if config.encryption_key else None)
        if token_minter is not None:
            self._mint = token_minter
        elif config.livekit_configured:
            self._mint = livekit_token_minter(config)
        else:
            self._mint = None
        self._rate: dict = {}
        self._rate_lock = threading.Lock()

    # -- auth / guards -----------------------------------------------------
    def _authenticate(self, headers: dict) -> str | None:
        header = headers.get("authorization") or headers.get("Authorization") or ""
        if not header.startswith("Bearer "):
            return None
        presented = header[len("Bearer "):].strip()
        if not presented:
            return None
        owner = None
        for token, token_owner in self.config.tokens.items():
            if hmac.compare_digest(presented, token):
                owner = token_owner  # no early exit: timing must not
                # reveal which configured token matched
        return owner

    def _rate_limited(self, owner: str) -> bool:
        limit = self.config.rate_limit_per_minute
        if limit <= 0:
            return False
        window = int(time.time() // 60)
        with self._rate_lock:
            key = (owner, window)
            self._rate = {k: v for k, v in self._rate.items() if k[1] == window}
            count = self._rate.get(key, 0) + 1
            self._rate[key] = count
            return count > limit

    # -- routing -----------------------------------------------------------
    def handle(self, method: str, raw_path: str, headers: dict,
               body: bytes = b"") -> tuple:
        path = urlparse(raw_path).path.rstrip("/") or "/"
        if method == "GET" and path == "/health":
            return 200, {
                "status": "ok",
                "service": "ai-twin-backend",
                "auth_configured": bool(self.config.tokens),
                "storage_configured": self.store is not None,
                "livekit_configured": self._mint is not None,
            }
        if not self.config.tokens:
            return 503, {"error": "backend auth is not configured"}
        owner = self._authenticate(headers)
        if owner is None:
            return 401, {"error": "unauthorized"}
        if self._rate_limited(owner):
            return 429, {"error": "rate limit exceeded"}
        if len(body) > MAX_BODY_BYTES:
            return 413, {"error": "request body too large"}
        payload = {}
        if body:
            try:
                payload = json.loads(body.decode("utf-8"))
            except (ValueError, UnicodeDecodeError):
                return 400, {"error": "request body must be JSON"}
            if not isinstance(payload, dict):
                return 400, {"error": "request body must be a JSON object"}

        parts = [p for p in path.split("/") if p]
        try:
            return self._route(method, parts, owner, payload)
        except ValueError as exc:
            return 400, {"error": str(exc)}

    def _require_store(self):
        if self.store is None:
            return 503, {"error": "encrypted storage is not configured"}
        return None

    def _route(self, method: str, parts: list, owner: str, payload: dict):
        if parts[:1] != ["v1"] or len(parts) < 2:
            return 404, {"error": "not found"}
        resource = parts[1]

        if resource == "sessions":
            if len(parts) == 2 and method == "POST":
                return self._create_session(owner, payload)
            if len(parts) == 2 and method == "GET":
                return self._list(owner, "sessions")
            if len(parts) == 3 and method == "GET":
                return self._get(owner, "sessions", parts[2])
            if len(parts) == 4 and parts[3] == "events" and method == "POST":
                return self._create_event(owner, parts[2], payload)
            if len(parts) == 4 and parts[3] == "events" and method == "GET":
                return self._list_events(owner, parts[2])
            return 405, {"error": "method not allowed"}

        if resource in ("notes", "knowledge"):
            if len(parts) == 2 and method == "POST":
                return self._create_text(owner, resource, payload)
            if len(parts) == 2 and method == "GET":
                return self._list(owner, resource)
            if len(parts) == 3 and method == "GET":
                return self._get(owner, resource, parts[2])
            if len(parts) == 3 and method == "DELETE":
                return self._delete(owner, resource, parts[2])
            return 405, {"error": "method not allowed"}

        if resource == "retention" and parts[2:] == ["cleanup"] and method == "POST":
            blocked = self._require_store()
            if blocked:
                return blocked
            days = payload.get("retention_days", self.config.retention_days)
            if not isinstance(days, int) or not 1 <= days <= 365:
                return 400, {"error": "retention_days must be an integer 1..365"}
            return 200, self.store.cleanup_expired(owner, days)

        return 404, {"error": "not found"}

    # -- handlers ----------------------------------------------------------
    def _create_session(self, owner: str, payload: dict):
        blocked = self._require_store()
        if blocked:
            return blocked
        if self._mint is None:
            return 503, {"error": "LiveKit is not configured"}
        display_name = str(payload.get("display_name") or "Guest")[:80]
        purpose = str(payload.get("purpose") or "")[:500]
        session_id = uuid.uuid4().hex
        room = f"ai-twin-{session_id[:16]}"
        identity = f"participant-{session_id[:16]}"
        metadata = {
            "ai_disclosure": True,
            "disclosure_text": DISCLOSURE_TEXT,
            "session_id": session_id,
            "role": "participant",
        }
        ttl = self.config.token_ttl_seconds
        token = self._mint(room=room, identity=identity, name=display_name,
                           metadata=metadata, ttl_seconds=ttl)
        record = self.store.put(owner, "sessions", {
            "id": session_id, "room": room, "identity": identity,
            "display_name": display_name, "purpose": purpose,
            "disclosure_given": True, "status": "created",
        })
        return 201, {
            "session_id": session_id,
            "room": room,
            "identity": identity,
            "livekit_url": self.config.livekit_url,
            "participant_token": token,
            "expires_in_seconds": ttl,
            "disclosure": DISCLOSURE_TEXT,
            "created_at": record["created_at"],
        }

    def _create_event(self, owner: str, session_id: str, payload: dict):
        blocked = self._require_store()
        if blocked:
            return blocked
        if self.store.get(owner, "sessions", session_id) is None:
            return 404, {"error": "session not found"}
        event_type = payload.get("type")
        if not isinstance(event_type, str) or not _EVENT_TYPE_RE.match(event_type):
            return 400, {"error": "type must match [a-z][a-z0-9_.-]{0,63}"}
        event_payload = payload.get("payload", {})
        if not isinstance(event_payload, dict):
            return 400, {"error": "payload must be a JSON object"}
        record = self.store.put(owner, "events", {
            "session_id": session_id, "type": event_type,
            "payload": event_payload,
        })
        return 201, {"id": record["id"], "session_id": session_id,
                     "type": event_type, "created_at": record["created_at"]}

    def _list_events(self, owner: str, session_id: str):
        blocked = self._require_store()
        if blocked:
            return blocked
        if self.store.get(owner, "sessions", session_id) is None:
            return 404, {"error": "session not found"}
        events = [e for e in self.store.list(owner, "events")
                  if e.get("session_id") == session_id]
        return 200, {"events": events}

    def _create_text(self, owner: str, kind: str, payload: dict):
        blocked = self._require_store()
        if blocked:
            return blocked
        title = payload.get("title")
        body = payload.get("body")
        if not isinstance(title, str) or not title.strip() or len(title) > 200:
            return 400, {"error": "title is required (max 200 chars)"}
        if not isinstance(body, str) or not body.strip() \
                or len(body) > MAX_TEXT_CHARS:
            return 400, {"error": f"body is required (max {MAX_TEXT_CHARS} chars)"}
        record = {"title": title.strip(), "body": body}
        session_id = payload.get("session_id")
        if session_id is not None:
            if not isinstance(session_id, str) or \
                    self.store.get(owner, "sessions", session_id) is None:
                return 404, {"error": "session not found"}
            record["session_id"] = session_id
        saved = self.store.put(owner, kind, record)
        return 201, {"id": saved["id"], "title": saved["title"],
                     "created_at": saved["created_at"]}

    def _list(self, owner: str, kind: str):
        blocked = self._require_store()
        if blocked:
            return blocked
        key = {"sessions": "sessions", "notes": "notes",
               "knowledge": "knowledge"}[kind]
        return 200, {key: self.store.list(owner, kind)}

    def _get(self, owner: str, kind: str, record_id: str):
        blocked = self._require_store()
        if blocked:
            return blocked
        record = self.store.get(owner, kind, record_id)
        if record is None:
            return 404, {"error": "not found"}
        return 200, record

    def _delete(self, owner: str, kind: str, record_id: str):
        blocked = self._require_store()
        if blocked:
            return blocked
        if not self.store.delete(owner, kind, record_id):
            return 404, {"error": "not found"}
        return 200, {"deleted": True, "id": record_id}


def make_handler(app: BackendApp):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def _dispatch(self, method: str):
            length = int(self.headers.get("Content-Length") or 0)
            body = self.rfile.read(length) if length > 0 else b""
            headers = {k.lower(): v for k, v in self.headers.items()}
            status, payload = app.handle(method, self.path, headers, body)
            data = json.dumps(payload).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            self._dispatch("GET")

        def do_POST(self):
            self._dispatch("POST")

        def do_DELETE(self):
            self._dispatch("DELETE")

        def log_message(self, fmt, *args):  # path + status only, no headers
            import sys
            sys.stderr.write(f"{self.command} {urlparse(self.path).path}\n")

    return Handler


def main() -> None:
    config = BackendConfig.from_env()
    if not config.tokens:
        raise SystemExit(
            "refusing to start: set BACKEND_TOKENS_JSON or BACKEND_API_TOKEN")
    if config.encryption_key is None:
        raise SystemExit(
            "refusing to start: set BACKEND_ENCRYPTION_KEY "
            "(base64 32-byte key); plaintext storage is not supported")
    host = os.environ.get("BACKEND_HOST") or "127.0.0.1"
    port = int(os.environ.get("BACKEND_PORT") or 8787)
    server = ThreadingHTTPServer((host, port), make_handler(BackendApp(config)))
    print(f"ai-twin backend listening on http://{host}:{port} "
          f"(put TLS in front before any non-local use)")
    server.serve_forever()


if __name__ == "__main__":
    main()
