"""Environment configuration. Fail closed: missing keys raise, never guess."""
from __future__ import annotations

import os
from dataclasses import dataclass, field


class ConfigError(RuntimeError):
    """Raised when required configuration is missing or invalid."""


def merge_env(file_env, environ) -> dict:
    """Merge .env file values with the process environment.

    A non-empty shell/host value wins, but an empty or whitespace-only
    shell variable must never mask a value pasted into agent/.env -
    otherwise keys look missing after correct entry. Values are only
    merged in memory, never printed.
    """
    merged = dict(file_env or {})
    for name, value in (environ or {}).items():
        if value is not None and str(value).strip():
            merged[name] = value
    return merged


def _bool(env, name, default):
    raw = (env.get(name) or "").strip().lower()
    if not raw:
        return default
    if raw in ("1", "true", "yes", "on"):
        return True
    if raw in ("0", "false", "no", "off"):
        return False
    raise ConfigError(f"{name} must be true/false, got {raw!r}")


def _int(env, name, default):
    raw = env.get(name, "").strip()
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError:
        raise ConfigError(f"{name} must be an integer, got {raw!r}")
    if value <= 0:
        raise ConfigError(f"{name} must be positive, got {value}")
    return value


_PRODUCTION_ENVS = ("production", "prod")


def is_production_env(*values) -> bool:
    """True when any APP_ENV/TWIN_ENV value names production.

    Fail closed: if either variable says production the deployment is
    production, even if the other says something else.
    """
    return any(str(v or "").strip().lower() in _PRODUCTION_ENVS
               for v in values)


@dataclass(frozen=True)
class Config:
    livekit_url: str = ""
    livekit_api_key: str = field(default="", repr=False)
    livekit_api_secret: str = field(default="", repr=False)
    agent_name: str = "viswatra-ai-twin"
    livekit_region: str = ""  # e.g. us / ap-south (Mumbai); recorded with latency
    simli_api_key: str = field(default="", repr=False)
    simli_face_id: str = ""
    deepgram_api_key: str = field(default="", repr=False)
    deepgram_model: str = "nova-3"
    cartesia_api_key: str = field(default="", repr=False)
    cartesia_voice_id: str = ""
    cartesia_model: str = "sonic-3"
    tts_provider: str = "cartesia"  # cartesia | deepgram (Aura fallback)
    deepgram_tts_model: str = "aura-2-zeus-en"
    llm_api_key: str = field(default="", repr=False)
    llm_model: str = "gpt-4.1-mini"
    llm_base_url: str = ""  # empty = OpenAI; set for OpenRouter-compatible endpoints
    llm_provider: str = "openrouter"  # openrouter | groq
    groq_api_key: str = field(default="", repr=False)
    groq_model: str = "openai/gpt-oss-20b"
    display_name: str = "Viswatra AI Representative"
    languages: tuple = ("en", "te", "hi")
    max_session_minutes: int = 60
    max_monthly_minutes: int = 200
    latency_budget_ms: int = 1000
    sessions_dir: str = "sessions"
    # Server-side consent (fail closed) + encrypted notes with retention.
    consent_required: bool = True
    consent_store_path: str = ""      # default: <sessions_dir>/consent.json
    consent_subject: str = ""         # operator-set subject for this deployment
    notes_encryption_key: str = field(default="", repr=False)  # base64 32-byte key; required live
    notes_retention_days: int = 30
    # Backend sync + authoritative consent (audit 2026-12-28).
    # BACKEND_URL is the API base. BACKEND_SESSION_ID is only a
    # fallback: the session is normally mapped from room/participant
    # metadata or a backend room lookup. BACKEND_AGENT_SECRET signs
    # agent session events (X-Agent-Signature HMAC-SHA256 of
    # session_id + "+" + event_type; see src/backend_sync.py).
    # BACKEND_OUTBOX_PATH overrides the durable sync queue file
    # (default <SESSIONS_DIR>/backend-outbox.jsonl).
    backend_url: str = ""
    backend_api_token: str = field(default="", repr=False)
    backend_session_id: str = ""
    backend_agent_secret: str = field(default="", repr=False)
    backend_outbox_path: str = ""
    meeting_mode: str = "participate"  # listen | participate | present
    # Identities allowed to send takeover/resume control messages.
    # Empty = nobody (fail closed); a client participant can never
    # take over the meeting. Server-minted metadata role="operator"
    # is also accepted by the handler.
    operator_identities: tuple = ()
    agency_template: str = ""          # web | ads | branding | support
    # Deployment environment (APP_ENV / TWIN_ENV). "production" (or
    # "prod") hard-requires consent: CONSENT_REQUIRED=false is a
    # local/dry-run escape hatch and is rejected in production.
    app_env: str = ""

    @classmethod
    def from_env(cls, env=None) -> "Config":
        env = os.environ if env is None else env
        get = lambda n, d="": (env.get(n) or d).strip()
        langs = tuple(x.strip().lower() for x in get("TWIN_LANGUAGES", "en,te,hi").split(",") if x.strip())
        # APP_ENV and TWIN_ENV are aliases; production in either wins.
        app_env = "production" if is_production_env(
            get("APP_ENV"), get("TWIN_ENV")) else (
                get("APP_ENV") or get("TWIN_ENV")).lower()
        cfg = cls(
            app_env=app_env,
            livekit_url=get("LIVEKIT_URL"),
            livekit_api_key=get("LIVEKIT_API_KEY"),
            livekit_api_secret=get("LIVEKIT_API_SECRET"),
            agent_name=get("LIVEKIT_AGENT_NAME", "viswatra-ai-twin"),
            livekit_region=get("LIVEKIT_REGION").lower(),
            simli_api_key=get("SIMLI_API_KEY"),
            simli_face_id=get("SIMLI_FACE_ID"),
            deepgram_api_key=get("DEEPGRAM_API_KEY"),
            deepgram_model=get("DEEPGRAM_MODEL", "nova-3"),
            cartesia_api_key=get("CARTESIA_API_KEY"),
            cartesia_voice_id=get("CARTESIA_VOICE_ID"),
            cartesia_model=get("CARTESIA_MODEL", "sonic-3"),
            tts_provider=get("TTS_PROVIDER", "cartesia").lower(),
            deepgram_tts_model=get("DEEPGRAM_TTS_MODEL", "aura-2-zeus-en"),
            llm_api_key=get("LLM_API_KEY") or get("OPENAI_API_KEY"),
            llm_model=get("LLM_MODEL", "gpt-4.1-mini"),
            llm_base_url=get("LLM_BASE_URL"),
            llm_provider=get("LLM_PROVIDER", "openrouter").lower(),
            groq_api_key=get("GROQ_API_KEY"),
            groq_model=get("GROQ_MODEL", "openai/gpt-oss-20b"),
            display_name=get("TWIN_DISPLAY_NAME", "Viswatra AI Representative"),
            languages=langs or ("en",),
            max_session_minutes=_int(env, "MAX_SESSION_MINUTES", 60),
            max_monthly_minutes=_int(env, "MAX_MONTHLY_MINUTES", 200),
            latency_budget_ms=_int(env, "LATENCY_BUDGET_MS", 1000),
            sessions_dir=get("SESSIONS_DIR", "sessions"),
            consent_required=_bool(env, "CONSENT_REQUIRED", True),
            consent_store_path=get("CONSENT_STORE_PATH"),
            consent_subject=get("CONSENT_SUBJECT"),
            notes_encryption_key=get("NOTES_ENCRYPTION_KEY"),
            notes_retention_days=_int(env, "NOTES_RETENTION_DAYS", 30),
            backend_url=get("BACKEND_URL").rstrip("/"),
            backend_api_token=get("BACKEND_API_TOKEN"),
            backend_session_id=get("BACKEND_SESSION_ID"),
            backend_agent_secret=get("BACKEND_AGENT_SECRET"),
            backend_outbox_path=get("BACKEND_OUTBOX_PATH"),
            meeting_mode=get("MEETING_MODE", "participate").lower(),
            agency_template=get("AGENCY_TEMPLATE").lower(),
            operator_identities=tuple(
                x.strip() for x in get("OPERATOR_IDENTITIES").split(",")
                if x.strip()),
        )
        if cfg.is_production and not cfg.consent_required:
            raise ConfigError(
                "CONSENT_REQUIRED=false is not allowed in production "
                "(APP_ENV/TWIN_ENV=production); consent is mandatory "
                "for live meetings")
        if not cfg.display_name or len(cfg.display_name) > 80 \
                or any(ord(c) < 32 for c in cfg.display_name):
            raise ConfigError(
                "TWIN_DISPLAY_NAME must be 1..80 chars, no control chars")
        if not cfg.agent_name or len(cfg.agent_name) > 64 \
                or any(c.isspace() for c in cfg.agent_name):
            raise ConfigError("LIVEKIT_AGENT_NAME must be one token, max 64 chars")
        if cfg.max_session_minutes > cfg.max_monthly_minutes:
            raise ConfigError("MAX_SESSION_MINUTES cannot exceed MAX_MONTHLY_MINUTES")
        if cfg.notes_retention_days > 365:
            raise ConfigError("NOTES_RETENTION_DAYS cannot exceed 365")
        unknown = [l for l in cfg.languages if l not in ("en", "te", "hi")]
        if unknown:
            raise ConfigError(f"Unsupported TWIN_LANGUAGES: {', '.join(unknown)} "
                              "(supported: en, te, hi)")
        if cfg.llm_provider not in ("openrouter", "groq"):
            raise ConfigError("LLM_PROVIDER must be openrouter or groq")
        if cfg.tts_provider not in ("cartesia", "deepgram"):
            raise ConfigError("TTS_PROVIDER must be cartesia or deepgram")
        if cfg.meeting_mode not in ("listen", "participate", "present"):
            raise ConfigError("MEETING_MODE must be listen, participate or present")
        if cfg.agency_template and cfg.agency_template not in ("web", "ads", "branding", "support"):
            raise ConfigError("AGENCY_TEMPLATE must be web, ads, branding or support")
        if cfg.llm_base_url and not cfg.llm_base_url.startswith("https://"):
            raise ConfigError("LLM_BASE_URL must be https:// (keys in transit)")
        if cfg.livekit_url and not cfg.livekit_url.startswith(("wss://", "https://")):
            raise ConfigError("LIVEKIT_URL must be wss:// or https://")
        if cfg.backend_agent_secret and len(cfg.backend_agent_secret) < 16:
            raise ConfigError(
                "BACKEND_AGENT_SECRET must be at least 16 characters")
        if cfg.backend_url:
            # The API token rides in the Authorization header: https
            # everywhere except a local development backend.
            from urllib.parse import urlparse
            parsed = urlparse(cfg.backend_url)
            local = parsed.hostname in ("localhost", "127.0.0.1", "::1")
            if parsed.scheme != "https" and not (parsed.scheme == "http" and local):
                raise ConfigError(
                    "BACKEND_URL must be https:// (http:// only for "
                    "localhost) so the API token is never sent in clear")
            if parsed.query or parsed.fragment:
                raise ConfigError(
                    "BACKEND_URL must not contain a query or fragment")
            if parsed.username or parsed.password:
                raise ConfigError(
                    "BACKEND_URL must not embed credentials; use "
                    "BACKEND_API_TOKEN")
        return cfg

    @property
    def is_production(self) -> bool:
        return is_production_env(self.app_env)

    def missing_for_live(self) -> list:
        """Env names still needed before a real (paid) session can start.

        Provider requirements are conditional (audit #2 item 6): Cartesia
        keys are required only when TTS_PROVIDER=cartesia. With
        TTS_PROVIDER=deepgram the Aura voice reuses DEEPGRAM_API_KEY
        (already required for STT), so no Cartesia key/voice is needed;
        conversely Cartesia TTS needs no Deepgram TTS model/key beyond
        the STT key. Deepgram Aura is English-only - see
        src/language.py tts_supports_language().
        """
        required = {
            "LIVEKIT_URL": self.livekit_url,
            "LIVEKIT_API_KEY": self.livekit_api_key,
            "LIVEKIT_API_SECRET": self.livekit_api_secret,
            "SIMLI_API_KEY": self.simli_api_key,
            "SIMLI_FACE_ID": self.simli_face_id,
            "DEEPGRAM_API_KEY": self.deepgram_api_key,
            ("GROQ_API_KEY" if self.llm_provider == "groq" else "LLM_API_KEY"):
                self.groq_api_key if self.llm_provider == "groq" else self.llm_api_key,
            "NOTES_ENCRYPTION_KEY": self.notes_encryption_key,
        }
        if self.tts_provider == "cartesia":
            required["CARTESIA_API_KEY"] = self.cartesia_api_key
            required["CARTESIA_VOICE_ID"] = self.cartesia_voice_id
        elif self.tts_provider == "deepgram":
            required["DEEPGRAM_TTS_MODEL"] = self.deepgram_tts_model
        else:  # direct Config(...) bypassing from_env validation
            required["TTS_PROVIDER (cartesia|deepgram)"] = ""
        return [name for name, value in required.items() if not value]

    def require_live(self) -> None:
        # Direct Config(...) construction bypasses from_env validation;
        # the production consent invariant still holds live.
        if self.is_production and not self.consent_required:
            raise ConfigError(
                "CONSENT_REQUIRED=false is not allowed in production "
                "(APP_ENV/TWIN_ENV=production); consent is mandatory "
                "for live meetings")
        if self.notes_encryption_key:
            from .notes import NotesError, load_encryption_key
            try:
                load_encryption_key(self.notes_encryption_key)
            except NotesError as exc:
                raise ConfigError(str(exc)) from exc
        missing = self.missing_for_live()
        if missing:
            raise ConfigError(
                "Missing required environment variables: " + ", ".join(missing)
                + ". Copy agent/.env.example to agent/.env and fill it locally; never commit keys."
            )


    def region_risk(self) -> str:
        """Latency risk from LiveKit project region for India-based use."""
        r = self.livekit_region
        if not r:
            return "UNKNOWN: set LIVEKIT_REGION; record region with every latency run"
        if any(k in r for k in ("mumbai", "india", "ap-south", "asia", "singapore")):
            return "LOW: Asia/India region, suitable for latency gates"
        return ("HIGH: non-Asia region (" + r + ") adds India round-trip; "
                "if gates miss, create a new Mumbai/Asia LiveKit project and "
                "re-measure before any payment verdict")
