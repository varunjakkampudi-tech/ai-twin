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

import contextlib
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
from datetime import datetime, timedelta, timezone
from http.server import ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

try:  # package import (backend.app) and direct-module import both work
    from .config import (BackendConfig, ConfigError, normalize_origin, parse_cors_origins,
                         load_encryption_key, DEFAULT_TOKEN_TTL_SECONDS, MAX_TOKEN_TTL_SECONDS,
                         DEFAULT_RETENTION_DAYS, DEFAULT_CORS_ORIGINS, _OWNER_RE)
    from .consent_operations import (ConsentOperations, CONSENT_SCOPES, REQUIRED_SESSION_SCOPES,
                                     CONSENT_REVOKED_EVENT_TYPE, CONSENT_EXPIRED_EVENT_TYPE,
                                     CONSENT_REVOCATION_ACK_EVENT_TYPE)
    from .tenant_operations import (TenantOperations, DISCLOSURE_TEXT, MIN_ISSUED_TOKEN_TTL_SECONDS,
                                    MAX_ISSUED_TOKEN_TTL_SECONDS, DEFAULT_ISSUED_TOKEN_TTL_SECONDS)
    from .http_transport import (MAX_BODY_BYTES, SOCKET_TIMEOUT_SECONDS, route_template,
                                 format_structured_log, log_structured, validate_framing, make_handler)
    from .audit import AuditTrail
    from .cache import Cache
    from .notifications import build as build_notification
    from .saas import EmailSender, SaaSService
    from .store import (EncryptedStore, LIVE_SESSION_STATUSES, _ID_RE, _KINDS, _STORE_KINDS,
                        _iso, _parse_datetime, _utcnow)
    from .openapi import build_openapi_spec
    from .security import (AGENT_ROLE, AGENT_SCOPES, OPERATOR_SCOPES,
                           PARTICIPANT_ROLE, ROLES, SECURITY_HEADERS,
                           Principal, agent_can, participant_can,
                           required_role, required_scope,
                           sign_agent_request, verify_agent_signature)
except ImportError:  # pragma: no cover
    from config import (BackendConfig, ConfigError, normalize_origin, parse_cors_origins,
                        load_encryption_key, DEFAULT_TOKEN_TTL_SECONDS, MAX_TOKEN_TTL_SECONDS,
                        DEFAULT_RETENTION_DAYS, DEFAULT_CORS_ORIGINS, _OWNER_RE)
    from consent_operations import (ConsentOperations, CONSENT_SCOPES, REQUIRED_SESSION_SCOPES,
                                     CONSENT_REVOKED_EVENT_TYPE, CONSENT_EXPIRED_EVENT_TYPE,
                                     CONSENT_REVOCATION_ACK_EVENT_TYPE)
    from tenant_operations import (TenantOperations, DISCLOSURE_TEXT, MIN_ISSUED_TOKEN_TTL_SECONDS,
                                    MAX_ISSUED_TOKEN_TTL_SECONDS, DEFAULT_ISSUED_TOKEN_TTL_SECONDS)
    from http_transport import (MAX_BODY_BYTES, SOCKET_TIMEOUT_SECONDS, route_template,
                                 format_structured_log, log_structured, validate_framing, make_handler)
    from audit import AuditTrail
    from cache import Cache
    from notifications import build as build_notification
    from saas import EmailSender, SaaSService
    from store import (EncryptedStore, LIVE_SESSION_STATUSES, _ID_RE, _KINDS, _STORE_KINDS,
                       _iso, _parse_datetime, _utcnow)
    from openapi import build_openapi_spec
    from security import (AGENT_ROLE, AGENT_SCOPES, OPERATOR_SCOPES,
                          PARTICIPANT_ROLE, ROLES, SECURITY_HEADERS,
                          Principal, agent_can, participant_can,
                          required_role, required_scope,
                          sign_agent_request, verify_agent_signature)

MAX_TEXT_CHARS = 20_000
_EVENT_TYPE_RE = re.compile(r"^[a-z][a-z0-9_.\-]{0,63}$")
# _KINDS/_STORE_KINDS/_ID_RE: defined in backend/store.py, re-exported above.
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
CORS_ALLOW_METHODS = ("GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS")
CORS_ALLOW_HEADERS = ("Authorization", "Content-Type")


class _RollbackRequest(Exception):
    """Internal: abort the write transaction, return this response."""

    def __init__(self, status, result):
        super().__init__(status)
        self.status = status
        self.result = result


# _utcnow/_iso/_parse_datetime: defined in backend/store.py, re-exported above.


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


class BackendApp(ConsentOperations, TenantOperations):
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
        except Exception as exc:
            log_structured("telemetry_record_failed",
                           error_type=type(exc).__name__)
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
        except Exception as exc:
            log_structured("notification_dedupe_failed",
                           error_type=type(exc).__name__)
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
            except Exception as exc:
                log_structured("calendar_prebrief_failed",
                               error_type=type(exc).__name__)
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
