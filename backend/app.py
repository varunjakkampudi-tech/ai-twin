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
import gzip
import hashlib
import hmac
import json
import os
import re
import secrets as _secrets
import sys
import threading
import time
import uuid
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from decimal import ROUND_HALF_UP, Decimal
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

try:  # package import (backend.app) and direct-module import both work
    from .audit import AuditTrail
    from .cache import Cache
    from .notifications import build as build_notification
    from .saas import EmailSender, SaaSService
    from .openapi import build_openapi_spec
    from .security import (AGENT_ROLE, AGENT_SCOPES, OPERATOR_SCOPES,
                           PARTICIPANT_ROLE, ROLES, SECURITY_HEADERS,
                           Principal, agent_can, participant_can,
                           required_role, required_scope,
                           sign_agent_request, verify_agent_signature)
except ImportError:  # pragma: no cover
    from audit import AuditTrail
    from cache import Cache
    from notifications import build as build_notification
    from saas import EmailSender, SaaSService
    from openapi import build_openapi_spec
    from security import (AGENT_ROLE, AGENT_SCOPES, OPERATOR_SCOPES,
                          PARTICIPANT_ROLE, ROLES, SECURITY_HEADERS,
                          Principal, agent_can, participant_can,
                          required_role, required_scope,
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
_KINDS = ("sessions", "events", "notes", "knowledge", "consents", "notifications")
# Extra encrypted record kinds: issued-token store (hashes only, never
# plaintext), per-tenant config, append-only cost ledger, participant
# consent grants. Not part of export/retention (_KINDS) by design:
# token hashes and tenant config must not ride along in an export.
_STORE_KINDS = _KINDS + ("issued_tokens", "tenant_config",
                         "cost_ledger", "participant_consents")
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
CONSENT_EXPIRED_EVENT_TYPE = "consent_expired"
CONSENT_REVOCATION_ACK_EVENT_TYPE = "consent_revocation_ack"
CONTROL_ACK_EVENT_TYPE = "control_ack"
TAKEOVER_ACK_EVENT_TYPE = "takeover_ack"
# Event types only the agent credential may post (never owner/RBAC
# roles). Ack events additionally must carry the exact command_id of
# the pending command they acknowledge (see _create_event).
AGENT_ONLY_EVENT_TYPES = frozenset(
    {DISCLOSURE_EVENT_TYPE, CONSENT_REVOCATION_ACK_EVENT_TYPE,
     CONTROL_ACK_EVENT_TYPE, TAKEOVER_ACK_EVENT_TYPE})
# Backend-emitted command events; nobody may forge them via /events.
BACKEND_ONLY_EVENT_TYPES = frozenset(
    {CONSENT_REVOKED_EVENT_TYPE, CONSENT_EXPIRED_EVENT_TYPE,
     "takeover_requested", "resume_requested",
     "emergency_stop_requested"})
# Issued-token TTL bounds (operator/agent tokens are always expiring).
MIN_ISSUED_TOKEN_TTL_SECONDS = 60
MAX_ISSUED_TOKEN_TTL_SECONDS = 24 * 3600
DEFAULT_ISSUED_TOKEN_TTL_SECONDS = 3600
# Session states a consent revocation terminates.
LIVE_SESSION_STATUSES = frozenset(
    {"created", "consented", "active", "paused"})
DEFAULT_CORS_ORIGINS = ("http://localhost:4173", "http://127.0.0.1:4173")
CORS_ALLOW_METHODS = ("GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS")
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
            if len(parts) == 4 and parts[3] in (
                    "events", "transition", "control", "consent-status",
                    "consent-check", "participant-consent"):
                return f"/v1/sessions/{{id}}/{parts[3]}"
            if len(parts) == 5 and parts[3] == "participant-consent" \
                    and parts[4] == "revoke":
                return "/v1/sessions/{id}/participant-consent/revoke"
        elif resource in ("notes", "knowledge", "consents"):
            if len(parts) == 2:
                return f"/v1/{resource}"
            if len(parts) == 3:
                return f"/v1/{resource}/{{id}}"
            if resource == "consents" and len(parts) == 4 \
                    and parts[3] in ("revoke", "revocation"):
                return f"/v1/consents/{{id}}/{parts[3]}"
            if resource == "consents" and len(parts) == 5 \
                    and parts[3:] == ["revocation", "verify"]:
                return "/v1/consents/{id}/revocation/verify"
        elif resource in ("operator-tokens", "agent-tokens"):
            if len(parts) == 2:
                return f"/v1/{resource}"
            if len(parts) == 3:
                return f"/v1/{resource}/{{id}}"
            if len(parts) == 4 and parts[3] == "revoke":
                return f"/v1/{resource}/{{id}}/revoke"
        elif resource == "tenant":
            if parts[2:] == ["config"]:
                return "/v1/tenant/config"
            if parts[2:] == ["cost-ledger"]:
                return "/v1/tenant/cost-ledger"
            if parts[2:] == ["cost-ledger", "summary"]:
                return "/v1/tenant/cost-ledger/summary"
        elif resource == "tenant-config" and len(parts) == 2:
            return "/v1/tenant-config"
        elif resource == "cost-ledger":
            if len(parts) == 2:
                return "/v1/cost-ledger"
            if parts[2:] == ["summary"]:
                return "/v1/cost-ledger/summary"
        elif resource == "notifications":
            if len(parts) == 2: return "/v1/notifications"
            if len(parts) == 4 and parts[3] == "read": return "/v1/notifications/{id}/read"
            if parts[2:] == ["read-all"]: return "/v1/notifications/read-all"
        elif resource in ("export", "metrics", "audit", "openapi.json",
                          "brief", "prebrief",
                          "meeting-link") and len(parts) == 2:
            return f"/v1/{resource}"
        elif resource == "memory" and parts[2:] == ["search"]:
            return "/v1/memory/search"
        elif resource == "retention" and parts[2:] == ["cleanup"]:
            return "/v1/retention/cleanup"
        elif resource == "saas":
            rest = [x if x in ("auth", "otp", "verify", "logout", "plans",
                    "workspaces", "invites", "accept", "privacy", "export",
                    "account", "billing", "webhook", "members", "config",
                    "dispatch", "usage", "checkout", "analytics", "admin",
                    "overview", "metrics", "errors", "lookup", "orders",
                    "invoice", "tickets", "logs", "support", "events",
                    "consent", "cookies", "announcements",
                    "flags", "users", "system", "alerts", "audit",
                    "suspend", "restore", "revoke-sessions", "reconciliation", "retention-purge", "refunds", "bookings", "feedback", "outbox", "retry") else "{id}" for x in parts[2:]]
            return "/v1/saas" + ("/" + "/".join(rest) if rest else "")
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
    # Normalised scope specs derived in __post_init__ (session/tenant
    # scope, scopes, expiry) for agent tokens / signing secrets.
    agent_token_specs: dict = field(default_factory=dict, repr=False)
    agent_secret_specs: dict = field(default_factory=dict, repr=False)
    # Resend OTP email (server-side only; key never reaches browser).
    resend_api_key: str = field(default="", repr=False)
    resend_from_email: str = ""
    resend_from_name: str = ""
    redis_url: str = field(default="", repr=False)
    admin_emails: tuple = ()

    def __post_init__(self):
        self.cors_origins = parse_cors_origins(self.cors_origins)

        def _scope_spec(spec, allowed_scopes, what):
            """Validate optional session_id/scopes/expires_at/tenant."""
            out = {"session_id": None, "scopes": (), "expires_at": None}
            if not isinstance(spec, dict):
                return out
            session_id = spec.get("session_id")
            if session_id is not None:
                if not isinstance(session_id, str) \
                        or not _ID_RE.match(session_id):
                    raise ConfigError(f"invalid {what} session_id")
                out["session_id"] = session_id
            scopes = spec.get("scopes") or ()
            if isinstance(scopes, str):
                scopes = (scopes,)
            if not isinstance(scopes, (list, tuple)) or any(
                    s not in allowed_scopes for s in scopes):
                raise ConfigError(
                    f"invalid {what} scopes (allowed {allowed_scopes})")
            out["scopes"] = tuple(dict.fromkeys(scopes))
            expires_at = spec.get("expires_at")
            if expires_at is not None:
                parsed = _parse_datetime(expires_at)
                if parsed is None:
                    raise ConfigError(
                        f"invalid {what} expires_at (ISO-8601)")
                out["expires_at"] = _iso(parsed)
            return out

        normalized = {}
        for token, spec in (self.principals or {}).items():
            if isinstance(spec, dict):
                owner = spec.get("owner") or spec.get("tenant")
                role = spec.get("role")
                if spec.get("owner") and spec.get("tenant") \
                        and spec["owner"] != spec["tenant"]:
                    raise ConfigError(
                        "principal owner and tenant must agree")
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
            normalized[token] = {
                "owner": owner, "role": role,
                **_scope_spec(spec, OPERATOR_SCOPES, "principal")}
        self.principals = normalized
        # Agent tokens: token -> owner_id, or token -> {owner|tenant,
        # session_id, scopes, expires_at} for a session/tenant-scoped,
        # expiring agent credential. agent_tokens stays token->owner.
        agent_tokens, agent_token_specs = {}, {}
        for token, spec in (self.agent_tokens or {}).items():
            if not isinstance(token, str) or not token:
                raise ConfigError("agent token must be a non-empty string")
            if isinstance(spec, dict):
                owner = spec.get("owner") or spec.get("tenant")
                if spec.get("owner") and spec.get("tenant") \
                        and spec["owner"] != spec["tenant"]:
                    raise ConfigError("agent owner and tenant must agree")
            else:
                owner = spec
            if not isinstance(owner, str) or not _OWNER_RE.match(owner):
                raise ConfigError(f"invalid agent owner id: {owner!r}")
            agent_tokens[token] = owner
            agent_token_specs[token] = {
                "owner": owner,
                **_scope_spec(spec, AGENT_SCOPES, "agent token")}
        self.agent_tokens = agent_tokens
        self.agent_token_specs = agent_token_specs
        # Agent signing secrets: owner -> secret, or owner ->
        # {secret, session_id, scopes, expires_at}.
        agent_secrets, agent_secret_specs = {}, {}
        for owner, spec in (self.agent_secrets or {}).items():
            secret = spec.get("secret") if isinstance(spec, dict) else spec
            if not _OWNER_RE.match(str(owner)) \
                    or not isinstance(secret, str) or len(secret) < 16:
                raise ConfigError(
                    "agent_secrets must map owner id -> secret "
                    "(>= 16 chars)")
            agent_secrets[owner] = secret
            agent_secret_specs[owner] = {
                "owner": owner,
                **_scope_spec(spec, AGENT_SCOPES, "agent secret")}
        self.agent_secrets = agent_secrets
        self.agent_secret_specs = agent_secret_specs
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
            resend_api_key=(env.get("RESEND_API_KEY") or "").strip(),
            resend_from_email=(env.get("RESEND_FROM_EMAIL") or "").strip(),
            resend_from_name=(env.get("RESEND_FROM_NAME") or "").strip(),
            redis_url=(env.get("REDIS_URL") or "").strip(),
            admin_emails=tuple(e.strip().lower() for e in
                               (env.get("ADMIN_EMAILS") or "").split(",")
                               if e.strip()),
        )

    @property
    def auth_configured(self) -> bool:
        return bool(self.tokens or self.principals or self.agent_tokens
                    or self.agent_secrets)

    @property
    def email_configured(self) -> bool:
        return EmailSender(self.resend_api_key, self.resend_from_email,
                           self.resend_from_name).configured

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
        if kind not in _STORE_KINDS or not _ID_RE.match(record_id):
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
        deleted = {kind: 0 for kind in _KINDS + ("participant_consents",)}
        for kind in _KINDS + ("participant_consents",):
            directory = self._owner_dir(owner) / kind
            if not directory.is_dir():
                continue
            for path in sorted(directory.glob("*.json.enc")):
                try:
                    envelope = json.loads(path.read_text(encoding="utf-8"))
                    created = datetime.fromisoformat(envelope["created_at"])
                except Exception:
                    continue  # never delete what we cannot date
                if created >= cutoff:
                    continue
                # Never retention-delete a live session or an active,
                # unexpired consent out from under a meeting.
                record=self.get(owner,kind,path.name.split(".")[0])
                if kind=="sessions" and record and (record.get("status") or "created") in LIVE_SESSION_STATUSES:
                    continue
                if kind in ("consents","participant_consents") and record and record.get("status")=="active":
                    exp=_parse_datetime(record.get("expires_at")) if record.get("expires_at") else None
                    if exp is None or exp>_utcnow():
                        continue
                if self.delete(owner, kind, path.name.split(".")[0]):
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
        self.cache = Cache(config.redis_url)
        self._rate: dict = {}
        self._rate_lock = threading.Lock()
        # "METHOD /route/template" -> {status-as-str: count}; in-process
        # only, reset on restart (documented in README).
        self._metrics: dict = {}
        self._metrics_lock = threading.Lock()
        saas_db = config.data_dir / "saas.sqlite3"
        try:
            config.data_dir.mkdir(parents=True, exist_ok=True)
            self.saas = SaaSService(str(saas_db), admin_emails=config.admin_emails or None, health_provider=self._health_snapshot, email_sender=EmailSender(
                config.resend_api_key, config.resend_from_email,
                config.resend_from_name))
            try:
                saas_db.chmod(0o600)
            except OSError:
                pass
        except Exception as exc:
            # Never silently fall back to in-memory SaaS data (C03):
            # startup/readiness must fail so operators see it.
            raise ConfigError(
                "SaaS database unavailable; refusing in-memory fallback"
            ) from exc

    def _health_snapshot(self) -> dict:
        try:
            with self.saas.lock:
                self.saas.db.execute("SELECT 1 FROM schema_migrations LIMIT 1").fetchone()
            db_ok=True
        except Exception:
            db_ok=False
        return {"status": "ok" if db_ok else "degraded", "database_ok": db_ok, "service": "ai-twin-backend",
                "auth_configured": self.config.auth_configured,
                "storage_configured": self.store is not None,
                "livekit_configured": self._mint is not None,
                "email_configured": self.config.email_configured,
                "cache_backend": self.cache.backend}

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
    @staticmethod
    def _expired(expires_at) -> bool:
        if not expires_at:
            return False
        parsed = _parse_datetime(expires_at)
        return parsed is None or parsed <= _utcnow()

    def _authenticate_issued(self, presented: str) -> Principal | None:
        """Scoped expiring issued token (operator/agent) from the store.

        Format ``opt_<tenant>.<token_id>.<secret>`` (``agt_`` for
        agent). Only the SHA-256 of the secret is stored; expiry and
        revocation are checked on every request, so revoking in the
        store takes effect immediately.
        """
        if self.store is None:
            return None
        match = re.fullmatch(
            r"(opt|agt)_([A-Za-z0-9][A-Za-z0-9_.\-]{0,63})"
            r"\.([0-9a-f]{32})\.([A-Za-z0-9_\-]{16,128})", presented)
        if not match:
            return None
        prefix, tenant, token_id, secret = match.groups()
        record = self.store.get(tenant, "issued_tokens", token_id)
        if record is None or record.get("revoked_at") \
                or self._expired(record.get("expires_at")):
            return None
        expected_role = "operator" if prefix == "opt" else AGENT_ROLE
        if record.get("role") != expected_role \
                or record.get("tenant") != tenant:
            return None
        digest = hashlib.sha256(secret.encode("utf-8")).hexdigest()
        if not hmac.compare_digest(digest, str(record.get("token_hash"))):
            return None
        return Principal(
            tenant, expected_role,
            session_id=record.get("session_id"),
            scopes=tuple(record.get("scopes") or ()),
            token_id=token_id, expires_at=record.get("expires_at"))

    def _authenticate_participant(self, presented: str) -> Principal | None:
        """Session-bound participant consent credential.

        Format ``pct_<tenant>.<session_id>.<secret>``; only the
        secret's SHA-256 is kept on the session record. Bound to one
        tenant + one session; expires with the session's consent
        credential expiry when set.
        """
        if self.store is None:
            return None
        match = re.fullmatch(
            r"pct_([A-Za-z0-9][A-Za-z0-9_.\-]{0,63})"
            r"\.([0-9a-f]{32})\.([A-Za-z0-9_\-]{16,128})", presented)
        if not match:
            return None
        tenant, session_id, secret = match.groups()
        session = self.store.get(tenant, "sessions", session_id)
        if session is None or self._expired(
                session.get("participant_credential_expires_at")):
            return None
        digest = hashlib.sha256(secret.encode("utf-8")).hexdigest()
        if not hmac.compare_digest(
                digest,
                str(session.get("participant_credential_hash") or "")):
            return None
        return Principal(tenant, PARTICIPANT_ROLE, session_id=session_id)

    def _authenticate(self, headers: dict, *, method: str = "",
                      path: str = "", body: bytes = b"") -> Principal | None:
        """Resolve the caller to a Principal, or None (401).

        Human bearer tokens: legacy ``tokens`` -> owner role,
        ``principals`` -> explicit RBAC role (optionally session/
        scope/expiry narrowed). Issued scoped expiring operator/agent
        tokens and the participant consent credential resolve against
        the encrypted store (hash + expiry + revocation checked every
        request). Agent credential: its own bearer token (optionally
        session/tenant-scoped and expiring), or an HMAC signature
        (X-Agent-Signature / X-Agent-Timestamp). Static comparisons
        run without early exit.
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
                _matches=[]
                for token, token_owner in self.config.tokens.items():
                    if hmac.compare_digest(presented_bytes,
                                           str(token).encode("utf-8")):
                        _matches.append(Principal(token_owner, "owner"))
                for token, spec in self.config.principals.items():
                    if hmac.compare_digest(presented_bytes,
                                           str(token).encode("utf-8")) \
                            and not self._expired(spec.get("expires_at")):
                        _matches.append(Principal(
                            spec["owner"], spec["role"],
                            session_id=spec.get("session_id"),
                            scopes=tuple(spec.get("scopes") or ()),
                            expires_at=spec.get("expires_at")))
                for token, token_owner in self.config.agent_tokens.items():
                    if hmac.compare_digest(presented_bytes,
                                           str(token).encode("utf-8")):
                        spec = self.config.agent_token_specs.get(token, {})
                        if not self._expired(spec.get("expires_at")):
                            _matches.append(Principal(
                                token_owner, AGENT_ROLE,
                                session_id=spec.get("session_id"),
                                scopes=tuple(spec.get("scopes") or ()),
                                expires_at=spec.get("expires_at")))
                # Ambiguous credential (same token configured for
                # multiple principals/roles) fails closed.
                _uniq={(m.owner,m.role,m.session_id,m.scopes) for m in _matches}
                if len(_uniq)==1:
                    principal=_matches[0]
                elif len(_uniq)>1:
                    return None
                if principal is None:
                    principal = self._authenticate_issued(presented) \
                        or self._authenticate_participant(presented)
        if principal is None and self.config.agent_secrets:
            signed_owner = verify_agent_signature(
                self.config.agent_secrets, headers, method=method,
                path=path, body=body)
            if signed_owner is not None:
                spec = self.config.agent_secret_specs.get(signed_owner, {})
                if not self._expired(spec.get("expires_at")):
                    principal = Principal(
                        signed_owner, AGENT_ROLE,
                        session_id=spec.get("session_id"),
                        scopes=tuple(spec.get("scopes") or ()),
                        expires_at=spec.get("expires_at"))
        return principal

    def _rate_limited(self, owner: str) -> bool:
        limit = self.config.rate_limit_per_minute
        if limit <= 0:
            return False
        window = int(time.time() // 60)
        distributed = self.cache.incr_window("rate", f"{owner}:{window}", 70)
        if distributed is not None:
            return distributed > limit
        with self._rate_lock:
            key = (owner, window)
            self._rate = {k: v for k, v in self._rate.items() if k[1] == window}
            count = self._rate.get(key, 0) + 1
            self._rate[key] = count
            return count > limit

    # -- routing -----------------------------------------------------------
    def handle(self, method: str, raw_path: str, headers: dict,
               body: bytes = b"") -> tuple:
        started = time.time()
        status, payload = self._handle(method, raw_path, headers, body)
        self.record_metric(method, raw_path, status)
        request_id = uuid.uuid4().hex
        try:
            user_id = ""
            header = headers.get("authorization") or headers.get("Authorization") or ""
            if isinstance(header, str) and header.lower().startswith("bearer "):
                user = self.saas._user(header[7:].strip())
                user_id = (user or {}).get("id", "")
            parts = [x for x in urlparse(raw_path).path.split("/") if x]
            workspace_id = ""
            if len(parts) >= 4 and parts[:3] == ["v1", "saas", "workspaces"]:
                candidate = parts[3]
                if user_id and self.saas._member_role(candidate, user_id):
                    workspace_id = candidate
            client_raw = str(headers.get("x-client-id")
                             or headers.get("X-Client-Id") or "")
            client_id = (hashlib.sha256(client_raw.encode()).hexdigest()[:16]
                         if client_raw else "")
            self.saas.admin.record_api(
                method, route_template(raw_path), status,
                (time.time() - started) * 1000, user_id=user_id,
                workspace_id=workspace_id, client_id=client_id,
                error=(payload.get("error", "") if isinstance(payload, dict) else ""))
        except Exception:
            pass
        if isinstance(payload, dict) and status >= 400:
            payload = {**payload, "request_id": request_id}
        return status, payload

    def _handle(self, method: str, raw_path: str, headers: dict,
                body: bytes = b"") -> tuple:
        path = urlparse(raw_path).path.rstrip("/") or "/"
        if method == "GET" and path == "/health":
            try:
                self.saas.db.execute("SELECT 1").fetchone()
                db_ok=True
            except Exception:
                db_ok=False
            return (200 if db_ok else 503), {
                "database_configured": db_ok, "database_ok": db_ok,
                "status": "ok" if db_ok else "degraded",
                "service": "ai-twin-backend",
                "auth_configured": self.config.auth_configured,
                "agent_credential_configured": bool(
                    self.config.agent_tokens or self.config.agent_secrets),
                "storage_configured": self.store is not None,
                "livekit_configured": self._mint is not None,
                "email_configured": self.config.email_configured,
                "cache_backend": self.cache.backend,
                "deploy_sha": (os.environ.get("AI_TWIN_DEPLOY_SHA","").strip().lower()
                               if re.fullmatch(r"[0-9a-f]{7,64}", os.environ.get("AI_TWIN_DEPLOY_SHA","").strip().lower()) else None),
            }
        if path == "/v1/saas" or path.startswith("/v1/saas/"):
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
            header = headers.get("authorization") or headers.get("Authorization") or ""
            token = header[7:].strip() if header.lower().startswith("bearer ") else ""
            # Per-user (hashed token) or per-client/IP bucket, never one
            # global bucket shared by every SaaS user (H04).
            identity = ""
            if token:
                identity = "saas:user:" + hashlib.sha256(
                    token.encode()).hexdigest()[:24]
            else:
                # X-Forwarded-For / X-Client-Id are spoofable: only
                # trust them behind an explicitly trusted proxy.
                # Otherwise bucket by the real remote address the
                # HTTP handler injects (never client-supplied).
                if os.environ.get("BACKEND_TRUST_PROXY")=="1":
                    client = str(headers.get("x-forwarded-for")
                                 or headers.get("X-Forwarded-For")
                                 or headers.get("x-remote-addr") or "anon")
                else:
                    client = str(headers.get("x-remote-addr") or "anon")
                identity = "saas:client:" + hashlib.sha256(
                    client.split(",")[0].strip().encode()).hexdigest()[:24]
            # Dual bucket: rotating tokens from one IP and one token
            # from rotating IPs are both bounded (evasion resistant).
            client_ip = str(headers.get("x-remote-addr") or "anon")
            ip_identity = "saas:ip:" + hashlib.sha256(client_ip.encode()).hexdigest()[:24]
            parts = [x for x in path.split("/") if x][2:]
            # Signed provider webhooks are exempt from the user bucket
            # (signature + idempotency are the control; dropping retries
            # loses payment state). Everything else dual-buckets, and
            # both buckets always count (no short-circuit evasion).
            is_webhook = len(parts) >= 2 and parts[:2] == ["billing", "webhook"]
            limited_user = self._rate_limited(identity)
            limited_ip = self._rate_limited(ip_identity)
            # Webhooks are rate-limited by IP BEFORE signature checks
            # (unauthenticated flood protection); verified provider
            # retries fit easily under the per-minute cap.
            if is_webhook and limited_ip:
                return 429, {"error": "rate limit exceeded", "retry_after_seconds": 60}
            if not is_webhook and (limited_user or limited_ip):
                return 429, {"error": "rate limit exceeded", "retry_after_seconds": 60}
            try:
                hdrs = {str(k).lower(): v for k, v in headers.items()}
                hdrs["_query"] = {k: v[0] for k, v in
                                  parse_qs(urlparse(raw_path).query).items()}
                return self.saas.handle(method, parts, payload, token=token,
                                        headers=hdrs, raw_body=body)
            except Exception:
                log_structured("internal_error", method=method, path=route_template(raw_path), status=500)
                return 500, {"error": "internal error"}
        if not self.config.auth_configured:
            return 503, {"error": "backend auth is not configured"}
        principal = self._authenticate(headers, method=method, path=path,
                                       body=body)
        if principal is None:
            return 401, {"error": "unauthorized"}
        owner = principal.owner
        if self._rate_limited(f"{owner}:{principal.role}"):
            return 429, {"error": "rate limit exceeded", "retry_after_seconds": 60}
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
                           path=route_template(raw_path), status=500)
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
        elif principal.is_participant:
            if not participant_can(method, parts, principal.session_id):
                return 403, {"error": "participant credential cannot "
                                      "access this resource"}
        else:
            minimum = required_role(method, parts)
            if minimum is not None and not principal.has_role(minimum):
                return 403, {"error": f"requires {minimum} role or above",
                             "role": principal.role}
        # Issued-token scopes (static principals carry none).
        if not principal.has_scope(required_scope(method, parts)):
            return 403, {"error": "token scope does not allow this "
                                  "operation",
                         "required_scope": required_scope(method, parts)}
        # Session binding: a session-scoped credential (issued
        # operator token, agent credential, participant) may only
        # touch its own session of its own tenant.
        if principal.session_id:
            route_session = parts[2] if len(parts) >= 3 \
                and parts[:2] == ["v1", "sessions"] else None
            body_session = payload.get("session_id") \
                if isinstance(payload, dict) else None
            if route_session is not None \
                    and route_session != principal.session_id:
                return 403, {"error": "credential is scoped to a "
                                      "different session"}
            if route_session is None and body_session is not None \
                    and body_session != principal.session_id:
                return 403, {"error": "credential is scoped to a "
                                      "different session"}
            if route_session is None and body_session is None \
                    and principal.is_agent \
                    and parts[:2] == ["v1", "notes"]:
                return 403, {"error": "session-scoped agent credential "
                                      "must name its session_id"}
            # No list/tenant-wide reads for a session-scoped token:
            # only its session's routes, or a body naming its session.
            if route_session is None and body_session is None \
                    and not principal.is_participant:
                return 403, {"error": "credential is scoped to one "
                                      "session"}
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
                # _commit: consent-expiry enforcement must persist
                # even though the triggering request is rejected.
                commit = isinstance(result, dict) \
                    and result.pop("_commit", False)
                if status >= 400 and not commit:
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

    def _notify(self, owner, kind, session_id=""):
        if self.store is None: return
        try:
            today = _iso(_utcnow())[:10]
            for existing in self.store.list(owner, "notifications"):
                if existing.get("type") == kind and existing.get("session_id") == (session_id or None) and str(existing.get("created_at",""))[:10] == today:
                    return
            self.store.put(owner, "notifications", build_notification(kind, session_id))
        except Exception: pass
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
            cached = self.cache.get("openapi", "v1")
            if cached is None:
                cached = build_openapi_spec()
                self.cache.set("openapi", "v1", cached, 3600)
            return 200, cached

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
                blocked = self._require_store()
                if blocked:
                    return blocked
                return 200, {"sessions": [
                    self._public_session(s)
                    for s in self.store.list(owner, "sessions")]}
            if len(parts) == 3 and method == "GET":
                blocked = self._require_store()
                if blocked:
                    return blocked
                record = self.store.get(owner, "sessions", parts[2])
                if record is None:
                    return 404, {"error": "not found"}
                return 200, self._public_session(record)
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
            if len(parts) == 4 and parts[3] == "consent-status" \
                    and method == "GET":
                return self._consent_status(principal, parts[2])
            if len(parts) == 4 and parts[3] == "consent-check" \
                    and method == "POST":
                return self._consent_check(principal, parts[2])
            if len(parts) == 4 and parts[3] == "participant-consent" \
                    and method == "POST":
                return self._participant_consent(principal, parts[2],
                                                  payload)
            if len(parts) == 5 and parts[3] == "participant-consent" \
                    and parts[4] == "revoke" and method == "POST":
                return self._participant_consent_revoke(
                    principal, parts[2], payload)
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
            if len(parts) == 4 and parts[3] == "revoke" \
                    and method == "POST":
                return self._revoke_consent(principal, parts[2], payload)
            if len(parts) == 4 and parts[3] == "revocation" \
                    and method == "GET":
                return self._revocation_receipt(principal, parts[2])
            if len(parts) == 5 and parts[3:] == ["revocation", "verify"] \
                    and method == "POST":
                return self._verify_revocation(principal, parts[2],
                                                payload)
            return 405, {"error": "method not allowed"}

        if resource in ("operator-tokens", "agent-tokens"):
            role = "operator" if resource == "operator-tokens" \
                else AGENT_ROLE
            if len(parts) == 2 and method == "POST":
                return self._issue_token(principal, role, payload)
            if len(parts) == 2 and method == "GET":
                return self._list_tokens(principal, role)
            if len(parts) == 3 and method == "DELETE":
                return self._revoke_token(principal, role, parts[2])
            if len(parts) == 4 and parts[3] == "revoke" \
                    and method == "POST":
                return self._revoke_token(principal, role, parts[2])
            return 405, {"error": "method not allowed"}

        if resource == "tenant" or resource == "tenant-config":
            if (resource == "tenant" and parts[2:] == ["config"]) or \
                    (resource == "tenant-config" and len(parts) == 2):
                if method == "GET":
                    return self._get_tenant_config(principal)
                if method in ("PUT", "PATCH", "POST"):
                    return self._put_tenant_config(principal, payload)
                return 405, {"error": "method not allowed"}
            if resource == "tenant" and parts[2:] == ["cost-ledger"]:
                if method == "POST":
                    return self._create_cost_entry(principal, payload)
                if method == "GET":
                    return self._list_cost_ledger(principal)
                return 405, {"error": "method not allowed"}
            if resource == "tenant" \
                    and parts[2:] == ["cost-ledger", "summary"] \
                    and method == "GET":
                return self._cost_ledger_summary(principal)
            return 404, {"error": "not found"}

        if resource == "cost-ledger":
            if len(parts) == 2 and method == "POST":
                return self._create_cost_entry(principal, payload)
            if len(parts) == 2 and method == "GET":
                return self._list_cost_ledger(principal)
            if parts[2:] == ["summary"] and method == "GET":
                return self._cost_ledger_summary(principal)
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

        if resource == "notifications":
            blocked = self._require_store()
            if blocked: return blocked
            if len(parts) == 2 and method == "GET":
                items = sorted(self.store.list(owner, "notifications"), key=lambda x: x.get("created_at",""), reverse=True)
                return 200, {"notifications": items[:100], "unread": sum(1 for x in items if not x.get("read"))}
            if parts[2:] == ["read-all"] and method == "POST":
                count = 0
                for item in self.store.list(owner, "notifications"):
                    if not item.get("read"):
                        self.store.put(owner, "notifications", {**item, "read": True}); count += 1
                return 200, {"marked_read": count}
            if len(parts) == 4 and parts[3] == "read" and method == "POST":
                item = self.store.get(owner, "notifications", parts[2])
                if item is None: return 404, {"error": "not found"}
                saved = self.store.put(owner, "notifications", {**item, "read": True})
                return 200, saved
            if len(parts) == 3 and method == "DELETE":
                if not self.store.delete(owner, "notifications", parts[2]): return 404, {"error": "not found"}
                return 200, {"deleted": True, "id": parts[2]}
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
    @staticmethod
    def _public_session(record: dict) -> dict:
        """Session record without credential material."""
        return {k: v for k, v in record.items()
                if k != "participant_credential_hash"}

    @staticmethod
    def _sync_ack(session: dict) -> dict:
        """Keep the legacy aggregate in step with the split states.

        Takeover (control) and consent-revocation acknowledgements are
        independent: acking one must never clear the other.
        ``agent_ack_required`` remains as their OR for older clients.
        """
        session["takeover_ack_required"] = bool(
            session.get("takeover_ack_required"))
        session["revocation_ack_required"] = bool(
            session.get("revocation_ack_required"))
        session["control_ack_required"] = \
            session["takeover_ack_required"]
        session["agent_ack_required"] = (
            session["takeover_ack_required"]
            or session["revocation_ack_required"])
        return session

    @classmethod
    def _ack_fields(cls, session: dict) -> dict:
        cls._sync_ack(session)
        return {
            "agent_ack_required": session["agent_ack_required"],
            "takeover_ack_required": session["takeover_ack_required"],
            "control_ack_required": session["takeover_ack_required"],
            "revocation_ack_required":
                session["revocation_ack_required"],
            "pending_control_command_id":
                session.get("pending_control_command_id"),
            "pending_revocation_command_id":
                session.get("pending_revocation_command_id"),
        }

    def _revocation_proof(self, owner: str, consent: dict) -> str:
        """HMAC proof over the revocation receipt (verifiable later
        via POST /v1/consents/{id}/revocation/verify; the key never
        leaves the backend)."""
        key = self.config.encryption_key or b""
        canonical = "|".join([
            owner, str(consent.get("id")), str(consent.get("subject")),
            str(consent.get("status")), str(consent.get("revoked_at")),
            str(consent.get("revocation_id") or "")])
        return hmac.new(
            hashlib.sha256(b"revocation-proof:" + key).digest(),
            canonical.encode("utf-8"), hashlib.sha256).hexdigest()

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
            if parsed is None or parsed > _utcnow()+timedelta(days=366):
                return 400, {"error": "expires_at must be an ISO-8601 datetime within 366 days"}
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

    def _revoke_consent(self, principal: Principal, consent_id: str,
                        payload: dict | None = None,
                        force_session_id: str | None = None):
        """Unified revocation (P0), one transaction.

        Revoking a grant terminates every linked live session
        (created/consented/active/paused) unless another active,
        unexpired grant still covers the subject with meeting+notes
        (a participant revoking their own session always terminates
        that session). Each terminated session gets a unique
        ``command_id`` in its ``consent_revoked`` event and
        ``revocation_ack_required`` set — independently of any
        pending takeover ack; only the agent credential can post the
        ``consent_revocation_ack`` carrying that exact command_id.
        Re-revoke is idempotent, emits no duplicate events, and
        returns the same verifiable receipt.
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
            reason = str((payload or {}).get("reason") or "")[:200]
            record = self.store.put(owner, "consents", {
                **record, "status": "revoked", "revoked_at": now,
                "revocation_id": uuid.uuid4().hex,
                "revoked_by_role": principal.role,
                "revocation_reason": reason or None,
                "version": int(record.get("version") or 1) + 1})
            subject = record.get("subject")
            still_covered = self._active_consent(owner, subject) is not None
            for session in self.store.list(owner, "sessions"):
                linked = session.get("consent_id") == consent_id or (
                    not session.get("consent_id")
                    and session.get("consent_subject") == subject)
                current = session.get("status") or "created"
                if not linked or current not in LIVE_SESSION_STATUSES:
                    continue
                if still_covered and session["id"] != force_session_id:
                    continue
                command_id = uuid.uuid4().hex
                updated = self._sync_ack({
                    **session, "status": "terminated",
                    "termination_reason": "consent_revoked",
                    "consent_revoked_at": now,
                    "revocation_ack_required": True,
                    "pending_revocation_command_id": command_id,
                    "updated_at": now,
                    "version": int(session.get("version") or 1) + 1})
                self.store.put(owner, "sessions", updated)
                self.store.put(owner, "events", {
                    "session_id": session["id"],
                    "type": CONSENT_REVOKED_EVENT_TYPE,
                    "command_id": command_id,
                    "payload": {
                        "consent_id": consent_id,
                        "consent_subject": subject,
                        "previous_status": current,
                        "action": "terminated",
                        "command_id": command_id,
                        "requires_agent_ack": True,
                        "ack_event_type":
                            CONSENT_REVOCATION_ACK_EVENT_TYPE,
                    }})
                affected.append({"session_id": session["id"],
                                 "previous_status": current,
                                 "status": "terminated",
                                 "command_id": command_id})
            self._audit(principal, "consent.revoked", "consents",
                        consent_id,
                        {"sessions_terminated": len(affected),
                         "still_covered": still_covered})
        receipt = self._revocation_receipt_body(owner, record)
        return 200, {"revoked": True, "id": record["id"],
                     "consent_id": record["id"],
                     "subject": record.get("subject"),
                     "consent_subject": record.get("subject"),
                     "status": "revoked",
                     "revoked_at": record.get("revoked_at"),
                     "affected_sessions": affected,
                     "agent_ack_required": bool(affected),
                     "revocation_ack_required": bool(affected),
                     "receipt": receipt, **receipt}

    def _revocation_receipt_body(self, owner: str, record: dict) -> dict:
        return {
            "revocation_id": record.get("revocation_id"),
            "consent_id": record.get("id"),
            "subject": record.get("subject"),
            "status": record.get("status"),
            "revoked_at": record.get("revoked_at"),
            "revoked_by_role": record.get("revoked_by_role"),
            "proof": (self._revocation_proof(owner, record)
                      if record.get("status") == "revoked" else None),
        }

    def _revocation_receipt(self, principal: Principal, consent_id: str):
        blocked = self._require_store()
        if blocked:
            return blocked
        record = self.store.get(principal.owner, "consents", consent_id)
        if record is None:
            return 404, {"error": "not found"}
        body = self._revocation_receipt_body(principal.owner, record)
        return 200, {**body, "revoked": record.get("status") == "revoked",
                     "receipt": body}

    def _verify_revocation(self, principal: Principal, consent_id: str,
                           payload: dict):
        blocked = self._require_store()
        if blocked:
            return blocked
        record = self.store.get(principal.owner, "consents", consent_id)
        if record is None:
            return 404, {"error": "not found"}
        receipt = payload.get("receipt") \
            if isinstance(payload.get("receipt"), dict) else payload
        expected = self._revocation_receipt_body(principal.owner, record)
        valid = record.get("status") == "revoked" and all(
            hmac.compare_digest(str(receipt.get(field) or ""),
                                str(expected.get(field) or ""))
            for field in ("revocation_id", "consent_id", "subject",
                          "status", "revoked_at", "proof"))
        return 200, {"valid": bool(valid), "revoked": bool(valid),
                     "consent_id": consent_id}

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

    def _session_consent_state(self, owner: str, session: dict):
        """Authoritative consent state for one session.

        Returns ``(state, consent_record_or_None)`` where state is
        active|expired|revoked|insufficient_scope|missing. The
        session's bound consent_id is authoritative; a different
        grant for the same subject only counts when it is active
        (mirroring revocation's still-covered rule), never to revive
        an expired bound grant silently — expiry of the bound grant
        with no other active grant is ``expired``.
        """
        consent_id = session.get("consent_id")
        record = self.store.get(owner, "consents", consent_id) \
            if isinstance(consent_id, str) else None
        if record is not None and self._consent_is_active(record):
            return "active", record
        covering = self._active_consent(
            owner, session.get("consent_subject"))
        if covering is not None:
            return "active", covering
        if record is None:
            return "missing", None
        if record.get("status") == "revoked":
            return "revoked", record
        if not REQUIRED_SESSION_SCOPES.issubset(
                set(record.get("scopes") or [])):
            return "insufficient_scope", record
        if record.get("expires_at") is not None and self._expired(
                record.get("expires_at")):
            return "expired", record
        return "missing", record

    def _enforce_session_consent(self, principal: Principal,
                                 session: dict):
        """Terminate a live session whose consent is no longer active.

        Emits consent_expired/consent_revoked with a unique command_id
        and sets revocation_ack_required (takeover ack untouched).
        Returns (state, session, command_id_or_None); a no-op for
        active consent or already-terminal sessions.
        """
        owner = principal.owner
        state, record = self._session_consent_state(owner, session)
        current = session.get("status") or "created"
        if state == "active" or current not in LIVE_SESSION_STATUSES:
            return state, session, None
        now = _iso(_utcnow())
        command_id = uuid.uuid4().hex
        event_type = CONSENT_EXPIRED_EVENT_TYPE if state == "expired" \
            else CONSENT_REVOKED_EVENT_TYPE
        updated = self._sync_ack({
            **session, "status": "terminated",
            "termination_reason": f"consent_{state}",
            "consent_revoked_at": now,
            "revocation_ack_required": True,
            "pending_revocation_command_id": command_id,
            "updated_at": now,
            "version": int(session.get("version") or 1) + 1})
        saved = self.store.put(owner, "sessions", updated)
        self.store.put(owner, "events", {
            "session_id": session["id"], "type": event_type,
            "command_id": command_id,
            "payload": {
                "consent_id": (record or {}).get("id")
                or session.get("consent_id"),
                "consent_subject": session.get("consent_subject"),
                "previous_status": current, "action": "terminated",
                "consent_state": state, "command_id": command_id,
                "requires_agent_ack": True,
                "ack_event_type": CONSENT_REVOCATION_ACK_EVENT_TYPE,
            }})
        self._audit(principal, f"consent.{state}_enforced", "sessions",
                    session["id"], {"from": current})
        return state, saved, command_id

    def _consent_status_body(self, principal: Principal,
                             session: dict, state=None, record=None,
                             command_id=None) -> dict:
        if state is None:
            state, record = self._session_consent_state(
                principal.owner, session)
        return {
            "session_id": session["id"],
            "session_status": session.get("status"),
            "consent_id": (record or {}).get("id")
            or session.get("consent_id"),
            "consent_subject": session.get("consent_subject"),
            "consent_status": state,
            "active": state == "active",
            "expired": state == "expired",
            "revoked": state == "revoked",
            "scopes": (record or {}).get("scopes"),
            "expires_at": (record or {}).get("expires_at"),
            "checked_at": _iso(_utcnow()),
            "command_id": command_id,
            **self._ack_fields(dict(session)),
        }

    def _consent_status(self, principal: Principal, session_id: str):
        """GET consent-status: authoritative, read-only."""
        blocked = self._require_store()
        if blocked:
            return blocked
        session = self.store.get(principal.owner, "sessions", session_id)
        if session is None:
            return 404, {"error": "session not found"}
        return 200, self._consent_status_body(principal, session)

    def _consent_check(self, principal: Principal, session_id: str):
        """POST consent-check: authoritative check + enforcement.

        Expired/revoked/missing consent terminates a live session and
        emits the ack-bound command event; active consent is a no-op.
        """
        blocked = self._require_store()
        if blocked:
            return blocked
        session = self.store.get(principal.owner, "sessions", session_id)
        if session is None:
            return 404, {"error": "session not found"}
        state, session, command_id = self._enforce_session_consent(
            principal, session)
        _, record = self._session_consent_state(principal.owner, session)
        body = self._consent_status_body(
            principal, session, state=state, record=record,
            command_id=command_id)
        body["enforced"] = command_id is not None
        return 200, body

    def _participant_consent(self, principal: Principal,
                             session_id: str, payload: dict):
        """POST participant-consent: the participant grants consent.

        Authenticated either by the session-bound participant
        credential (verifiable: hash-checked against the session) or
        by an operator+ recording a verified grant. Creates a real
        consent grant bound to this session and makes it the
        session's authoritative consent. ``action: revoke`` delegates
        to the revoke handler.
        """
        if str(payload.get("action") or "grant").lower() == "revoke":
            return self._participant_consent_revoke(
                principal, session_id, payload)
        owner = principal.owner
        blocked = self._require_store()
        if blocked:
            return blocked
        session = self.store.get(owner, "sessions", session_id)
        if session is None:
            return 404, {"error": "session not found"}
        if (session.get("status") or "created") in (
                "completed", "terminated"):
            return 409, {"error": "session is "
                                  f"{session.get('status')}"}
        subject = payload.get("subject") \
            or payload.get("consent_subject") \
            or session.get("consent_subject")
        if not isinstance(subject, str) or not subject.strip() \
                or len(subject.strip()) > 200:
            return 400, {"error": "subject is required (max 200 chars)"}
        if principal.is_participant \
                and subject.strip() != session.get("consent_subject"):
            return 403, {"error": "participant credential is bound to "
                                  "the session consent subject"}
        scopes = payload.get("scopes", list(CONSENT_SCOPES))
        if not isinstance(scopes, list) or not scopes or any(
                not isinstance(s, str) or s not in CONSENT_SCOPES
                for s in scopes):
            return 400, {"error": "scopes must be a non-empty subset of "
                                  f"{list(CONSENT_SCOPES)}"}
        scopes = list(dict.fromkeys(scopes))
        if not REQUIRED_SESSION_SCOPES.issubset(set(scopes)):
            return 400, {"error": "participant consent must cover meeting and notes scopes"}
        expires_at = payload.get("expires_at")
        if expires_at is not None:
            parsed = _parse_datetime(expires_at)
            if parsed is None or parsed <= _utcnow() or parsed > _utcnow()+timedelta(days=366):
                return 400, {"error": "expires_at must be a future "
                                      "ISO-8601 datetime within 366 days"}
            expires_at = _iso(parsed)
        now = _iso(_utcnow())
        method = "participant_credential" if principal.is_participant \
            else "operator_recorded"
        consent = self.store.put(owner, "consents", {
            "subject": subject.strip(),
            "consent_subject": subject.strip(),
            "scopes": scopes, "status": "active", "verified": True,
            "granted_at": now, "expires_at": expires_at,
            "revoked_at": None, "version": 1,
            "source": "participant", "session_id": session_id,
            "verification_method": method,
        })
        self.store.put(owner, "participant_consents", {
            "session_id": session_id, "consent_id": consent["id"],
            "subject": subject.strip(), "scopes": scopes,
            "status": "active", "granted_at": now,
            "expires_at": expires_at, "verification_method": method,
        })
        session = self.store.put(owner, "sessions", {
            **session, "consent_id": consent["id"],
            "consent_subject": subject.strip(),
            "participant_consent_status": "granted",
            "participant_consent_at": now,
            "updated_at": now,
            "version": int(session.get("version") or 1) + 1})
        self._audit(principal, "participant_consent.granted",
                    "consents", consent["id"],
                    {"method": method, "scopes": ",".join(scopes)})
        return 201, {
            "consent_id": consent["id"], "id": consent["id"],
            "session_id": session_id, "subject": subject.strip(),
            "consent_subject": subject.strip(), "scopes": scopes,
            "status": "active", "granted_at": now,
            "expires_at": expires_at, "verification_method": method,
            "session_status": session.get("status"),
        }

    def _participant_consent_revoke(self, principal: Principal,
                                    session_id: str, payload: dict):
        """POST participant-consent/revoke: verifiable revocation.

        The participant credential (or operator+) revokes the
        session's bound consent; the session terminates even if
        another grant covers the subject, and the response carries
        the HMAC-verifiable receipt.
        """
        owner = principal.owner
        blocked = self._require_store()
        if blocked:
            return blocked
        session = self.store.get(owner, "sessions", session_id)
        if session is None:
            return 404, {"error": "session not found"}
        consent_id = payload.get("consent_id") \
            or session.get("consent_id")
        if not isinstance(consent_id, str) \
                or not _ID_RE.match(consent_id):
            return 404, {"error": "consent not found"}
        consent = self.store.get(owner, "consents", consent_id)
        if consent is None or (
                consent.get("session_id") not in (None, session_id)
                and session.get("consent_id") != consent_id):
            return 404, {"error": "consent not found"}
        status, body = self._revoke_consent(
            principal, consent_id, payload,
            force_session_id=session_id)
        if status == 200:
            session = self.store.get(owner, "sessions", session_id)
            if session is not None:
                self.store.put(owner, "sessions", {
                    **session,
                    "participant_consent_status": "revoked",
                    "updated_at": _iso(_utcnow()),
                    "version": int(session.get("version") or 1) + 1})
            body = {**body, "session_id": session_id,
                    "verification_method":
                        "participant_credential"
                        if principal.is_participant
                        else "operator_recorded"}
        return status, body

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
        # Session-bound participant consent credential: returned once,
        # only its hash is stored. Lets the participant grant/revoke
        # consent verifiably for exactly this tenant+session.
        participant_secret = _secrets.token_urlsafe(32)
        participant_credential = (
            f"pct_{owner}.{session_id}.{participant_secret}")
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
            "takeover_ack_required": False,
            "control_ack_required": False,
            "revocation_ack_required": False,
            "pending_control_command_id": None,
            "pending_revocation_command_id": None,
            "participant_consent_status": "pending",
            "participant_credential_hash": hashlib.sha256(
                participant_secret.encode("utf-8")).hexdigest(),
            "participant_credential_expires_at": _iso(
                _utcnow() + timedelta(days=7)),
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
            "participant_consent_token": participant_credential,
            "participant_consent_expires_at":
                record["participant_credential_expires_at"],
            "expires_in_seconds": ttl,
            "disclosure": DISCLOSURE_TEXT,
            "created_at": record["created_at"],
            **self._ack_fields(dict(record)),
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
        # Authoritative consent check: expired/revoked consent can
        # never (re)activate; enforcement terminates the session and
        # persists even though this request is rejected (_commit).
        if target == "active":
            state, session, command_id = self._enforce_session_consent(
                principal, session)
            if state != "active":
                return 409, {
                    "error": f"consent is {state}; session terminated",
                    "status": session.get("status"),
                    "consent_status": state, "command_id": command_id,
                    **self._ack_fields(dict(session)), "_commit": True}
            current = session.get("status") or current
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
        if target == "completed": self._notify(owner, "session_completed", session_id)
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

        Operator-only (security.required_role). Every command gets a
        unique ``command_id``; the agent's ``control_ack`` must carry
        exactly that id. ``takeover_ack_required`` is independent of
        ``revocation_ack_required``. acknowledged=True means the
        backend recorded it; agent_acknowledged stays False until the
        bound ack arrives — never claim the agent stopped before
        that. An ``idempotency_key`` replay returns the original
        command instead of issuing a second one.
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
        idempotency_key = payload.get("idempotency_key")
        if idempotency_key is not None:
            if not isinstance(idempotency_key, str) \
                    or not idempotency_key.strip() \
                    or len(idempotency_key) > 200:
                return 400, {"error": "idempotency_key must be a "
                                      "string (max 200 chars)"}
            for existing in self.store.list(owner, "events"):
                if existing.get("session_id") == session_id \
                        and existing.get("idempotency_key") \
                        == idempotency_key:
                    if existing.get("type") != mapping[action][0]:
                        return 409, {"error": "idempotency_key already "
                                              "used for a different "
                                              "command"}
                    return 200, {
                        "acknowledged": True, "action": action,
                        "command_id": existing.get("command_id"),
                        "state": session.get("status"),
                        "status": session.get("status"),
                        "agent_acknowledged": not session.get(
                            "takeover_ack_required"),
                        "session_id": session_id,
                        "deduplicated": True,
                        **self._ack_fields(dict(session))}
        event_type, target = mapping[action]
        current = session.get("status") or "created"
        if action == "resume":
            state, session, command_id = self._enforce_session_consent(
                principal, session)
            if state != "active":
                return 409, {
                    "error": f"consent is {state}; cannot resume",
                    "status": session.get("status"),
                    "consent_status": state, "command_id": command_id,
                    "acknowledged": False,
                    **self._ack_fields(dict(session)), "_commit": True}
            current = session.get("status") or current
        if target == "active" and not session.get("disclosure_given"):
            return 409, {"error": "cannot resume before disclosure "
                                  "playback is confirmed",
                         "status": current, "acknowledged": False}
        if current in ("completed", "terminated") \
                and action != "emergency_stop":
            return 409, {"error": f"session is {current}",
                         "status": current, "acknowledged": False}
        command_id = uuid.uuid4().hex
        event = {"session_id": session_id, "type": event_type,
                 "command_id": command_id,
                 "payload": {
                     "source": str(payload.get("source", "studio"))[:64],
                     "action": action, "command_id": command_id,
                     "requires_agent_ack": True,
                     "ack_event_type": CONTROL_ACK_EVENT_TYPE},
                 "actor_role": principal.role}
        if idempotency_key:
            event["idempotency_key"] = idempotency_key
        self.store.put(owner, "events", event)
        # Control-driven status: takeover pauses from any live state,
        # resume activates from paused, emergency_stop terminates
        # from anywhere (incl. already terminated: the agent must
        # still ack that it stopped).
        new_status = current
        if action == "takeover" and current in LIVE_SESSION_STATUSES:
            new_status = "paused"
        elif action == "resume" and current == "paused":
            new_status = "active"
        elif action == "emergency_stop" and current != "completed":
            new_status = "terminated"
        session = self.store.put(owner, "sessions", self._sync_ack({
            **session, "status": new_status,
            "control_action": action,
            "takeover_ack_required": True,
            "pending_control_command_id": command_id,
            "updated_at": _iso(_utcnow()),
            "version": int(session.get("version") or 1) + 1}))
        if action in ("takeover", "emergency_stop"):
            self._notify(owner, "takeover_requested" if action == "takeover" else "emergency_stop", session_id)
        self._audit(principal, f"control.{action}", "sessions",
                    session_id,
                    {"from": current, "to": session.get("status")})
        return 200, {"acknowledged": True, "action": action,
                     "command_id": command_id,
                     "state": session.get("status"),
                     "status": session.get("status"),
                     "agent_acknowledged": False,
                     "session_id": session_id,
                     **self._ack_fields(dict(session))}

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
        exported = {kind: self.store.list(owner, kind)
                    for kind in _KINDS}
        exported["sessions"] = [self._public_session(s)
                                for s in exported["sessions"]]
        return 200, {"exported_at": _iso(_utcnow()), **exported}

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
        # P0: disclosure confirmation and ack events are agent-only.
        # Owner/admin/operator/member credentials are rejected outright,
        # and nothing is recorded for a rejected attempt.
        if event_type in AGENT_ONLY_EVENT_TYPES and not principal.is_agent:
            return 403, {"error": f"{event_type} requires the agent "
                                  "credential"}
        if event_type in BACKEND_ONLY_EVENT_TYPES:
            return 403, {"error": f"{event_type} is emitted by the "
                                  "backend, not posted"}
        # Server-side event idempotency: a replayed key returns the
        # original event with no duplicate side effects; the same key
        # with a different type/payload is a conflict.
        idempotency_key = payload.get("idempotency_key") \
            or payload.get("client_event_id") \
            or event_payload.get("idempotency_key")
        if idempotency_key is not None:
            if not isinstance(idempotency_key, str) \
                    or not idempotency_key.strip() \
                    or len(idempotency_key) > 200:
                return 400, {"error": "idempotency_key must be a "
                                      "string (max 200 chars)"}
        payload_hash = hashlib.sha256(json.dumps(
            event_payload, sort_keys=True,
            separators=(",", ":")).encode("utf-8")).hexdigest()
        if idempotency_key:
            for existing in self.store.list(owner, "events"):
                if existing.get("session_id") == session_id \
                        and existing.get("idempotency_key") \
                        == idempotency_key:
                    if existing.get("type") != event_type \
                            or existing.get("payload_hash") \
                            not in (None, payload_hash):
                        return 409, {"error": "idempotency_key already "
                                              "used for a different "
                                              "event"}
                    return 200, {
                        "id": existing["id"],
                        "session_id": session_id, "type": event_type,
                        "created_at": existing["created_at"],
                        "status": session.get("status"),
                        "deduplicated": True,
                        **self._ack_fields(dict(session))}
        command_id = payload.get("command_id") \
            or event_payload.get("command_id")
        ack_category = None
        if event_type in (CONTROL_ACK_EVENT_TYPE,
                          TAKEOVER_ACK_EVENT_TYPE):
            ack_category = "control"
        elif event_type == CONSENT_REVOCATION_ACK_EVENT_TYPE:
            ack_category = "revocation"
        if ack_category is not None:
            # Ack events are bound to the unique command they ack:
            # missing/mismatched command_id changes and records
            # nothing. Re-acking the last acked command is an
            # idempotent replay.
            if not isinstance(command_id, str) or not command_id:
                return 400, {"error": f"{event_type} requires the "
                                      "command_id of the pending "
                                      "command"}
            pending = session.get(
                f"pending_{ack_category}_command_id")
            last_acked = session.get(
                f"last_{ack_category}_acked_command_id")
            if command_id != pending:
                if command_id == last_acked and pending is None:
                    return 200, {
                        "session_id": session_id, "type": event_type,
                        "command_id": command_id,
                        "status": session.get("status"),
                        "acknowledged": True, "deduplicated": True,
                        **self._ack_fields(dict(session))}
                return 409, {"error": "command_id does not match the "
                                      f"pending {ack_category} command",
                             "status": session.get("status"),
                             **self._ack_fields(dict(session))}
        consent_state = None
        if event_type == DISCLOSURE_EVENT_TYPE:
            # Authoritative expiry check before activation.
            consent_state, session, _cmd = \
                self._enforce_session_consent(principal, session)
        event_record = {
            "session_id": session_id, "type": event_type,
            "payload": event_payload, "payload_hash": payload_hash,
            "actor_role": principal.role,
        }
        if idempotency_key:
            event_record["idempotency_key"] = idempotency_key
        if command_id:
            event_record["command_id"] = command_id
        record = self.store.put(owner, "events", event_record)
        response = {"id": record["id"], "session_id": session_id,
                    "type": event_type,
                    "created_at": record["created_at"]}
        if event_type == DISCLOSURE_EVENT_TYPE:
            # Agent-confirmed playback: mark given and go active from
            # created/consented, atomically with the event above. An
            # already active/paused session keeps its status; a
            # terminal session is never resurrected (event still
            # recorded). Expired/revoked consent never activates.
            current = session.get("status") or "created"
            if current not in ("completed", "terminated") \
                    and consent_state == "active":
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
            response["consent_status"] = consent_state
            response["disclosure_given"] = bool(
                session.get("disclosure_given"))
            response["disclosure_confirmed_at"] = session.get(
                "disclosure_confirmed_at")
        elif ack_category is not None:
            now = _iso(_utcnow())
            updated = {**session,
                       f"pending_{ack_category}_command_id": None,
                       f"last_{ack_category}_acked_command_id":
                           command_id,
                       "updated_at": now,
                       "version": int(session.get("version") or 1) + 1}
            if ack_category == "control":
                updated["takeover_ack_required"] = False
                updated["control_acked_at"] = now
                updated["takeover_acked_at"] = now
            else:
                updated["revocation_ack_required"] = False
                updated["consent_revocation_acked_at"] = now
            session = self.store.put(
                owner, "sessions", self._sync_ack(updated))
            self._audit(
                principal,
                "consent.revocation_ack" if ack_category == "revocation"
                else "control.ack", "sessions", session_id)
            response["status"] = session.get("status")
            response["command_id"] = command_id
            response["acknowledged"] = True
            response.update(self._ack_fields(dict(session)))
        return 201, response

    # -- issued tokens / tenant config / cost ledger ----------------------
    def _issue_token(self, principal: Principal, role: str,
                     payload: dict):
        """Issue a scoped, expiring operator/agent token (admin+).

        Plaintext is returned once; only its SHA-256 is stored, with
        tenant, optional session binding, scopes, expiry and
        revocation state checked on every request. Agent tokens must
        name a session (session/tenant-scoped by construction).
        """
        owner = principal.owner
        blocked = self._require_store()
        if blocked:
            return blocked
        ttl = payload.get("ttl_seconds",
                          DEFAULT_ISSUED_TOKEN_TTL_SECONDS)
        if isinstance(ttl, bool) or not isinstance(ttl, int) \
                or not MIN_ISSUED_TOKEN_TTL_SECONDS <= ttl \
                <= MAX_ISSUED_TOKEN_TTL_SECONDS:
            return 400, {"error": "ttl_seconds must be an integer "
                                  f"{MIN_ISSUED_TOKEN_TTL_SECONDS}.."
                                  f"{MAX_ISSUED_TOKEN_TTL_SECONDS}"}
        session_id = payload.get("session_id")
        if role == AGENT_ROLE and not session_id:
            return 400, {"error": "agent tokens must be scoped to a "
                                  "session_id"}
        if session_id is not None:
            if not isinstance(session_id, str) \
                    or self.store.get(owner, "sessions",
                                      session_id) is None:
                return 404, {"error": "session not found"}
        allowed = OPERATOR_SCOPES if role == "operator" else AGENT_SCOPES
        scopes = payload.get("scopes")
        if scopes is None:
            scopes = (["control", "sessions:read", "events:write",
                       "consent:read"] if role == "operator"
                      else list(AGENT_SCOPES))
        if not isinstance(scopes, list) or not scopes or any(
                s not in allowed for s in scopes):
            return 400, {"error": f"scopes must be a non-empty subset "
                                  f"of {list(allowed)}"}
        scopes = list(dict.fromkeys(scopes))
        label = payload.get("label") or ""
        if not isinstance(label, str) or len(label) > 100:
            return 400, {"error": "label must be a string (max 100)"}
        active=[r for r in self.store.list(owner,"issued_tokens") if r.get("role")==role and not r.get("revoked_at") and not self._expired(r.get("expires_at"))]
        if len(active)>=20:
            return 429, {"error": "active token quota reached; revoke unused tokens"}
        token_id = uuid.uuid4().hex
        secret = _secrets.token_urlsafe(32)
        prefix = "opt" if role == "operator" else "agt"
        expires_at = _iso(_utcnow() + timedelta(seconds=ttl))
        record = self.store.put(owner, "issued_tokens", {
            "id": token_id, "tenant": owner, "role": role,
            "session_id": session_id, "scopes": scopes,
            "label": label, "expires_at": expires_at,
            "revoked_at": None,
            "token_hash": hashlib.sha256(
                secret.encode("utf-8")).hexdigest(),
            "issued_by_role": principal.role,
        })
        self._audit(principal, f"{role}_token.issued", "issued_tokens",
                    token_id, {"scopes": ",".join(scopes),
                               "ttl_seconds": ttl})
        return 201, {
            "token": f"{prefix}_{owner}.{token_id}.{secret}",
            "token_id": token_id, "id": token_id, "role": role,
            "tenant": owner, "session_id": session_id,
            "scopes": scopes, "label": label,
            "expires_at": expires_at, "expires_in_seconds": ttl,
            "created_at": record["created_at"],
        }

    @staticmethod
    def _public_token(record: dict) -> dict:
        return {k: record.get(k) for k in (
            "id", "tenant", "role", "session_id", "scopes", "label",
            "expires_at", "revoked_at", "created_at", "issued_by_role")}

    def _list_tokens(self, principal: Principal, role: str):
        blocked = self._require_store()
        if blocked:
            return blocked
        tokens = [self._public_token(r) for r in self.store.list(
            principal.owner, "issued_tokens") if r.get("role") == role]
        key = "operator_tokens" if role == "operator" else "agent_tokens"
        return 200, {key: tokens, "tokens": tokens}

    def _revoke_token(self, principal: Principal, role: str,
                      token_id: str):
        """Revoke an issued token; effective on the next request."""
        owner = principal.owner
        blocked = self._require_store()
        if blocked:
            return blocked
        record = self.store.get(owner, "issued_tokens", token_id)
        if record is None or record.get("role") != role:
            return 404, {"error": "token not found"}
        if not record.get("revoked_at"):
            record = self.store.put(owner, "issued_tokens", {
                **record, "revoked_at": _iso(_utcnow())})
            self._audit(principal, f"{role}_token.revoked",
                        "issued_tokens", token_id)
        return 200, {"revoked": True, **self._public_token(record),
                     "token_id": token_id}

    def _tenant_config_record(self, owner: str) -> dict:
        config_id = hashlib.sha256(owner.encode("utf-8")).hexdigest()[:32]
        record = self.store.get(owner, "tenant_config", config_id)
        defaults = {
            "id": config_id, "tenant": owner, "tenant_id": owner,
            "display_name": "", "disclosure_text": DISCLOSURE_TEXT,
            "retention_days": self.config.retention_days,
            "token_ttl_seconds": self.config.token_ttl_seconds,
            "currency": "INR", "monthly_budget_inr": None,
            "version": 0,
        }
        return {**defaults, **(record or {})}

    def _get_tenant_config(self, principal: Principal):
        blocked = self._require_store()
        if blocked:
            return blocked
        return 200, {"config": self._tenant_config_record(principal.owner),
                     **self._tenant_config_record(principal.owner)}

    def _put_tenant_config(self, principal: Principal, payload: dict):
        """Per-tenant config (admin+), whitelist-validated."""
        owner = principal.owner
        blocked = self._require_store()
        if blocked:
            return blocked
        current = self._tenant_config_record(owner)
        updates = {}
        if "display_name" in payload:
            value = payload["display_name"]
            if not isinstance(value, str) or len(value) > 100:
                return 400, {"error": "display_name max 100 chars"}
            updates["display_name"] = value
        if "disclosure_text" in payload:
            value = payload["disclosure_text"]
            if not isinstance(value, str) or not value.strip() \
                    or len(value) > 500:
                return 400, {"error": "disclosure_text required "
                                      "(max 500 chars)"}
            updates["disclosure_text"] = value
        for field_name, low, high in (
                ("retention_days", 1, 365),
                ("token_ttl_seconds", 60, MAX_TOKEN_TTL_SECONDS)):
            if field_name in payload:
                value = payload[field_name]
                if isinstance(value, bool) \
                        or not isinstance(value, int) \
                        or not low <= value <= high:
                    return 400, {"error": f"{field_name} must be an "
                                          f"integer {low}..{high}"}
                updates[field_name] = value
        if "monthly_budget_inr" in payload:
            value = payload["monthly_budget_inr"]
            if value is not None and (
                    isinstance(value, bool)
                    or not isinstance(value, (int, float))
                    or value < 0 or value != value
                    or value in (float("inf"), float("-inf"))):
                return 400, {"error": "monthly_budget_inr must be a "
                                      "non-negative number or null"}
            updates["monthly_budget_inr"] = value
        if "currency" in payload:
            if payload["currency"] != "INR":
                return 400, {"error": "currency must be INR"}
            updates["currency"] = "INR"
        unknown = set(payload) - {
            "display_name", "disclosure_text", "retention_days",
            "token_ttl_seconds", "monthly_budget_inr", "currency"}
        if unknown:
            return 400, {"error": f"unknown config fields: "
                                  f"{sorted(unknown)}"}
        record = self.store.put(owner, "tenant_config", {
            **current, **updates, "tenant": owner, "tenant_id": owner,
            "updated_at": _iso(_utcnow()),
            "version": int(current.get("version") or 0) + 1})
        self._audit(principal, "tenant_config.updated",
                    "tenant_config", record["id"],
                    {"fields": ",".join(sorted(updates))})
        return 200, {"config": record, **record}

    def _create_cost_entry(self, principal: Principal, payload: dict):
        """Append-only per-tenant cost ledger entry (operator+).

        Amounts are stored as integer paise to avoid float drift.
        """
        owner = principal.owner
        blocked = self._require_store()
        if blocked:
            return blocked
        if "amount_paise" in payload:
            paise = payload["amount_paise"]
            if isinstance(paise, bool) or not isinstance(paise, int) \
                    or paise < 0:
                return 400, {"error": "amount_paise must be a "
                                      "non-negative integer"}
        elif "amount_inr" in payload or "amount" in payload:
            amount = payload.get("amount_inr", payload.get("amount"))
            if isinstance(amount, bool) \
                    or not isinstance(amount, (int, float)) \
                    or amount < 0 or amount != amount \
                    or amount in (float("inf"), float("-inf")):
                return 400, {"error": "amount_inr must be a "
                                      "non-negative number"}
            paise = int((Decimal(str(amount)) * 100).quantize(
                Decimal("1"), rounding=ROUND_HALF_UP))
        else:
            return 400, {"error": "amount_inr or amount_paise is "
                                  "required"}
        category = payload.get("category") or "other"
        if not isinstance(category, str) or not category.strip() \
                or len(category) > 64:
            return 400, {"error": "category max 64 chars"}
        description = payload.get("description") or ""
        if not isinstance(description, str) or len(description) > 500:
            return 400, {"error": "description max 500 chars"}
        session_id = payload.get("session_id")
        if session_id is not None and (
                not isinstance(session_id, str)
                or self.store.get(owner, "sessions", session_id) is None):
            return 404, {"error": "session not found"}
        quantity = payload.get("quantity")
        if quantity is not None and (
                isinstance(quantity, bool)
                or not isinstance(quantity, (int, float))
                or quantity < 0):
            return 400, {"error": "quantity must be non-negative"}
        idempotency_key = payload.get("idempotency_key")
        if idempotency_key is not None:
            if not isinstance(idempotency_key, str) \
                    or len(idempotency_key) > 200:
                return 400, {"error": "idempotency_key max 200 chars"}
            for existing in self.store.list(owner, "cost_ledger"):
                if existing.get("idempotency_key") == idempotency_key:
                    return 200, {**existing, "deduplicated": True}
        record = self.store.put(owner, "cost_ledger", {
            "tenant": owner, "category": category.strip(),
            "description": description, "session_id": session_id,
            "amount_paise": paise, "amount_inr": paise / 100,
            "currency": "INR", "quantity": quantity,
            "unit": str(payload.get("unit") or "")[:32] or None,
            "idempotency_key": idempotency_key,
            "recorded_by_role": principal.role,
        })
        self._audit(principal, "cost_ledger.created", "cost_ledger",
                    record["id"], {"amount_paise": paise,
                                   "category": category.strip()})
        return 201, record

    def _list_cost_ledger(self, principal: Principal):
        blocked = self._require_store()
        if blocked:
            return blocked
        entries = self.store.list(principal.owner, "cost_ledger")
        return 200, {"entries": entries, "cost_ledger": entries,
                     "total_paise": sum(e.get("amount_paise") or 0
                                        for e in entries)}

    def _cost_ledger_summary(self, principal: Principal):
        blocked = self._require_store()
        if blocked:
            return blocked
        entries = self.store.list(principal.owner, "cost_ledger")
        by_category: dict = {}
        for entry in entries:
            bucket = by_category.setdefault(
                entry.get("category") or "other",
                {"entries": 0, "total_paise": 0})
            bucket["entries"] += 1
            bucket["total_paise"] += entry.get("amount_paise") or 0
        for bucket in by_category.values():
            bucket["total_inr"] = bucket["total_paise"] / 100
        total_paise = sum(e.get("amount_paise") or 0 for e in entries)
        budget = self._tenant_config_record(
            principal.owner).get("monthly_budget_inr")
        return 200, {
            "tenant": principal.owner, "entries": len(entries),
            "total_paise": total_paise, "total_inr": total_paise / 100,
            "currency": "INR", "by_category": by_category,
            "monthly_budget_inr": budget,
            "remaining_budget_inr": (
                None if budget is None
                else round(budget - total_paise / 100, 2)),
        }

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
                else json.dumps(payload, separators=(",", ":")).encode("utf-8")
            encoding = None
            if len(data) >= 1024 and "gzip" in (self.headers.get("Accept-Encoding") or ""):
                data = gzip.compress(data, compresslevel=6); encoding = "gzip"
            self.send_response(status)
            if payload is not None:
                self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            if encoding:
                self.send_header("Content-Encoding", encoding)
                self.send_header("Vary", "Accept-Encoding, Origin")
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
            log_structured("http_request", method=method, path=route_template(self.path),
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
                        "http_request", method=method, path=route_template(self.path),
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
            headers.pop("x-remote-addr", None)
            headers["x-remote-addr"] = str(self.client_address[0]) if self.client_address else "anon"
            status, payload = app.handle(method, self.path, headers, body)
            log_structured("http_request", method=method, path=route_template(self.path),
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
