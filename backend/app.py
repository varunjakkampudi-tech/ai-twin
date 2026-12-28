"""AI Twin backend bridge (audits #2-#3) — safe slice, not full SaaS.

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
- AES-256-GCM encryption at rest for session, event, note, knowledge
  and consent record bodies; AAD binds ciphertext to ``owner:kind:id``
  so a record file
  copied into another owner's tree will not decrypt. Only non-sensitive
  envelope metadata (id, kind, timestamps) is plaintext.
- Files 0600 in 0700 directories, atomic write-then-rename.
- LiveKit participant tokens are minted server-side only, short TTL
  (default 10 min, capped 60), room-scoped, ``can_update_own_metadata``
  disabled, and carry an AI-disclosure flag in participant metadata.
- Session creation requires an active, unexpired, owner-scoped consent
  record covering both the ``meeting`` and ``notes`` scopes for the named
  consent subject; disclosure starts unconfirmed and is only marked given
  when a ``disclosure_playback_confirmed`` event arrives.
- Disclosure invariant (audit 2026-12-28, P0): a session can never be
  ``active`` without ``disclosure_given`` — enforced on transitions and
  at the store write boundary — and disclosure confirmation (plus
  consent-revocation acknowledgement) requires the separate agent
  credential (``BACKEND_AGENT_TOKEN`` / ``BACKEND_AGENT_TOKENS_JSON`` or
  an HMAC signature keyed by ``BACKEND_AGENT_SECRETS_JSON``). Owner,
  admin, operator and member credentials are rejected for it. Consent
  revocation terminates linked live sessions (unless another active
  grant covers the subject) and emits a ``consent_revoked`` event the
  agent must acknowledge. RBAC roles owner > admin > operator > member
  (``BACKEND_PRINCIPALS_JSON``; legacy tokens are owner), metrics /
  audit / export are admin-only, every mutation is one transaction
  (rollback on error) recorded in a tamper-evident HMAC-chained audit
  trail, and the OpenAPI spec is served at ``GET /v1/openapi.json``
  (also ``backend/openapi.json``). See ``security.py``/``audit.py``/
  ``openapi.py``.
- Request bodies capped (64 KiB) with framing validated *before* any body
  read (invalid/negative ``Content-Length`` 400, oversized 413, chunked
  411), a socket timeout on every connection, simple per-owner
  fixed-window rate limit (single-process only), ``Cache-Control:
  no-store``, CORS restricted to an explicit origin allowlist
  (``BACKEND_CORS_ORIGINS``, localhost studio origins by default; no
  wildcard, no credentials), and structured logs/metrics that carry
  only method, route template and status — never headers, bodies,
  tokens or record ids.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import re
import sys
import threading
import time
import uuid
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

try:  # package import (backend.app) and direct-module import both work
    from .audit import AuditTrail
    from .openapi import build_openapi_spec
    from .security import (AGENT_ROLE, ROLES, SECURITY_HEADERS, Principal,
                           agent_can, required_role,
                           sign_agent_request, verify_agent_signature)
except ImportError:  # pragma: no cover
    from audit import AuditTrail
    from openapi import build_openapi_spec
    from security import (AGENT_ROLE, ROLES, SECURITY_HEADERS, Principal,
                          agent_can, required_role,
                          sign_agent_request, verify_agent_signature)

MAX_BODY_BYTES = 64 * 1024
MAX_TEXT_CHARS = 20_000
SOCKET_TIMEOUT_SECONDS = 10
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
_KINDS = ("sessions", "events", "notes", "knowledge", "consents")
CONSENT_SCOPES = ("meeting", "notes")
REQUIRED_SESSION_SCOPES = frozenset(CONSENT_SCOPES)
SESSION_STATUSES = ("created", "consented", "active", "paused",
                    "completed", "terminated")
# Allowed lifecycle edges. ``completed``/``terminated`` are terminal.
# Early states may end directly (cancel/complete before going active);
# anything not listed here is rejected with 409.
SESSION_TRANSITIONS = {
    "created": frozenset({"consented", "completed", "terminated"}),
    "consented": frozenset({"active", "completed", "terminated"}),
    "active": frozenset({"paused", "completed", "terminated"}),
    "paused": frozenset({"active", "completed", "terminated"}),
    "completed": frozenset(),
    "terminated": frozenset(),
}
DISCLOSURE_EVENT_TYPE = "disclosure_playback_confirmed"
CONSENT_REVOKED_EVENT_TYPE = "consent_revoked"
CONSENT_REVOCATION_ACK_EVENT_TYPE = "consent_revocation_ack"
# Event types only the agent credential may post (never owner/RBAC roles).
AGENT_ONLY_EVENT_TYPES = frozenset(
    {DISCLOSURE_EVENT_TYPE, CONSENT_REVOCATION_ACK_EVENT_TYPE})
# Session states a consent revocation terminates.
LIVE_SESSION_STATUSES = frozenset(
    {"created", "consented", "active", "paused"})
DEFAULT_CORS_ORIGINS = ("http://localhost:4173", "http://127.0.0.1:4173")
CORS_ALLOW_METHODS = ("GET", "POST", "DELETE", "OPTIONS")
CORS_ALLOW_HEADERS = ("Authorization", "Content-Type")


class ConfigError(RuntimeError):
    pass


class _RollbackRequest(Exception):
    """Internal: abort the write transaction, return this response."""

    def __init__(self, status, result):
        super().__init__(status)
        self.status = status
        self.result = result


def normalize_origin(value) -> str | None:
    """Normalise an Origin value to ``scheme://host[:port]`` or None.

    Scheme/host are lowercased and default ports dropped (browsers omit
    them in ``Origin``); anything with a path, query, fragment or
    userinfo is not an origin and is rejected, as is ``*``/``null``.
    """
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text or text in ("*", "null") or any(c.isspace() for c in text):
        return None
    parsed = urlparse(text)
    if parsed.scheme.lower() not in ("http", "https"):
        return None
    if parsed.path not in ("", "/") or parsed.query or parsed.fragment \
            or parsed.username or parsed.password:
        return None
    try:
        host = parsed.hostname
        port = parsed.port
    except ValueError:
        return None
    if not host:
        return None
    host = host.lower()
    if ":" in host:  # IPv6 literal
        host = f"[{host}]"
    scheme = parsed.scheme.lower()
    if port is None or (scheme, port) in (("http", 80), ("https", 443)):
        return f"{scheme}://{host}"
    return f"{scheme}://{host}:{port}"


def parse_cors_origins(raw=None) -> tuple:
    """Parse ``BACKEND_CORS_ORIGINS`` (comma list) into an origin tuple.

    ``None`` (unset) means the localhost studio defaults; an empty
    string/list disables CORS entirely. Invalid entries (including
    ``*``) raise ConfigError — fail loud at startup, never widen access
    silently.
    """
    if raw is None:
        return DEFAULT_CORS_ORIGINS
    entries = raw.split(",") if isinstance(raw, str) else list(raw)
    origins = []
    for entry in entries:
        if isinstance(entry, str) and not entry.strip():
            continue
        origin = normalize_origin(entry)
        if origin is None:
            raise ConfigError(
                f"invalid CORS origin in BACKEND_CORS_ORIGINS: {entry!r} "
                "(expected scheme://host[:port], no wildcard/path)")
        if origin not in origins:
            origins.append(origin)
    return tuple(origins)


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat(timespec="seconds")


def _parse_datetime(value) -> datetime | None:
    """Parse an ISO-8601 datetime; return aware UTC or None if invalid."""
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    if text.endswith(("Z", "z")):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:  # naive input is read as UTC, never local
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def route_template(raw_path: str) -> str:
    """Map a request path to a bounded, id-free route template.

    Used for metrics keys and log lines so record ids, query strings and
    attacker-chosen path segments can never leak into either (and cannot
    blow up metric cardinality).
    """
    path = urlparse(raw_path or "").path.rstrip("/") or "/"
    parts = [p for p in path.split("/") if p]
    if parts == ["health"]:
        return "/health"
    if len(parts) >= 2 and parts[0] == "v1":
        resource = parts[1]
        if resource == "sessions":
            if len(parts) == 2:
                return "/v1/sessions"
            if len(parts) == 3:
                return "/v1/sessions/{id}"
            if len(parts) == 4 and parts[3] in ("events", "transition"):
                return f"/v1/sessions/{{id}}/{parts[3]}"
        elif resource in ("notes", "knowledge", "consents"):
            if len(parts) == 2:
                return f"/v1/{resource}"
            if len(parts) == 3:
                return f"/v1/{resource}/{{id}}"
        elif resource in ("export", "metrics", "audit", "openapi.json",
                          "brief", "prebrief",
                          "meeting-link") and len(parts) == 2:
            return f"/v1/{resource}"
        elif resource == "memory" and parts[2:] == ["search"]:
            return "/v1/memory/search"
        elif resource == "retention" and parts[2:] == ["cleanup"]:
            return "/v1/retention/cleanup"
    return "unmatched"


def format_structured_log(event: str, *, method: str | None = None,
                          path: str | None = None,
                          status: int | None = None,
                          duration_ms: float | None = None) -> str:
    """One redacted JSON log line.

    Allowlist by construction: the only fields that can appear are the
    timestamp, event name, HTTP method, route *template* (never the raw
    path/query), status and duration. Headers, bodies and tokens have no
    parameter to arrive through, so they cannot be logged by accident.
    """
    record = {"ts": _iso(_utcnow()), "event": str(event)[:64]}
    if method:
        record["method"] = re.sub(r"[^A-Z]", "", str(method).upper())[:16]
    if path:
        record["route"] = route_template(path)
    if status is not None:
        record["status"] = int(status)
    if duration_ms is not None:
        record["duration_ms"] = round(float(duration_ms), 3)
    return json.dumps(record, separators=(",", ":"))


def log_structured(event: str, *, stream=None, **fields) -> None:
    """Write :func:`format_structured_log` output (stderr by default)."""
    target = sys.stderr if stream is None else stream
    try:
        target.write(format_structured_log(event, **fields) + "\n")
    except Exception:
        pass  # logging must never break request handling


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
    # repr=False on every secret so a logged/printed config can never
    # leak tokens or keys (overnight audit).
    tokens: dict = field(default_factory=dict, repr=False)
    encryption_key: bytes | None = field(default=None, repr=False)
    data_dir: Path = Path("backend-data")
    livekit_url: str = ""
    livekit_api_key: str = field(default="", repr=False)
    livekit_api_secret: str = field(default="", repr=False)
    token_ttl_seconds: int = DEFAULT_TOKEN_TTL_SECONDS
    retention_days: int = DEFAULT_RETENTION_DAYS
    rate_limit_per_minute: int = 120
    # Exact origins allowed cross-origin browser access (studio). Empty
    # tuple disables CORS; never a wildcard.
    cors_origins: tuple = DEFAULT_CORS_ORIGINS
    # RBAC principals: token -> {"owner": id, "role": owner|admin|
    # operator|member} (or (owner, role) tuple). Legacy ``tokens``
    # entries are owner-role principals for the same owner scope.
    principals: dict = field(default_factory=dict, repr=False)
    # Separate agent service credential: token -> owner_id. Must never
    # reuse an owner/RBAC token (enforced below) — disclosure
    # confirmation must not be forgeable with the owner credential.
    agent_tokens: dict = field(default_factory=dict, repr=False)
    # owner_id -> HMAC signing secret for signed agent requests.
    agent_secrets: dict = field(default_factory=dict, repr=False)

    def __post_init__(self):
        self.cors_origins = parse_cors_origins(self.cors_origins)
        normalized = {}
        for token, spec in (self.principals or {}).items():
            if isinstance(spec, dict):
                owner, role = spec.get("owner"), spec.get("role")
            elif isinstance(spec, (tuple, list)) and len(spec) == 2:
                owner, role = spec
            else:
                raise ConfigError(
                    "principals values must be {owner, role} or "
                    "(owner, role)")
            if not isinstance(token, str) or not token:
                raise ConfigError("principal token must be a non-empty string")
            if not isinstance(owner, str) or not _OWNER_RE.match(owner):
                raise ConfigError(f"invalid principal owner id: {owner!r}")
            if role not in ROLES:
                raise ConfigError(
                    f"invalid principal role: {role!r} (one of {ROLES})")
            normalized[token] = {"owner": owner, "role": role}
        self.principals = normalized
        for token, owner in (self.agent_tokens or {}).items():
            if not isinstance(token, str) or not token:
                raise ConfigError("agent token must be a non-empty string")
            if not isinstance(owner, str) or not _OWNER_RE.match(owner):
                raise ConfigError(f"invalid agent owner id: {owner!r}")
        for owner, secret in (self.agent_secrets or {}).items():
            if not _OWNER_RE.match(str(owner)) \
                    or not isinstance(secret, str) or len(secret) < 16:
                raise ConfigError(
                    "agent_secrets must map owner id -> secret "
                    "(>= 16 chars)")
        if set(self.tokens) & set(self.principals):
            raise ConfigError(
                "a token cannot be both a legacy owner token and an "
                "RBAC principal token")
        human_tokens = set(self.tokens) | set(self.principals)
        if human_tokens & set(self.agent_tokens or {}):
            raise ConfigError(
                "agent token must be separate from owner/RBAC tokens")
        if human_tokens & set((self.agent_secrets or {}).values()):
            raise ConfigError(
                "agent signing secret must be separate from "
                "owner/RBAC tokens")
        # Clamp even for direct construction (env path already does).
        self.token_ttl_seconds = max(
            60, min(int(self.token_ttl_seconds), MAX_TOKEN_TTL_SECONDS))
        self.retention_days = max(1, min(int(self.retention_days), 365))
        self.rate_limit_per_minute = max(0, int(self.rate_limit_per_minute))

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

        def _json_map(name):
            raw = (env.get(name) or "").strip()
            if not raw:
                return {}
            try:
                parsed = json.loads(raw)
            except ValueError as exc:
                raise ConfigError(f"{name} must be a JSON object") from exc
            if not isinstance(parsed, dict) or not parsed:
                raise ConfigError(f"{name} must be a non-empty JSON object")
            return parsed

        principals = {}
        for token, spec in _json_map("BACKEND_PRINCIPALS_JSON").items():
            if len(token) < 16:
                raise ConfigError(
                    "each principal token must be at least 16 characters")
            principals[token] = spec  # shape/role validated in __post_init__
        agent_tokens = {}
        for token, owner in _json_map("BACKEND_AGENT_TOKENS_JSON").items():
            if len(token) < 16:
                raise ConfigError(
                    "each agent token must be at least 16 characters")
            agent_tokens[token] = owner
        agent_single = (env.get("BACKEND_AGENT_TOKEN") or "").strip()
        if agent_single:
            if len(agent_single) < 16:
                raise ConfigError(
                    "BACKEND_AGENT_TOKEN must be at least 16 characters")
            agent_owner = (env.get("BACKEND_AGENT_OWNER_ID")
                           or env.get("BACKEND_OWNER_ID")
                           or "owner").strip()
            if not _OWNER_RE.match(agent_owner):
                raise ConfigError("invalid BACKEND_AGENT_OWNER_ID")
            agent_tokens.setdefault(agent_single, agent_owner)
        agent_secrets = dict(_json_map("BACKEND_AGENT_SECRETS_JSON"))
        signing_secret = (env.get("BACKEND_AGENT_SIGNING_SECRET")
                          or "").strip()
        if signing_secret:
            secret_owner = (env.get("BACKEND_AGENT_OWNER_ID")
                            or env.get("BACKEND_OWNER_ID")
                            or "owner").strip()
            agent_secrets.setdefault(secret_owner, signing_secret)

        raw_key = (env.get("BACKEND_ENCRYPTION_KEY")
                   or env.get("NOTES_ENCRYPTION_KEY") or "").strip()
        def _env_int(name, default):
            raw = (env.get(name) or "").strip()
            if not raw:
                return default
            try:
                return int(raw)
            except ValueError:
                raise ConfigError(f"{name} must be an integer")
        ttl = _env_int("BACKEND_TOKEN_TTL_SECONDS", DEFAULT_TOKEN_TTL_SECONDS)
        retention = _env_int("BACKEND_RETENTION_DAYS", DEFAULT_RETENTION_DAYS)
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
            rate_limit_per_minute=_env_int("BACKEND_RATE_LIMIT_PER_MINUTE", 120),
            # Unset -> localhost studio defaults; set-but-empty disables.
            cors_origins=parse_cors_origins(
                env["BACKEND_CORS_ORIGINS"]
                if "BACKEND_CORS_ORIGINS" in env else None),
            principals=principals,
            agent_tokens=agent_tokens,
            agent_secrets=agent_secrets,
        )

    @property
    def auth_configured(self) -> bool:
        return bool(self.tokens or self.principals or self.agent_tokens
                    or self.agent_secrets)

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
                can_publish_data=False,  # clients never send control/data packets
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
        # RLock: a whole request (read-modify-write) runs under it, so
        # transitions are atomic compare-and-swap, not check-then-act
        # races between threads. Single-process only (documented).
        self._lock = threading.RLock()
        self._tx_depth = 0
        self._tx_undo: dict = {}  # path -> prior bytes | None (absent)

    @contextmanager
    def locked(self):
        """Hold the store lock for a consistent multi-record snapshot."""
        with self._lock:
            yield

    @contextmanager
    def transaction(self):
        """All-or-nothing multi-record write.

        The first write/delete of each record inside the transaction
        snapshots its prior bytes; on any exception the outermost
        transaction restores every touched record (or removes newly
        created ones) before re-raising. Nested transactions join the
        outer one. Single-record writes outside a transaction remain
        atomic via write-then-rename.
        """
        with self._lock:
            outermost = self._tx_depth == 0
            if outermost:
                self._tx_undo = {}
            self._tx_depth += 1
            try:
                yield self
            except BaseException:
                self._tx_depth -= 1
                if outermost:
                    self._rollback()
                raise
            else:
                self._tx_depth -= 1
                if outermost:
                    self._tx_undo = {}

    def _rollback(self):
        for path, prior in reversed(list(self._tx_undo.items())):
            try:
                if prior is None:
                    path.unlink(missing_ok=True)
                else:
                    tmp = path.with_name(
                        f".rollback.{uuid.uuid4().hex}.tmp")
                    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT
                                 | os.O_EXCL, 0o600)
                    try:
                        os.write(fd, prior)
                        os.fsync(fd)
                    finally:
                        os.close(fd)
                    os.replace(tmp, path)
            except OSError:
                pass  # best effort; original exception still propagates
        self._tx_undo = {}

    def _snapshot_for_undo(self, path: Path):
        if self._tx_depth > 0 and path not in self._tx_undo:
            self._tx_undo[path] = (path.read_bytes()
                                   if path.is_file() else None)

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
        # Disclosure invariant at the write boundary (P0): no writer,
        # present or future, can persist an active session without
        # disclosure, or un-give a disclosure already recorded.
        if kind == "sessions":
            if record.get("status") == "active" \
                    and not record.get("disclosure_given"):
                raise ValueError(
                    "session cannot be active without disclosure_given")
            existing_id = record.get("id")
            if existing_id and not record.get("disclosure_given"):
                existing = self.get(owner, kind, existing_id)
                if existing and existing.get("disclosure_given"):
                    raise ValueError(
                        "disclosure_given cannot be unset once given")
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
            self._snapshot_for_undo(path)
            path.parent.mkdir(parents=True, exist_ok=True)
            for directory in (self.data_dir, self._owner_dir(owner), path.parent):
                try:
                    os.chmod(directory, 0o700)
                except OSError:
                    pass
            tmp = path.with_name(f".{record_id}.{uuid.uuid4().hex}.tmp")
            flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
            if hasattr(os, "O_NOFOLLOW"):
                flags |= os.O_NOFOLLOW
            fd = os.open(tmp, flags, 0o600)
            try:
                os.write(fd, json.dumps(envelope, indent=2).encode("utf-8"))
                os.fsync(fd)
            finally:
                os.close(fd)
            try:
                os.replace(tmp, path)
            except BaseException:
                try:
                    tmp.unlink()
                except OSError:
                    pass
                raise
            # fsync the directory so the rename itself is durable.
            try:
                dir_fd = os.open(path.parent, os.O_RDONLY)
                try:
                    os.fsync(dir_fd)
                finally:
                    os.close(dir_fd)
            except OSError:
                pass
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

    def iter_newest_first(self, owner: str, kind: str):
        """Yield decrypted records newest-first, decrypting lazily.

        Envelope created_at is plaintext, so ordering needs no
        decryption; callers that stop at the first match (active
        consent lookup) avoid decrypting the whole collection.
        """
        directory = self._owner_dir(owner) / kind
        if not directory.is_dir():
            return
        dated = []
        for path in directory.glob("*.json.enc"):
            try:
                envelope = json.loads(path.read_text(encoding="utf-8"))
                dated.append((str(envelope.get("created_at", "")),
                              path.name.split(".")[0]))
            except Exception:
                continue
        for _created, record_id in sorted(dated, reverse=True):
            record = self.get(owner, kind, record_id)
            if record is not None:
                yield record

    def list(self, owner: str, kind: str) -> list:
        directory = self._owner_dir(owner) / kind
        if not directory.is_dir():
            return []
        dated = []
        for path in sorted(directory.glob("*.json.enc")):
            record = self.get(owner, kind, path.name.split(".")[0])
            if record is not None:
                # created_at is second-resolution; file mtime breaks
                # ties so same-second events keep insertion order.
                try:
                    mtime = path.stat().st_mtime_ns
                except OSError:
                    mtime = 0
                dated.append((record.get("created_at", ""), mtime, record))
        dated.sort(key=lambda item: (item[0], item[1]))
        return [record for _created, _mtime, record in dated]

    def delete(self, owner: str, kind: str, record_id: str) -> bool:
        if not _ID_RE.match(record_id or ""):
            return False
        path = self._path(owner, kind, record_id)
        with self._lock:
            if path.is_file():
                self._snapshot_for_undo(path)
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
        self.audit = (AuditTrail(config.data_dir, config.encryption_key)
                      if config.encryption_key else None)
        if token_minter is not None:
            self._mint = token_minter
        elif config.livekit_configured:
            self._mint = livekit_token_minter(config)
        else:
            self._mint = None
        self._rate: dict = {}
        self._rate_lock = threading.Lock()
        # "METHOD /route/template" -> {status-as-str: count}; in-process
        # only, reset on restart (documented in README).
        self._metrics: dict = {}
        self._metrics_lock = threading.Lock()

    # -- metrics -----------------------------------------------------------
    def record_metric(self, method: str, raw_path: str, status: int) -> None:
        key = f"{str(method).upper()} {route_template(raw_path)}"
        with self._metrics_lock:
            by_status = self._metrics.setdefault(key, {})
            by_status[str(int(status))] = by_status.get(str(int(status)), 0) + 1

    def metrics_snapshot(self) -> dict:
        with self._metrics_lock:
            counters = {route: dict(by_status)
                        for route, by_status in sorted(self._metrics.items())}
        return {
            "requests_total": sum(sum(s.values()) for s in counters.values()),
            "by_route_status": counters,
        }

    # -- CORS --------------------------------------------------------------
    def cors_headers(self, origin) -> dict:
        """CORS response headers for a request ``Origin`` value.

        ``Access-Control-Allow-Origin`` is emitted only when the origin
        exactly matches the configured allowlist (echoing the configured
        origin, never raw header bytes). ``Vary: Origin`` is always set
        so caches key on it. No credentials header: auth is a bearer
        token, not cookies.
        """
        headers = {"Vary": "Origin"}
        normalized = normalize_origin(origin)
        if normalized is not None and normalized in self.config.cors_origins:
            headers.update({
                "Access-Control-Allow-Origin": normalized,
                "Access-Control-Allow-Headers":
                    ", ".join(CORS_ALLOW_HEADERS),
                "Access-Control-Allow-Methods":
                    ", ".join(CORS_ALLOW_METHODS),
                "Access-Control-Max-Age": "600",
            })
        return headers

    def cors_preflight(self, headers: dict) -> tuple | None:
        """Answer a CORS preflight, or None if this is not one.

        A preflight is OPTIONS + Origin + Access-Control-Request-Method.
        It never requires auth (browsers send no Authorization on
        preflight) and never touches routing/rate limits. Returns
        ``(status, response_headers)``: 204 for an allowlisted origin
        requesting an allowed method/headers, else 403 with no
        ``Access-Control-Allow-Origin``.
        """
        def _get(name):
            return headers.get(name) or headers.get(name.title()) or ""
        origin = _get("origin")
        requested_method = _get("access-control-request-method").strip()
        if not origin or not requested_method:
            return None
        normalized = normalize_origin(origin)
        if normalized is None \
                or normalized not in self.config.cors_origins:
            return 403, {"Vary": "Origin"}
        if requested_method.upper() not in CORS_ALLOW_METHODS:
            return 403, {"Vary": "Origin"}
        requested_headers = {
            h.strip().lower()
            for h in _get("access-control-request-headers").split(",")
            if h.strip()
        }
        if not requested_headers.issubset(
                {h.lower() for h in CORS_ALLOW_HEADERS}):
            return 403, {"Vary": "Origin"}
        return 204, self.cors_headers(origin)

    # -- auth / guards -----------------------------------------------------
    def _authenticate(self, headers: dict, *, method: str = "",
                      path: str = "", body: bytes = b"") -> Principal | None:
        """Resolve the caller to a Principal, or None (401).

        Human bearer tokens: legacy ``tokens`` -> owner role,
        ``principals`` -> explicit RBAC role. Agent credential: its own
        bearer token, or an HMAC signature (X-Agent-Signature /
        X-Agent-Timestamp). All comparisons run without early exit.
        """
        header = headers.get("authorization") or headers.get("Authorization") or ""
        if isinstance(header, bytes):  # raw-socket callers; http.server
            header = header.decode("latin-1")  # already decodes this way
        principal = None
        if isinstance(header, str):
            scheme, _, presented = header.strip().partition(" ")
            presented = presented.strip()
            if scheme.lower() == "bearer" and presented:
                # Compare as bytes: compare_digest(str, str) raises
                # TypeError on non-ASCII, which must be a plain 401.
                presented_bytes = presented.encode("utf-8", "surrogatepass")
                for token, token_owner in self.config.tokens.items():
                    if hmac.compare_digest(presented_bytes,
                                           str(token).encode("utf-8")):
                        principal = Principal(token_owner, "owner")
                for token, spec in self.config.principals.items():
                    if hmac.compare_digest(presented_bytes,
                                           str(token).encode("utf-8")):
                        principal = Principal(spec["owner"], spec["role"])
                for token, token_owner in self.config.agent_tokens.items():
                    if hmac.compare_digest(presented_bytes,
                                           str(token).encode("utf-8")):
                        principal = Principal(token_owner, AGENT_ROLE)
        if principal is None and self.config.agent_secrets:
            signed_owner = verify_agent_signature(
                self.config.agent_secrets, headers, method=method,
                path=path, body=body)
            if signed_owner is not None:
                principal = Principal(signed_owner, AGENT_ROLE)
        return principal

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
        status, payload = self._handle(method, raw_path, headers, body)
        self.record_metric(method, raw_path, status)
        return status, payload

    def _handle(self, method: str, raw_path: str, headers: dict,
                body: bytes = b"") -> tuple:
        path = urlparse(raw_path).path.rstrip("/") or "/"
        if method == "GET" and path == "/health":
            return 200, {
                "status": "ok",
                "service": "ai-twin-backend",
                "auth_configured": self.config.auth_configured,
                "agent_credential_configured": bool(
                    self.config.agent_tokens or self.config.agent_secrets),
                "storage_configured": self.store is not None,
                "livekit_configured": self._mint is not None,
            }
        if not self.config.auth_configured:
            return 503, {"error": "backend auth is not configured"}
        principal = self._authenticate(headers, method=method, path=path,
                                       body=body)
        if principal is None:
            return 401, {"error": "unauthorized"}
        owner = principal.owner
        if self._rate_limited(f"{owner}:{principal.role}"):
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
            return self._dispatch(method, parts, principal, payload)
        except ValueError as exc:
            return 400, {"error": str(exc)}
        except Exception:
            # Never leak internals or crash the handler thread; the
            # write transaction has already rolled back.
            log_structured("internal_error", method=method,
                           path=raw_path, status=500)
            return 500, {"error": "internal error"}

    def _audit(self, principal: Principal, action: str, kind: str = "",
               record_id: str = "", details: dict | None = None):
        if self.audit is not None:
            self.audit.append(principal.owner, actor_role=principal.role,
                              action=action, resource_kind=kind,
                              resource_id=record_id, details=details)

    def _dispatch(self, method, parts, principal, payload):
        """RBAC/agent gate, then route inside the store lock.

        Mutations run in one transaction: any error status or exception
        rolls back every record write and audit entry of the request,
        so multi-record changes (disclosure+activation, consent
        revocation+session termination+event) are all-or-nothing and
        transitions are atomic under concurrency.
        """
        if principal.is_agent:
            if not agent_can(method, parts):
                return 403, {"error": "agent credential cannot access "
                                      "this resource"}
        else:
            minimum = required_role(method, parts)
            if minimum is not None and not principal.has_role(minimum):
                return 403, {"error": f"requires {minimum} role or above",
                             "role": principal.role}
        if self.store is None:
            return self._route(method, parts, principal, payload)
        if method == "GET":
            with self.store.locked():
                return self._route(method, parts, principal, payload)
        checkpoint = self.audit.checkpoint(principal.owner) \
            if self.audit is not None else None
        try:
            with self.store.transaction():
                status, result = self._route(method, parts, principal,
                                             payload)
                if status >= 400:
                    raise _RollbackRequest(status, result)
                return status, result
        except _RollbackRequest as rollback:
            if self.audit is not None:
                self.audit.rollback(principal.owner, checkpoint)
            return rollback.status, rollback.result
        except BaseException:
            if self.audit is not None:
                self.audit.rollback(principal.owner, checkpoint)
            raise

    def _require_store(self):
        if self.store is None:
            return 503, {"error": "encrypted storage is not configured"}
        return None

    def _route(self, method: str, parts: list, principal: Principal,
               payload: dict):
        if parts[:1] != ["v1"] or len(parts) < 2:
            return 404, {"error": "not found"}
        owner = principal.owner
        resource = parts[1]

        if resource == "openapi.json" and len(parts) == 2:
            if method != "GET":
                return 405, {"error": "method not allowed"}
            return 200, build_openapi_spec()

        if resource == "audit" and len(parts) == 2:
            if method != "GET":
                return 405, {"error": "method not allowed"}
            blocked = self._require_store()
            if blocked:
                return blocked
            return 200, {"entries": self.audit.entries(owner),
                         "chain_valid": self.audit.verify(owner)}

        if resource == "sessions":
            if len(parts) == 2 and method == "POST":
                return self._create_session(principal, payload)
            if len(parts) == 2 and method == "GET":
                return self._list(owner, "sessions")
            if len(parts) == 3 and method == "GET":
                return self._get(owner, "sessions", parts[2])
            if len(parts) == 3 and method == "DELETE":
                return self._delete_session(principal, parts[2])
            if len(parts) == 4 and parts[3] == "events" and method == "POST":
                return self._create_event(principal, parts[2], payload)
            if len(parts) == 4 and parts[3] == "events" and method == "GET":
                return self._list_events(owner, parts[2])
            if len(parts) == 4 and parts[3] == "transition" \
                    and method == "POST":
                return self._transition_session(principal, parts[2], payload)
            if len(parts) == 4 and parts[3] == "control" \
                    and method == "POST":
                return self._control_session(principal, parts[2], payload)
            return 405, {"error": "method not allowed"}

        if resource == "consents":
            if len(parts) == 2 and method == "POST":
                return self._create_consent(principal, payload)
            if len(parts) == 2 and method == "GET":
                return self._list(owner, "consents")
            if len(parts) == 3 and method == "GET":
                return self._get(owner, "consents", parts[2])
            if len(parts) == 3 and method == "DELETE":
                return self._revoke_consent(principal, parts[2])
            return 405, {"error": "method not allowed"}

        if resource == "export" and len(parts) == 2:
            if method != "GET":
                return 405, {"error": "method not allowed"}
            return self._export(principal)

        if resource == "metrics" and len(parts) == 2:
            if method != "GET":
                return 405, {"error": "method not allowed"}
            # Snapshot excludes the in-flight request (recorded by the
            # handle() wrapper once this returns); add it back so the
            # numbers a caller sees include their own metrics call.
            snapshot = self.metrics_snapshot()
            key = "GET /v1/metrics"
            by_status = snapshot["by_route_status"].setdefault(key, {})
            by_status["200"] = by_status.get("200", 0) + 1
            snapshot["requests_total"] += 1
            return 200, snapshot

        if resource == "memory" and parts[2:] == ["search"] and method == "POST":
            return self._memory_search(owner, payload)
        if resource == "brief" and len(parts) == 2 and method == "POST":
            return self._client_brief(owner, payload)
        if resource == "prebrief" and len(parts) == 2 and method == "POST":
            return self._prebrief(owner, payload)
        if resource == "meeting-link" and len(parts) == 2 and method == "POST":
            return self._meeting_link(owner, payload)

        if resource in ("notes", "knowledge"):
            if len(parts) == 2 and method == "POST":
                return self._create_text(principal, resource, payload)
            if len(parts) == 2 and method == "GET":
                return self._list(owner, resource)
            if len(parts) == 3 and method == "GET":
                return self._get(owner, resource, parts[2])
            if len(parts) == 3 and method == "DELETE":
                return self._delete(principal, resource, parts[2])
            return 405, {"error": "method not allowed"}

        if resource == "retention" and parts[2:] == ["cleanup"] and method == "POST":
            blocked = self._require_store()
            if blocked:
                return blocked
            days = payload.get("retention_days", self.config.retention_days)
            if isinstance(days, bool) or not isinstance(days, int) \
                    or not 1 <= days <= 365:
                return 400, {"error": "retention_days must be an integer 1..365"}
            result = self.store.cleanup_expired(owner, days)
            self._audit(principal, "retention.cleanup",
                        details={"deleted_total": result["total"],
                                 "retention_days": days})
            return 200, result

        return 404, {"error": "not found"}

    # -- handlers ----------------------------------------------------------
    def _create_consent(self, principal: Principal, payload: dict):
        owner = principal.owner
        """Record a verified consent grant for a subject.

        Owner-authenticated (the route already required a bearer token):
        the authenticated owner is asserting this grant was verified with
        the subject. Revocation is a soft delete so the grant/revoke
        audit trail survives.
        """
        blocked = self._require_store()
        if blocked:
            return blocked
        # Studio integration sends either {subject} or {consent_subject};
        # accept both, reject if they disagree.
        subject = payload.get("subject")
        alias = payload.get("consent_subject")
        if subject is not None and alias is not None:
            if not isinstance(subject, str) or not isinstance(alias, str) \
                    or subject.strip() != alias.strip():
                return 400, {"error": "subject and consent_subject differ"}
        if subject is None:
            subject = alias
        if not isinstance(subject, str) or not subject.strip() \
                or len(subject.strip()) > 200:
            return 400, {"error": "subject is required (max 200 chars)"}
        # Omitted scopes default to the full meeting+notes grant the
        # studio flow records; provided scopes must be a valid subset.
        scopes = payload.get("scopes", list(CONSENT_SCOPES))
        if not isinstance(scopes, list) or not scopes \
                or any(not isinstance(s, str) or s not in CONSENT_SCOPES
                       for s in scopes):
            return 400, {"error": "scopes must be a non-empty subset of "
                                  f"{list(CONSENT_SCOPES)}"}
        scopes = list(dict.fromkeys(scopes))  # dedupe, keep order
        expires_at = payload.get("expires_at")
        if expires_at is not None:
            parsed = _parse_datetime(expires_at)
            if parsed is None:
                return 400, {"error": "expires_at must be an ISO-8601 "
                                      "datetime"}
            expires_at = _iso(parsed)
        now = _iso(_utcnow())
        record = self.store.put(owner, "consents", {
            "subject": subject.strip(),
            "consent_subject": subject.strip(),
            "scopes": scopes,
            "status": "active",
            "verified": True,
            "granted_at": now,
            "expires_at": expires_at,
            "revoked_at": None,
            "version": 1,
        })
        self._audit(principal, "consent.created", "consents",
                    record["id"], {"scopes": ",".join(scopes)})
        # consent_id alias so studio code can pass it straight back to
        # POST /v1/sessions without renaming fields.
        return 201, {**record, "consent_id": record["id"]}

    def _revoke_consent(self, principal: Principal, consent_id: str):
        """Unified revocation (P0), one transaction.

        Revoking a grant terminates every linked live session
        (created/consented/active/paused) unless another active,
        unexpired grant still covers the subject with meeting+notes.
        Each terminated session gets a ``consent_revoked`` event with
        ``requires_agent_ack`` and ``agent_ack_required`` set on the
        session; only the agent credential can post the
        ``consent_revocation_ack`` that clears it. Re-revoke is
        idempotent and emits no duplicate events.
        """
        owner = principal.owner
        blocked = self._require_store()
        if blocked:
            return blocked
        record = self.store.get(owner, "consents", consent_id)
        if record is None:
            return 404, {"error": "not found"}
        affected = []
        if record.get("status") != "revoked":
            now = _iso(_utcnow())
            record = self.store.put(owner, "consents", {
                **record, "status": "revoked", "revoked_at": now,
                "version": int(record.get("version") or 1) + 1})
            subject = record.get("subject")
            still_covered = self._active_consent(owner, subject) is not None
            if not still_covered:
                for session in self.store.list(owner, "sessions"):
                    linked = session.get("consent_id") == consent_id or (
                        not session.get("consent_id")
                        and session.get("consent_subject") == subject)
                    current = session.get("status") or "created"
                    if not linked or current not in LIVE_SESSION_STATUSES:
                        continue
                    updated = {**session, "status": "terminated",
                               "termination_reason": "consent_revoked",
                               "consent_revoked_at": now,
                               "agent_ack_required": True,
                               "updated_at": now,
                               "version": int(session.get("version")
                                              or 1) + 1}
                    self.store.put(owner, "sessions", updated)
                    self.store.put(owner, "events", {
                        "session_id": session["id"],
                        "type": CONSENT_REVOKED_EVENT_TYPE,
                        "payload": {
                            "consent_id": consent_id,
                            "consent_subject": subject,
                            "previous_status": current,
                            "action": "terminated",
                            "requires_agent_ack": True,
                            "ack_event_type":
                                CONSENT_REVOCATION_ACK_EVENT_TYPE,
                        }})
                    affected.append({"session_id": session["id"],
                                     "previous_status": current,
                                     "status": "terminated"})
            self._audit(principal, "consent.revoked", "consents",
                        consent_id,
                        {"sessions_terminated": len(affected),
                         "still_covered": still_covered})
        return 200, {"revoked": True, "id": record["id"],
                     "consent_id": record["id"],
                     "subject": record.get("subject"),
                     "consent_subject": record.get("subject"),
                     "status": "revoked",
                     "revoked_at": record.get("revoked_at"),
                     "affected_sessions": affected,
                     "agent_ack_required": bool(affected)}

    def _consent_is_active(self, record, required=REQUIRED_SESSION_SCOPES):
        """Active, unexpired, and covering every required scope."""
        if not record or record.get("status") != "active":
            return False
        if not required.issubset(set(record.get("scopes") or [])):
            return False
        expires_at = record.get("expires_at")
        if expires_at is not None:
            parsed = _parse_datetime(expires_at)
            if parsed is None or parsed <= _utcnow():
                return False
        return True

    def _active_consent(self, owner: str, subject,
                        required=REQUIRED_SESSION_SCOPES):
        """The owner's active, unexpired consent for subject covering
        every required scope in a single grant, else None."""
        if not isinstance(subject, str) or not subject.strip():
            return None
        for record in self.store.iter_newest_first(owner, "consents"):
            if record.get("subject") == subject.strip() \
                    and self._consent_is_active(record, required):
                return record
        return None

    def _active_consent_by_id(self, owner: str, consent_id, subject=None):
        """Validate an explicit consent_id for session creation.

        The grant must belong to this owner, be active/unexpired and
        cover meeting+notes; when a subject is also named it must match
        the grant's subject. Any failure is None (-> 403, no oracle
        distinguishing missing from another owner's grant).
        """
        if not isinstance(consent_id, str) \
                or not _ID_RE.match(consent_id.strip()):
            return None
        record = self.store.get(owner, "consents", consent_id.strip())
        if not self._consent_is_active(record):
            return None
        if subject is not None:
            if not isinstance(subject, str) \
                    or record.get("subject") != subject.strip():
                return None
        return record

    def _create_session(self, principal: Principal, payload: dict):
        owner = principal.owner
        blocked = self._require_store()
        if blocked:
            return blocked
        if self._mint is None:
            return 503, {"error": "LiveKit is not configured"}
        consent_subject = payload.get("consent_subject")
        if consent_subject is None:
            consent_subject = payload.get("subject")
        consent_id = payload.get("consent_id")
        if consent_id is not None:
            # Explicit id is validated strictly; no fallback to a
            # different grant for the subject if the id is wrong.
            consent = self._active_consent_by_id(
                owner, consent_id, subject=consent_subject)
        else:
            consent = self._active_consent(owner, consent_subject)
        if consent is None:
            return 403, {"error": "an active, unexpired consent covering "
                                  "the meeting and notes scopes is required "
                                  "for consent_subject"}
        consent_subject = consent["subject"]
        display_name = payload.get("display_name") or "Guest"
        purpose = payload.get("purpose") or ""
        if not isinstance(display_name, str) or len(display_name) > 80 \
                or any(ord(c) < 32 for c in display_name):
            return 400, {"error": "display_name must be a string, max 80 "
                                  "chars, no control characters"}
        if not isinstance(purpose, str) or len(purpose) > 500:
            return 400, {"error": "purpose must be a string, max 500 chars"}
        session_id = uuid.uuid4().hex
        room = f"ai-twin-{session_id[:16]}"
        identity = f"participant-{session_id[:16]}"
        metadata = {
            "ai_disclosure": True,
            "disclosure_text": DISCLOSURE_TEXT,
            "consent_subject": consent_subject,
            "session_id": session_id,
            "room": room,
            "identity": identity,
            "role": "participant",
        }
        ttl = self.config.token_ttl_seconds
        token = self._mint(room=room, identity=identity, name=display_name,
                           metadata=metadata, ttl_seconds=ttl)
        record = self.store.put(owner, "sessions", {
            "id": session_id, "room": room, "identity": identity,
            "display_name": display_name, "purpose": purpose,
            "consent_subject": consent_subject,
            "consent_id": consent["id"],
            # Disclosure is NOT given yet: it flips only when a
            # disclosure_playback_confirmed event is posted.
            "disclosure_given": False,
            "disclosure_confirmed_at": None,
            "status": "created",
            "version": 1,
            "agent_ack_required": False,
        })
        self._audit(principal, "session.created", "sessions",
                    session_id, {"status": "created"})
        return 201, {
            "session_id": session_id,
            "room": room,
            "identity": identity,
            "consent_subject": consent_subject,
            "consent_id": consent["id"],
            "status": record["status"],
            "disclosure_given": False,
            "livekit_url": self.config.livekit_url,
            "participant_token": token,
            "expires_in_seconds": ttl,
            "disclosure": DISCLOSURE_TEXT,
            "created_at": record["created_at"],
        }

    def _transition_session(self, principal: Principal,
                            session_id: str, payload: dict):
        owner = principal.owner
        blocked = self._require_store()
        if blocked:
            return blocked
        # Re-read inside the request transaction/lock: the status and
        # version checked here cannot change under us (atomic CAS).
        session = self.store.get(owner, "sessions", session_id)
        if session is None:
            return 404, {"error": "session not found"}
        target = payload.get("to")
        if not isinstance(target, str) or target not in SESSION_STATUSES:
            return 400, {"error": f"to must be one of {list(SESSION_STATUSES)}"}
        expected = payload.get("expected_version")
        if expected is not None and (
                isinstance(expected, bool)
                or not isinstance(expected, int)
                or expected != int(session.get("version") or 1)):
            return 409, {"error": "session version conflict",
                         "status": session.get("status"),
                         "version": int(session.get("version") or 1)}
        current = session.get("status") or "created"
        if target not in SESSION_TRANSITIONS.get(current, frozenset()):
            return 409, {"error": f"cannot transition from {current} "
                                  f"to {target}",
                         "status": current}
        # P0 disclosure invariant: never active without disclosure,
        # from consented or from paused alike.
        if target == "active" and not session.get("disclosure_given"):
            return 409, {"error": "session cannot become active before "
                                  "disclosure playback is confirmed "
                                  "by the agent",
                         "status": current,
                         "disclosure_given": False}
        updated = {**session, "status": target,
                   "updated_at": _iso(_utcnow()),
                   "version": int(session.get("version") or 1) + 1}
        saved = self.store.put(owner, "sessions", updated)
        self._audit(principal, "session.transition", "sessions",
                    session_id, {"from": current, "to": target})
        return 200, {"session_id": session_id, "status": saved["status"],
                     "previous_status": current,
                     "disclosure_given": bool(saved.get("disclosure_given")),
                     "version": saved["version"],
                     "updated_at": saved["updated_at"]}

    def _control_session(self, principal: Principal, session_id: str,
                         payload: dict):
        """POST /v1/sessions/{id}/control — takeover/resume/emergency_stop.

        Records the command event + lifecycle transition atomically.
        acknowledged=True means backend recorded it; agent_acknowledged
        stays False until the agent posts its ack event — never claim
        the agent stopped before that.
        """
        owner = principal.owner
        blocked = self._require_store()
        if blocked:
            return blocked
        session = self.store.get(owner, "sessions", session_id)
        if session is None:
            return 404, {"error": "session not found"}
        action = payload.get("action") or payload.get("type")
        mapping = {"takeover": ("takeover_requested", "paused"),
                   "resume": ("resume_requested", "active"),
                   "emergency_stop": ("emergency_stop_requested",
                                      "terminated")}
        if action not in mapping:
            return 400, {"error": f"action must be one of {list(mapping)}"}
        event_type, target = mapping[action]
        current = session.get("status") or "created"
        if target == "active" and not session.get("disclosure_given"):
            return 409, {"error": "cannot resume before disclosure "
                                  "playback is confirmed",
                         "status": current, "acknowledged": False}
        if current in ("completed", "terminated") and action != "emergency_stop":
            return 409, {"error": f"session is {current}",
                         "status": current, "acknowledged": False}
        self.store.put(owner, "events", {
            "session_id": session_id, "type": event_type,
            "payload": {"source": str(payload.get("source", "studio"))[:64]},
            "actor_role": principal.role})
        if target in SESSION_TRANSITIONS.get(current, frozenset()):
            session = self.store.put(owner, "sessions", {
                **session, "status": target,
                "control_action": action,
                "agent_ack_required": True,
                "updated_at": _iso(_utcnow()),
                "version": int(session.get("version") or 1) + 1})
        self._audit(principal, f"control.{action}", "sessions", session_id,
                    {"from": current, "to": session.get("status")})
        return 200, {"acknowledged": True, "action": action,
                     "state": session.get("status"),
                     "status": session.get("status"),
                     "agent_acknowledged": False,
                     "session_id": session_id}

    def _delete_session(self, principal: Principal, session_id: str):
        """Delete a session and cascade to its events and linked notes."""
        owner = principal.owner
        blocked = self._require_store()
        if blocked:
            return blocked
        if self.store.get(owner, "sessions", session_id) is None:
            return 404, {"error": "session not found"}
        deleted = {"events": 0, "notes": 0}
        for kind in ("events", "notes"):
            for record in self.store.list(owner, kind):
                if record.get("session_id") == session_id \
                        and self.store.delete(owner, kind, record["id"]):
                    deleted[kind] += 1
        self.store.delete(owner, "sessions", session_id)
        self._audit(principal, "session.deleted", "sessions", session_id,
                    {"deleted_events": deleted["events"],
                     "deleted_notes": deleted["notes"]})
        return 200, {"deleted": True, "id": session_id,
                     "deleted_events": deleted["events"],
                     "deleted_notes": deleted["notes"]}

    def _export(self, principal: Principal):
        owner = principal.owner
        blocked = self._require_store()
        if blocked:
            return blocked
        self._audit(principal, "export")
        return 200, {
            "exported_at": _iso(_utcnow()),
            **{kind: self.store.list(owner, kind) for kind in _KINDS},
        }

    def _create_event(self, principal: Principal, session_id: str,
                      payload: dict):
        owner = principal.owner
        blocked = self._require_store()
        if blocked:
            return blocked
        session = self.store.get(owner, "sessions", session_id)
        if session is None:
            return 404, {"error": "session not found"}
        event_type = payload.get("type")
        if not isinstance(event_type, str) or not _EVENT_TYPE_RE.match(event_type):
            return 400, {"error": "type must match [a-z][a-z0-9_.-]{0,63}"}
        event_payload = payload.get("payload", {})
        if not isinstance(event_payload, dict):
            return 400, {"error": "payload must be a JSON object"}
        # P0: disclosure confirmation and revocation ack are agent-only.
        # Owner/admin/operator/member credentials are rejected outright,
        # and nothing is recorded for a rejected attempt.
        if event_type in AGENT_ONLY_EVENT_TYPES and not principal.is_agent:
            return 403, {"error": f"{event_type} requires the agent "
                                  "credential"}
        if event_type == CONSENT_REVOKED_EVENT_TYPE:
            return 403, {"error": "consent_revoked is emitted by the "
                                  "backend on revocation, not posted"}
        record = self.store.put(owner, "events", {
            "session_id": session_id, "type": event_type,
            "payload": event_payload,
            "actor_role": principal.role,
        })
        response = {"id": record["id"], "session_id": session_id,
                    "type": event_type, "created_at": record["created_at"]}
        if event_type == DISCLOSURE_EVENT_TYPE:
            # Agent-confirmed playback: mark given and go active from
            # created/consented, atomically with the event above. An
            # already active/paused session keeps its status; a
            # terminal session is never resurrected (event still
            # recorded). Other event types never touch session state.
            current = session.get("status") or "created"
            if current not in ("completed", "terminated"):
                now = _iso(_utcnow())
                updated = {**session, "disclosure_given": True,
                           "disclosure_confirmed_at":
                               session.get("disclosure_confirmed_at") or now,
                           "updated_at": now,
                           "version": int(session.get("version")
                                          or 1) + 1}
                if current in ("created", "consented"):
                    updated["status"] = "active"
                session = self.store.put(owner, "sessions", updated)
                self._audit(principal, "disclosure.confirmed",
                            "sessions", session_id,
                            {"from": current,
                             "to": session.get("status")})
            response["status"] = session.get("status")
            response["disclosure_given"] = bool(
                session.get("disclosure_given"))
            response["disclosure_confirmed_at"] = session.get(
                "disclosure_confirmed_at")
        elif event_type == CONSENT_REVOCATION_ACK_EVENT_TYPE:
            if session.get("agent_ack_required"):
                session = self.store.put(owner, "sessions", {
                    **session, "agent_ack_required": False,
                    "consent_revocation_acked_at": _iso(_utcnow()),
                    "updated_at": _iso(_utcnow()),
                    "version": int(session.get("version") or 1) + 1})
                self._audit(principal, "consent.revocation_ack",
                            "sessions", session_id)
            response["status"] = session.get("status")
            response["agent_ack_required"] = bool(
                session.get("agent_ack_required"))
            response["acknowledged"] = True
        return 201, response

    def _list_events(self, owner: str, session_id: str):
        blocked = self._require_store()
        if blocked:
            return blocked
        if self.store.get(owner, "sessions", session_id) is None:
            return 404, {"error": "session not found"}
        events = [e for e in self.store.list(owner, "events")
                  if e.get("session_id") == session_id]
        return 200, {"events": events}

    def _create_text(self, principal: Principal, kind: str, payload: dict):
        owner = principal.owner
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
        # Server-side note-chunk dedupe: deterministic chunk_id /
        # idempotency_key from agent sync — replay returns existing.
        chunk_id = payload.get("chunk_id") or payload.get("idempotency_key")
        if chunk_id is not None:
            if not isinstance(chunk_id, str) or not chunk_id.strip() \
                    or len(chunk_id) > 200:
                return 400, {"error": "chunk_id must be a string "
                                      "(max 200 chars)"}
            for existing in self.store.list(owner, kind):
                if existing.get("chunk_id") == chunk_id:
                    return 200, {"id": existing["id"],
                                 "title": existing["title"],
                                 "created_at": existing["created_at"],
                                 "deduplicated": True}
        record = {"title": title.strip(), "body": body}
        if chunk_id:
            record["chunk_id"] = chunk_id
            for field in ("chunk_index", "chunk_count"):
                if isinstance(payload.get(field), int):
                    record[field] = payload[field]
        session_id = payload.get("session_id")
        if session_id is not None:
            if not isinstance(session_id, str) or \
                    self.store.get(owner, "sessions", session_id) is None:
                return 404, {"error": "session not found"}
            record["session_id"] = session_id
        saved = self.store.put(owner, kind, record)
        self._audit(principal, f"{kind[:-1]}.created", kind, saved["id"])
        return 201, {"id": saved["id"], "title": saved["title"],
                     "created_at": saved["created_at"]}

    @staticmethod
    def _requirement_os():
        try:
            agent_dir = str(Path(__file__).resolve().parent.parent / "agent")
            if agent_dir not in sys.path:
                sys.path.insert(0, agent_dir)
            from src import requirement_os
            return requirement_os
        except Exception:
            return None

    def _memory_search(self, owner, payload):
        blocked = self._require_store()
        if blocked:
            return blocked
        query = payload.get("query")
        if not isinstance(query, str) or not query.strip() or len(query) > 500:
            return 400, {"error": "query is required (max 500 chars)"}
        ros = self._requirement_os()
        if ros is None:
            return 503, {"error": "requirement OS unavailable"}
        notes = self.store.list(owner, "notes")
        return 200, {"results": ros.search_memory(notes, query)}

    def _client_brief(self, owner, payload):
        ros = self._requirement_os()
        if ros is None:
            return 503, {"error": "requirement OS unavailable"}
        text = payload.get("transcript") or payload.get("text") or ""
        if not isinstance(text, str) or len(text) > MAX_TEXT_CHARS:
            return 400, {"error": f"transcript max {MAX_TEXT_CHARS} chars"}
        if not text.strip() and payload.get("from_notes"):
            blocked = self._require_store()
            if blocked:
                return blocked
            text = "\n".join(f"{n.get('title','')}. {n.get('body','')}"
                              for n in self.store.list(owner, "notes"))
        brief = ros.extract_brief(text, client=str(payload.get("client", ""))[:200],
                                  template_id=payload.get("template"))
        return 200, {"brief": brief.to_dict(),
                     "proposal_outline": ros.proposal_outline(brief),
                     "follow_up_draft": ros.brief_follow_up(brief),
                     "tasks": ros.brief_tasks(brief),
                     "crm_export": ros.crm_export(brief)}

    def _prebrief(self, owner, payload):
        ros = self._requirement_os()
        if ros is None:
            return 503, {"error": "requirement OS unavailable"}
        invite = payload.get("invite_text") or ""
        if not isinstance(invite, str) or not invite.strip() or len(invite) > MAX_TEXT_CHARS:
            return 400, {"error": "invite_text is required"}
        mode_raw = str(payload.get("mode", "participate")).lower()
        from src.meeting_modes import MeetingMode
        try:
            mode = MeetingMode(mode_raw)
        except ValueError:
            return 400, {"error": "mode must be listen, participate or present"}
        out = ros.calendar_prebrief(invite, mode=mode)
        return 200, {"rendered": out["rendered"], "platform": out["platform"],
                     "when": out["when"], "template": out["template"],
                     "attendees": out["attendees"], "mode": mode.value}

    def _meeting_link(self, owner, payload):
        link = payload.get("link") or payload.get("invite_text") or ""
        if not isinstance(link, str) or not link.strip() or len(link) > MAX_TEXT_CHARS:
            return 400, {"error": "link is required"}
        try:
            agent_dir = str(Path(__file__).resolve().parent.parent / "agent")
            if agent_dir not in sys.path:
                sys.path.insert(0, agent_dir)
            from src.meeting_link import parse_meeting_link
        except Exception:
            return 503, {"error": "meeting link intake unavailable"}
        plan = parse_meeting_link(link)
        result = {"join_plan": plan.to_dict()}
        # Also derive a pre-brief when invite text carries agenda/attendees.
        ros = self._requirement_os()
        if ros is not None and len(link.strip()) > 80:
            try:
                from src.meeting_modes import MeetingMode
                mode = MeetingMode(str(payload.get("mode", "participate")).lower())
                result["prebrief"] = ros.calendar_prebrief(link, mode=mode)["rendered"]
            except Exception:
                pass
        return (200 if plan.valid else 422), result

    def _list(self, owner: str, kind: str):
        blocked = self._require_store()
        if blocked:
            return blocked
        return 200, {kind: self.store.list(owner, kind)}

    def _get(self, owner: str, kind: str, record_id: str):
        blocked = self._require_store()
        if blocked:
            return blocked
        record = self.store.get(owner, kind, record_id)
        if record is None:
            return 404, {"error": "not found"}
        return 200, record

    def _delete(self, principal: Principal, kind: str, record_id: str):
        owner = principal.owner
        blocked = self._require_store()
        if blocked:
            return blocked
        if not self.store.delete(owner, kind, record_id):
            return 404, {"error": "not found"}
        self._audit(principal, f"{kind[:-1]}.deleted", kind, record_id)
        return 200, {"deleted": True, "id": record_id}


def validate_framing(headers) -> tuple:
    """Validate request framing BEFORE any body byte is read.

    Returns ``(length, error_status, error_message)``; exactly one of
    ``length`` / ``error_status`` is set. Chunked (or any other
    ``Transfer-Encoding``) is rejected 411 — this server only speaks
    ``Content-Length`` framing. Invalid or negative lengths are 400 and
    lengths over the body cap are 413, all without touching the body.
    """
    transfer_encoding = headers.get("Transfer-Encoding")
    if transfer_encoding is not None and transfer_encoding.strip():
        return None, 411, "chunked transfer encoding is not supported; " \
                          "send Content-Length"
    values = headers.get_all("Content-Length") \
        if hasattr(headers, "get_all") else None
    if values is None:
        single = headers.get("Content-Length")
        values = [] if single is None else [single]
    if len(values) > 1:
        return None, 400, "multiple Content-Length headers"
    if not values:
        return 0, None, None
    raw = str(values[0]).strip()
    if not re.fullmatch(r"[0-9]+", raw):  # negative, float, junk, "+5"
        return None, 400, "invalid Content-Length"
    length = int(raw)
    if length > MAX_BODY_BYTES:
        return None, 413, "request body too large"
    return length, None, None


def make_handler(app: BackendApp):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        # Do not advertise Python/http.server versions in Server header.
        server_version = "ai-twin-backend"
        sys_version = ""
        # StreamRequestHandler applies this to the connection socket, so
        # a stalled/slow-loris client is dropped instead of holding a
        # thread forever.
        timeout = SOCKET_TIMEOUT_SECONDS

        def handle(self):
            try:
                super().handle()
            except (TimeoutError, ConnectionError, BrokenPipeError):
                self.close_connection = True  # stalled/gone client: quiet

        def _send_json(self, status: int, payload: dict | None,
                       close: bool = False, extra_headers: dict | None = None):
            data = b"" if payload is None \
                else json.dumps(payload).encode("utf-8")
            self.send_response(status)
            if payload is not None:
                self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            for name, value in SECURITY_HEADERS.items():
                self.send_header(name, value)
            # CORS on every response (incl. errors) so an allowlisted
            # studio origin can read them; extra_headers (preflight
            # result) wins over the computed set.
            cors = app.cors_headers(self.headers.get("Origin"))
            if extra_headers:
                cors = {**cors, **extra_headers}
                if "Access-Control-Allow-Origin" not in extra_headers:
                    cors.pop("Access-Control-Allow-Origin", None)
                    cors.pop("Access-Control-Allow-Headers", None)
                    cors.pop("Access-Control-Allow-Methods", None)
                    cors.pop("Access-Control-Max-Age", None)
            for name, value in cors.items():
                self.send_header(name, value)
            if close:
                # Body was not (fully) read: the connection cannot be
                # reused, or leftover bytes would parse as a request.
                self.send_header("Connection", "close")
                self.close_connection = True
            self.end_headers()
            if data:
                self.wfile.write(data)

        def _reject_framing(self, method: str, status: int, message: str):
            app.record_metric(method, self.path, status)
            log_structured("http_request", method=method, path=self.path,
                           status=status)
            self._send_json(status, {"error": message}, close=True)

        def handle_expect_100(self):
            # Validate framing before inviting the body: an oversized or
            # chunked request is refused here, never read.
            _length, error_status, message = validate_framing(self.headers)
            if error_status is not None:
                self._reject_framing(self.command, error_status, message)
                return False
            return super().handle_expect_100()

        def _dispatch(self, method: str):
            started = time.monotonic()
            length, error_status, message = validate_framing(self.headers)
            if error_status is not None:
                self._reject_framing(method, error_status, message)
                return
            if method == "OPTIONS":
                headers = {k.lower(): v for k, v in self.headers.items()}
                preflight = app.cors_preflight(headers)
                if preflight is not None:
                    if length > 0:  # discard; keep connection reusable
                        self.rfile.read(length)
                    status, cors = preflight
                    app.record_metric(method, self.path, status)
                    log_structured(
                        "http_request", method=method, path=self.path,
                        status=status,
                        duration_ms=(time.monotonic() - started) * 1000)
                    if status == 204:
                        self._send_json(status, None, extra_headers=cors)
                    else:
                        self._send_json(
                            status,
                            {"error": "origin, method or headers not "
                                      "allowed by CORS policy"},
                            extra_headers=cors)
                    return
            body = self.rfile.read(length) if length > 0 else b""
            if len(body) < length:  # client went away mid-body
                self._reject_framing(method, 400, "incomplete request body")
                return
            headers = {k.lower(): v for k, v in self.headers.items()}
            status, payload = app.handle(method, self.path, headers, body)
            log_structured("http_request", method=method, path=self.path,
                           status=status,
                           duration_ms=(time.monotonic() - started) * 1000)
            self._send_json(status, payload)

        def do_GET(self):
            self._dispatch("GET")

        def do_POST(self):
            self._dispatch("POST")

        def do_DELETE(self):
            self._dispatch("DELETE")

        def do_PUT(self):
            self._dispatch("PUT")

        def do_PATCH(self):
            self._dispatch("PATCH")

        def do_OPTIONS(self):
            self._dispatch("OPTIONS")

        def log_message(self, fmt, *args):
            pass  # structured log above replaces it; never log raw paths

    return Handler


def main() -> None:
    config = BackendConfig.from_env()
    if not config.auth_configured:
        raise SystemExit(
            "refusing to start: set BACKEND_TOKENS_JSON or BACKEND_API_TOKEN")
    if config.encryption_key is None:
        raise SystemExit(
            "refusing to start: set BACKEND_ENCRYPTION_KEY "
            "(base64 32-byte key); plaintext storage is not supported")
    host = os.environ.get("BACKEND_HOST") or "127.0.0.1"
    try:
        port = int(os.environ.get("BACKEND_PORT") or 8787)
    except ValueError:
        raise SystemExit("BACKEND_PORT must be an integer")
    if not 1 <= port <= 65535:
        raise SystemExit("BACKEND_PORT must be 1..65535")
    server = ThreadingHTTPServer((host, port), make_handler(BackendApp(config)))
    print(f"ai-twin backend listening on http://{host}:{port} "
          f"(put TLS in front before any non-local use)")
    server.serve_forever()


if __name__ == "__main__":
    main()
