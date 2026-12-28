"""Platform services: OIDC hooks, tenant provider keys, pilot invites,
provider cost reconciliation (audit 2026-12-28).

Pure service classes, stdlib-first, no network, no secrets, no spend.
Nothing here talks to a live identity provider, payment provider or
email sender: every external step is an injected interface whose
default is fail-closed.

* OIDC: provider config validation, authorization URL with PKCE
  (S256) + state + nonce, single-use expiring callback state, and
  claim validation/mapping. The code exchange itself is an injected
  callable; without one the callback raises instead of succeeding.
  A production exchanger MUST verify the ID-token signature against
  the provider JWKS before returning claims -- this module validates
  iss/aud/exp/iat/nbf/nonce/sub on the claims it is handed, it does
  not (and must not pretend to) verify signatures itself.
* Tenant provider keys: AES-256-GCM via ``cryptography`` when
  available, fail-closed otherwise. The master key is read only from
  a named environment variable, never accepted as a literal argument
  in normal use, and plaintext keys are never stored or logged.
* Pilot invitations: waitlist with approval states and a quota,
  invite codes stored only as hashes, single-use, expiring.
* Cost reconciliation: ingested provider usage rows compared with
  the modelled COGS of INR 5.60/minute, variance and alert threshold.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import logging
import os
import re
import secrets
import time
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from urllib.parse import urlencode, urlparse

log = logging.getLogger("ai-twin-backend")
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
MODELLED_COGS_INR_PER_MINUTE = Decimal("5.60")
DEFAULT_MASTER_KEY_ENV = "AI_TWIN_TENANT_KEY_ENCRYPTION_KEY"


class PlatformError(Exception):
    """Base error; messages never contain secret material."""


class ValidationError(PlatformError):
    pass


class ConfigurationError(PlatformError):
    pass


class NotConfiguredError(ConfigurationError):
    """A required external interface/key is absent: fail closed."""


class AuthenticationError(PlatformError):
    pass


class QuotaExceededError(PlatformError):
    pass


def _b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _sha256_hex(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


# ---------------------------------------------------------------- OIDC

@dataclass(frozen=True)
class OIDCProviderConfig:
    name: str
    issuer: str
    authorization_endpoint: str
    token_endpoint: str
    client_id: str
    redirect_uri: str
    scopes: tuple = ("openid", "email", "profile")
    jwks_uri: str = ""

    def validate(self) -> "OIDCProviderConfig":
        if not SLUG_RE.match(self.name or ""):
            raise ValidationError("provider name must be a slug")
        if not (self.client_id or "").strip():
            raise ValidationError("client_id is required")
        for label, url in (("issuer", self.issuer),
                           ("authorization_endpoint",
                            self.authorization_endpoint),
                           ("token_endpoint", self.token_endpoint),
                           ("redirect_uri", self.redirect_uri),
                           ("jwks_uri", self.jwks_uri)):
            if label == "jwks_uri" and not url:
                continue
            _validate_https_url(label, url)
        if "openid" not in self.scopes:
            raise ValidationError("scopes must include 'openid'")
        if len(set(self.scopes)) != len(self.scopes) or \
                any(not re.match(r"^[A-Za-z0-9_.\-:]+$", s or "")
                    for s in self.scopes):
            raise ValidationError("scopes must be unique scope tokens")
        return self


def _validate_https_url(label: str, url: str) -> None:
    parsed = urlparse(url or "")
    local = parsed.hostname in ("localhost", "127.0.0.1", "::1")
    if parsed.scheme != "https" and not (local and parsed.scheme == "http"):
        raise ValidationError(f"{label} must be an https URL")
    if not parsed.hostname or parsed.username or parsed.password \
            or parsed.fragment:
        raise ValidationError(f"{label} is not a valid endpoint URL")


@dataclass(frozen=True)
class AccountIdentity:
    """Stable account identity mapped from verified OIDC claims."""
    account_id: str          # deterministic from issuer + subject
    provider: str
    subject: str
    email: str | None        # only when the IdP verified it
    email_verified: bool
    display_name: str
    groups: tuple = ()


@dataclass(frozen=True)
class AuthorizationRequest:
    provider: str
    url: str
    state: str
    nonce: str
    code_verifier: str       # server-side only; never sent to browser
    code_challenge: str
    expires_at: float


@dataclass
class _PendingAuthorization:
    provider: str
    nonce: str
    code_verifier: str
    expires_at: float


class OIDCService:
    """Authorization-code + PKCE flow hooks with fail-closed exchange.

    ``code_exchanger`` is ``callable(config, code, code_verifier) ->
    claims dict`` (or a token response containing ``claims`` /
    ``id_token_claims``). It owns the token-endpoint call and ID-token
    signature verification. Without it, callbacks always fail.
    """

    def __init__(self, providers=(), code_exchanger=None,
                 state_ttl=600, clock_skew=60, clock=time.time):
        self._providers = {}
        self._pending = {}   # sha256(state) -> _PendingAuthorization
        self.code_exchanger = code_exchanger
        self.state_ttl = state_ttl
        self.clock_skew = clock_skew
        self.clock = clock
        for config in providers:
            self.register_provider(config)

    def register_provider(self, config: OIDCProviderConfig) -> None:
        config.validate()
        if config.name in self._providers:
            raise ValidationError(f"duplicate OIDC provider: {config.name}")
        self._providers[config.name] = config

    def provider_names(self) -> tuple:
        return tuple(sorted(self._providers))

    def _config(self, provider: str) -> OIDCProviderConfig:
        config = self._providers.get(provider)
        if config is None:
            raise NotConfiguredError(f"OIDC provider not configured: "
                                     f"{provider}")
        return config

    def begin_authorization(self, provider: str,
                            login_hint: str = "") -> AuthorizationRequest:
        config = self._config(provider)
        verifier = _b64url(secrets.token_bytes(64))  # 86 chars, RFC 7636
        challenge = _b64url(hashlib.sha256(verifier.encode()).digest())
        state, nonce = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
        expires_at = self.clock() + self.state_ttl
        self._pending[_sha256_hex(state)] = _PendingAuthorization(
            provider, nonce, verifier, expires_at)
        params = {
            "response_type": "code",
            "client_id": config.client_id,
            "redirect_uri": config.redirect_uri,
            "scope": " ".join(config.scopes),
            "state": state,
            "nonce": nonce,
            "code_challenge": challenge,
            "code_challenge_method": "S256",
        }
        if login_hint:
            if not EMAIL_RE.match(login_hint.strip().lower()):
                raise ValidationError("login_hint must be an email address")
            params["login_hint"] = login_hint.strip().lower()
        sep = "&" if "?" in config.authorization_endpoint else "?"
        return AuthorizationRequest(
            provider, config.authorization_endpoint + sep
            + urlencode(params), state, nonce, verifier, challenge,
            expires_at)

    def handle_callback(self, provider: str, code: str,
                        state: str) -> AccountIdentity:
        config = self._config(provider)
        # State is single-use: consumed on every callback attempt.
        pending = self._pending.pop(_sha256_hex(state or ""), None)
        if pending is None or pending.provider != provider:
            raise AuthenticationError("unknown or reused state")
        if pending.expires_at < self.clock():
            raise AuthenticationError("authorization state expired")
        if not (code or "").strip():
            raise AuthenticationError("authorization code missing")
        if self.code_exchanger is None:
            raise NotConfiguredError(
                "OIDC code exchange not configured (no live IdP); "
                "refusing to authenticate")
        result = self.code_exchanger(config, code, pending.code_verifier)
        claims = result
        if isinstance(result, dict):
            claims = result.get("claims") or result.get("id_token_claims") \
                or result
        if not isinstance(claims, dict):
            raise AuthenticationError("code exchange returned no claims")
        self.validate_claims(config, claims, expected_nonce=pending.nonce)
        return self.map_claims(config, claims)

    def validate_claims(self, config: OIDCProviderConfig, claims: dict,
                        expected_nonce: str) -> None:
        now = self.clock()
        if claims.get("iss") != config.issuer:
            raise AuthenticationError("issuer mismatch")
        aud = claims.get("aud")
        audiences = aud if isinstance(aud, (list, tuple)) else [aud]
        if config.client_id not in audiences:
            raise AuthenticationError("audience mismatch")
        if len(audiences) > 1 and claims.get("azp") != config.client_id:
            raise AuthenticationError("authorized party mismatch")
        if not str(claims.get("sub") or "").strip():
            raise AuthenticationError("subject claim missing")
        nonce = str(claims.get("nonce") or "")
        if not nonce or not hmac.compare_digest(nonce, expected_nonce):
            raise AuthenticationError("nonce mismatch")
        try:
            exp = float(claims["exp"])
            iat = float(claims["iat"]) if "iat" in claims else None
            nbf = float(claims["nbf"]) if "nbf" in claims else None
        except (KeyError, TypeError, ValueError):
            raise AuthenticationError("exp/iat/nbf claims invalid") from None
        if exp <= now - self.clock_skew:
            raise AuthenticationError("ID token expired")
        if iat is not None and iat > now + self.clock_skew:
            raise AuthenticationError("ID token issued in the future")
        if nbf is not None and nbf > now + self.clock_skew:
            raise AuthenticationError("ID token not yet valid")

    @staticmethod
    def map_claims(config: OIDCProviderConfig,
                   claims: dict) -> AccountIdentity:
        subject = str(claims.get("sub") or "").strip()
        if not subject:
            raise AuthenticationError("subject claim missing")
        verified = claims.get("email_verified") is True
        raw_email = str(claims.get("email") or "").strip().lower()
        # An unverified email is never trusted as an account identifier.
        email = raw_email if verified and EMAIL_RE.match(raw_email) else None
        groups = claims.get("groups") or ()
        if not isinstance(groups, (list, tuple)):
            groups = ()
        account_id = "oidc_" + _sha256_hex(
            f"{config.issuer}\x00{subject}")[:32]
        return AccountIdentity(
            account_id=account_id, provider=config.name, subject=subject,
            email=email, email_verified=bool(email),
            display_name=str(claims.get("name") or "")[:120],
            groups=tuple(str(g)[:120] for g in groups))


# ------------------------------------------------- tenant provider keys

def mask_secret(plaintext: str) -> str:
    """Masked display: last 4 only, and only for long-enough keys."""
    if len(plaintext) <= 8:
        return "••••••••"
    return "••••••••" + plaintext[-4:]


@dataclass(frozen=True)
class EncryptedProviderKey:
    tenant_id: str
    provider: str
    ciphertext: str          # base64, AES-256-GCM (tag appended)
    nonce: str               # base64, 12 random bytes per encryption
    fingerprint: str         # sha256(plaintext) hex; not reversible
    masked: str
    key_version: int
    encryption_key_id: str   # sha256(master key) prefix; identifies KEK
    algorithm: str = "AES-256-GCM"
    created_at: float = 0.0
    updated_at: float = 0.0

    def public_view(self) -> dict:
        """Safe to show/log: no ciphertext, no plaintext."""
        return {"tenant_id": self.tenant_id, "provider": self.provider,
                "masked": self.masked, "fingerprint": self.fingerprint,
                "key_version": self.key_version,
                "algorithm": self.algorithm,
                "created_at": self.created_at,
                "updated_at": self.updated_at}


class TenantKeyVault:
    """Per-tenant provider API keys encrypted at rest (AES-256-GCM).

    The master (key-encryption) key comes only from the environment
    variable named by ``master_key_env`` (base64/base64url or hex,
    exactly 32 bytes). If ``cryptography`` is unavailable or the
    variable is missing/invalid, every operation fails closed --
    there is no plaintext or home-grown-cipher fallback. Storage is
    an in-memory dict keyed by (tenant, provider); a deployment can
    persist ``EncryptedProviderKey`` rows as-is. Plaintext is never
    stored, returned by list/public views, or put in error messages.
    """

    def __init__(self, master_key_env=DEFAULT_MASTER_KEY_ENV,
                 environ=None, clock=time.time, _cipher_factory=None):
        if not re.match(r"^[A-Z][A-Z0-9_]*$", master_key_env or ""):
            raise ValidationError("master_key_env must be an env var name")
        self.master_key_env = master_key_env
        self._environ = os.environ if environ is None else environ
        self.clock = clock
        self._cipher_factory = _cipher_factory  # test seam only
        self._records = {}   # (tenant_id, provider) -> EncryptedProviderKey

    # -- master key / cipher -------------------------------------------
    def _master_key(self, env_name=None) -> bytes:
        name = env_name or self.master_key_env
        raw = (self._environ.get(name) or "").strip()
        if not raw:
            raise NotConfiguredError(
                f"master key env var {name} is not set; refusing to "
                "store provider keys")
        key = None
        for decoder in (lambda v: base64.urlsafe_b64decode(
                            v + "=" * (-len(v) % 4)),
                        lambda v: bytes.fromhex(v)):
            try:
                key = decoder(raw)
                break
            except Exception as exc:
                # Try the next encoding; the length check below is
                # the fail-closed gate. Never log the key material.
                log.debug("master key decode attempt failed: %s",
                          type(exc).__name__)
                continue
        if key is None or len(key) != 32:
            raise ConfigurationError(
                f"master key in {name} must decode to exactly 32 bytes")
        return key

    def _cipher(self, master_key: bytes):
        if self._cipher_factory is not None:
            factory = self._cipher_factory
            if factory is False:
                raise NotConfiguredError(
                    "cryptography AES-GCM unavailable; refusing to store "
                    "provider keys")
            return factory(master_key)
        try:
            from cryptography.hazmat.primitives.ciphers.aead import AESGCM
        except ImportError:
            raise NotConfiguredError(
                "cryptography AES-GCM unavailable; refusing to store "
                "provider keys") from None
        return AESGCM(master_key)

    @staticmethod
    def _aad(tenant_id, provider, key_version) -> bytes:
        # Binds ciphertext to tenant+provider+version: a row copied to
        # another tenant/provider will not decrypt.
        return f"{tenant_id}\x00{provider}\x00{key_version}".encode()

    @staticmethod
    def _check_ids(tenant_id, provider) -> None:
        if not str(tenant_id or "").strip() or len(str(tenant_id)) > 128:
            raise ValidationError("tenant_id is required")
        if not SLUG_RE.match(provider or ""):
            raise ValidationError("provider must be a slug")

    def _encrypt(self, tenant_id, provider, plaintext, key_version,
                 master_key, created_at) -> EncryptedProviderKey:
        nonce = os.urandom(12)
        ciphertext = self._cipher(master_key).encrypt(
            nonce, plaintext.encode("utf-8"),
            self._aad(tenant_id, provider, key_version))
        now = self.clock()
        return EncryptedProviderKey(
            tenant_id=tenant_id, provider=provider,
            ciphertext=base64.b64encode(ciphertext).decode("ascii"),
            nonce=base64.b64encode(nonce).decode("ascii"),
            fingerprint=_sha256_hex(plaintext),
            masked=mask_secret(plaintext), key_version=key_version,
            encryption_key_id=hashlib.sha256(master_key).hexdigest()[:16],
            created_at=created_at or now, updated_at=now)

    def _decrypt(self, record: EncryptedProviderKey,
                 master_key: bytes) -> str:
        try:
            plaintext = self._cipher(master_key).decrypt(
                base64.b64decode(record.nonce),
                base64.b64decode(record.ciphertext),
                self._aad(record.tenant_id, record.provider,
                          record.key_version))
        except NotConfiguredError:
            raise
        except Exception:
            raise AuthenticationError(
                "provider key decryption failed (wrong master key or "
                "tampered ciphertext)") from None
        return plaintext.decode("utf-8")

    # -- operations ------------------------------------------------------
    def put(self, tenant_id: str, provider: str,
            plaintext: str) -> dict:
        """Store/replace a tenant's provider key; returns public view."""
        self._check_ids(tenant_id, provider)
        if not isinstance(plaintext, str) or not plaintext.strip() \
                or len(plaintext) > 4096:
            raise ValidationError("provider key must be a non-empty string")
        master_key = self._master_key()
        existing = self._records.get((tenant_id, provider))
        record = self._encrypt(
            tenant_id, provider, plaintext,
            (existing.key_version + 1) if existing else 1, master_key,
            existing.created_at if existing else 0.0)
        self._records[(tenant_id, provider)] = record
        return record.public_view()

    def get(self, tenant_id: str, provider: str) -> str:
        """Decrypt for internal provider calls only. Tenant-isolated:
        another tenant's key is indistinguishable from absent."""
        self._check_ids(tenant_id, provider)
        record = self._records.get((tenant_id, provider))
        if record is None:
            raise KeyError("no provider key for this tenant/provider")
        return self._decrypt(record, self._master_key())

    def rotate(self, tenant_id: str, provider: str,
               new_plaintext: str | None = None) -> dict:
        """Rotate a provider key: new secret if given, else re-encrypt
        the same secret under a fresh nonce with a bumped version."""
        self._check_ids(tenant_id, provider)
        existing = self._records.get((tenant_id, provider))
        if existing is None:
            raise KeyError("no provider key for this tenant/provider")
        plaintext = new_plaintext if new_plaintext is not None \
            else self.get(tenant_id, provider)
        return self.put(tenant_id, provider, plaintext)

    def rotate_master_key(self, new_master_key_env: str) -> int:
        """Re-encrypt every record under the master key named by
        ``new_master_key_env``. Atomic: all records are decrypted and
        re-encrypted before any is swapped in."""
        new_key = self._master_key(new_master_key_env)
        old_key = self._master_key()
        rebuilt = {}
        for slot, record in self._records.items():
            plaintext = self._decrypt(record, old_key)
            rebuilt[slot] = self._encrypt(
                record.tenant_id, record.provider, plaintext,
                record.key_version + 1, new_key, record.created_at)
        self._records = rebuilt
        self.master_key_env = new_master_key_env
        return len(rebuilt)

    def list_keys(self, tenant_id: str) -> list:
        return [r.public_view() for (t, _), r in sorted(
            self._records.items()) if t == tenant_id]

    def delete(self, tenant_id: str, provider: str) -> bool:
        return self._records.pop((tenant_id, provider), None) is not None

    def record_for_storage(self, tenant_id: str,
                           provider: str) -> EncryptedProviderKey | None:
        """Ciphertext row for persistence (contains no plaintext)."""
        return self._records.get((tenant_id, provider))


# ------------------------------------------------------- pilot invites

WAITLIST_STATES = ("pending", "approved", "rejected", "redeemed")
INVITE_STATES = ("issued", "redeemed", "expired", "revoked")


@dataclass
class _WaitlistEntry:
    email: str
    display_name: str
    status: str = "pending"
    joined_at: float = 0.0
    decided_at: float | None = None


@dataclass
class _Invite:
    email: str
    code_hash: str
    status: str = "issued"
    issued_at: float = 0.0
    expires_at: float = 0.0
    redeemed_at: float | None = None
    attempts: int = 0


class PilotInviteService:
    """Invitation-only pilot: waitlist -> approval (quota) -> invite
    code (hashed, single-use, expiring) -> redeemed."""

    def __init__(self, quota=25, invite_ttl=7 * 86400, max_attempts=5,
                 clock=time.time):
        if quota < 0:
            raise ValidationError("quota must be >= 0")
        self.quota = quota
        self.invite_ttl = invite_ttl
        self.max_attempts = max_attempts
        self.clock = clock
        self._waitlist = {}  # email -> _WaitlistEntry
        self._invites = {}   # code_hash -> _Invite

    @staticmethod
    def _email(email) -> str:
        email = str(email or "").strip().lower()
        if not EMAIL_RE.match(email):
            raise ValidationError("valid email required")
        return email

    def _used_quota(self) -> int:
        return sum(1 for e in self._waitlist.values()
                   if e.status in ("approved", "redeemed"))

    def join_waitlist(self, email, display_name="") -> dict:
        email = self._email(email)
        entry = self._waitlist.get(email)
        if entry is None:
            entry = _WaitlistEntry(email, str(display_name or "")[:120],
                                   joined_at=self.clock())
            self._waitlist[email] = entry
        elif entry.status == "rejected":  # may re-apply
            entry.status, entry.decided_at = "pending", None
            entry.joined_at = self.clock()
        # pending/approved/redeemed: idempotent, no duplicate slot
        return self._entry_view(entry)

    def _entry_view(self, entry: _WaitlistEntry) -> dict:
        position = None
        if entry.status == "pending":
            pending = sorted((e for e in self._waitlist.values()
                              if e.status == "pending"),
                             key=lambda e: e.joined_at)
            position = [e.email for e in pending].index(entry.email) + 1
        return {"email": entry.email, "status": entry.status,
                "position": position, "joined_at": entry.joined_at}

    def approve(self, email) -> dict:
        email = self._email(email)
        entry = self._waitlist.get(email)
        if entry is None:
            raise KeyError("email is not on the waitlist")
        if entry.status in ("approved", "redeemed"):
            return self._entry_view(entry)  # already counted in quota
        if self._used_quota() >= self.quota:
            raise QuotaExceededError("pilot quota is full")
        entry.status, entry.decided_at = "approved", self.clock()
        return self._entry_view(entry)

    def reject(self, email) -> dict:
        email = self._email(email)
        entry = self._waitlist.get(email)
        if entry is None:
            raise KeyError("email is not on the waitlist")
        if entry.status == "redeemed":
            raise ValidationError("redeemed entries cannot be rejected")
        entry.status, entry.decided_at = "rejected", self.clock()
        self._revoke_active_invites(email)
        return self._entry_view(entry)

    def _revoke_active_invites(self, email) -> None:
        for invite in self._invites.values():
            if invite.email == email and invite.status == "issued":
                invite.status = "revoked"

    def issue_invite(self, email) -> dict:
        """Issue a code for an approved entry. Plaintext code is
        returned exactly once; only its hash is stored. Re-issuing
        revokes the previous active code."""
        email = self._email(email)
        entry = self._waitlist.get(email)
        if entry is None or entry.status != "approved":
            raise ValidationError("only approved waitlist entries "
                                  "can be invited")
        self._revoke_active_invites(email)
        code = "pilot_" + secrets.token_urlsafe(24)
        invite = _Invite(email, _sha256_hex(code), issued_at=self.clock(),
                         expires_at=self.clock() + self.invite_ttl)
        self._invites[invite.code_hash] = invite
        return {"email": email, "invite_code": code,
                "expires_at": invite.expires_at}

    def redeem(self, code, email) -> dict:
        email = self._email(email)
        invite = self._invites.get(_sha256_hex(str(code or "")))
        if invite is None or invite.status in ("revoked", "redeemed"):
            raise AuthenticationError("invite code invalid or already used")
        if invite.expires_at < self.clock():
            invite.status = "expired"
            raise AuthenticationError("invite code expired")
        if invite.attempts >= self.max_attempts:
            invite.status = "revoked"
            raise AuthenticationError("invite code locked after too "
                                      "many attempts")
        if invite.email != email:
            invite.attempts += 1
            raise AuthenticationError("invite code is for another email")
        entry = self._waitlist.get(email)
        if entry is None or entry.status != "approved":
            raise AuthenticationError("waitlist entry is not approved")
        invite.status, invite.redeemed_at = "redeemed", self.clock()
        entry.status = "redeemed"
        return {"email": email, "status": "redeemed",
                "redeemed_at": invite.redeemed_at}

    def summary(self) -> dict:
        counts = {state: 0 for state in WAITLIST_STATES}
        for entry in self._waitlist.values():
            counts[entry.status] += 1
        return {"quota": self.quota, "quota_used": self._used_quota(),
                "quota_remaining": max(0, self.quota - self._used_quota()),
                "waitlist": counts}

    def list_waitlist(self, status=None) -> list:
        if status is not None and status not in WAITLIST_STATES:
            raise ValidationError("unknown waitlist status")
        return [self._entry_view(e) for e in sorted(
            self._waitlist.values(), key=lambda e: e.joined_at)
            if status is None or e.status == status]


# ---------------------------------------------- cost reconciliation

@dataclass(frozen=True)
class UsageRow:
    provider: str
    minutes: Decimal
    charged_inr: Decimal
    tenant_id: str = ""
    period: str = ""
    idempotency_key: str = ""


def _decimal(value, label) -> Decimal:
    try:
        number = Decimal(str(value))
    except (InvalidOperation, ValueError):
        raise ValidationError(f"{label} must be numeric") from None
    if not number.is_finite():
        raise ValidationError(f"{label} must be finite")
    return number


def _money(value: Decimal) -> float:
    return float(value.quantize(Decimal("0.01")))


@dataclass
class _Totals:
    minutes: Decimal = field(default_factory=lambda: Decimal("0"))
    charged_inr: Decimal = field(default_factory=lambda: Decimal("0"))
    rows: int = 0


class CostReconciler:
    """Compare actual provider charges with modelled COGS.

    Modelled cost = minutes x INR 5.60. Variance % is
    (charged - modelled) / modelled x 100; a provider (or the total)
    alerts when |variance %| exceeds ``alert_threshold_pct``.
    """

    def __init__(self, modelled_rate_inr=MODELLED_COGS_INR_PER_MINUTE,
                 alert_threshold_pct=10):
        self.modelled_rate = _decimal(modelled_rate_inr, "modelled rate")
        if self.modelled_rate <= 0:
            raise ValidationError("modelled rate must be positive")
        self.alert_threshold_pct = _decimal(alert_threshold_pct,
                                            "alert threshold")
        if self.alert_threshold_pct < 0:
            raise ValidationError("alert threshold must be >= 0")
        self._by_provider = {}
        self._seen_keys = set()

    @staticmethod
    def _coerce(row) -> UsageRow:
        if isinstance(row, UsageRow):
            data = row
        elif isinstance(row, dict):
            data = UsageRow(
                provider=row.get("provider", ""),
                minutes=row.get("minutes"), charged_inr=row.get(
                    "charged_inr", row.get("charged")),
                tenant_id=str(row.get("tenant_id") or ""),
                period=str(row.get("period") or ""),
                idempotency_key=str(row.get("idempotency_key") or ""))
        else:
            raise ValidationError("usage row must be a dict or UsageRow")
        provider = str(data.provider or "").strip().lower()
        if not SLUG_RE.match(provider):
            raise ValidationError("provider must be a slug")
        minutes = _decimal(data.minutes, "minutes")
        charged = _decimal(data.charged_inr, "charged_inr")
        if minutes <= 0:
            raise ValidationError("minutes must be positive")
        if charged < 0:
            raise ValidationError("charged_inr must be >= 0")
        return UsageRow(provider, minutes, charged, data.tenant_id,
                        data.period, data.idempotency_key)

    def ingest(self, rows) -> dict:
        """Ingest a batch atomically: any invalid row rejects all.
        Rows with a repeated idempotency_key are deduplicated."""
        coerced = []
        for index, row in enumerate(rows):
            try:
                coerced.append(self._coerce(row))
            except ValidationError as exc:
                raise ValidationError(f"row {index}: {exc}") from None
        ingested = deduplicated = 0
        for row in coerced:
            if row.idempotency_key:
                if row.idempotency_key in self._seen_keys:
                    deduplicated += 1
                    continue
                self._seen_keys.add(row.idempotency_key)
            totals = self._by_provider.setdefault(row.provider, _Totals())
            totals.minutes += row.minutes
            totals.charged_inr += row.charged_inr
            totals.rows += 1
            ingested += 1
        return {"ingested": ingested, "deduplicated": deduplicated}

    def _view(self, provider, totals: _Totals) -> dict:
        modelled = totals.minutes * self.modelled_rate
        variance = totals.charged_inr - modelled
        variance_pct = (variance / modelled * 100) if modelled else None
        actual_rate = (totals.charged_inr / totals.minutes) \
            if totals.minutes else None
        return {
            "provider": provider,
            "rows": totals.rows,
            "minutes": float(totals.minutes),
            "charged_inr": _money(totals.charged_inr),
            "modelled_inr": _money(modelled),
            "variance_inr": _money(variance),
            "variance_pct": (float(variance_pct.quantize(
                Decimal("0.01"))) if variance_pct is not None else None),
            "actual_rate_inr_per_minute": (
                float(actual_rate.quantize(Decimal("0.0001")))
                if actual_rate is not None else None),
            "alert": bool(variance_pct is not None and abs(variance_pct)
                          > self.alert_threshold_pct),
        }

    def summary(self) -> dict:
        providers = [self._view(name, self._by_provider[name])
                     for name in sorted(self._by_provider)]
        total = _Totals()
        for totals in self._by_provider.values():
            total.minutes += totals.minutes
            total.charged_inr += totals.charged_inr
            total.rows += totals.rows
        overall = self._view("total", total)
        return {
            "modelled_rate_inr_per_minute": float(self.modelled_rate),
            "alert_threshold_pct": float(self.alert_threshold_pct),
            "providers": providers,
            "total": overall,
            "alerts": [p["provider"] for p in providers if p["alert"]]
                      + (["total"] if overall["alert"] else []),
        }
