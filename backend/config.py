"""Standalone backend configuration and credential/origin validation."""
from __future__ import annotations

import base64
import json
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlparse

try:
    from .saas import EmailSender
    from .security import AGENT_SCOPES, OPERATOR_SCOPES, ROLES
    from .store import _ID_RE, _parse_datetime, _iso
except ImportError:  # direct module invocation
    from saas import EmailSender
    from security import AGENT_SCOPES, OPERATOR_SCOPES, ROLES
    from store import _ID_RE, _parse_datetime, _iso

DEFAULT_TOKEN_TTL_SECONDS = 600
MAX_TOKEN_TTL_SECONDS = 3600
DEFAULT_RETENTION_DAYS = 30
DEFAULT_CORS_ORIGINS = ("http://localhost:4173", "http://127.0.0.1:4173")
_OWNER_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.\-]{0,63}$")


class ConfigError(RuntimeError):
    pass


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


