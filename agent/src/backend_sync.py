"""Backend sync client: signed, idempotent, durable, fail-closed consent.

Configuration (agent environment; never commit real values):

  BACKEND_URL            Backend origin or its /v1 base.
  BACKEND_API_TOKEN      Bearer credential for backend API calls.
  BACKEND_AGENT_SECRET   Agent credential (min 16 chars) used ONLY to
                         sign agent-originated session events.
  BACKEND_SESSION_ID     Optional fallback session mapping. Room /
                         participant metadata and backend room lookup
                         take precedence (see bind_session()).
  BACKEND_OUTBOX_PATH    Optional durable outbox queue file. Defaults
                         to <SESSIONS_DIR>/backend-outbox.jsonl.

Agent-signed disclosure confirmation (audit 2026-12-28): when
BACKEND_AGENT_SECRET is set, every backend request is signed with
the agent credential (matching the backend design in
backend/security.py):

  X-Agent-Timestamp: <unix seconds>
  X-Agent-Signature: sha256=hex(HMAC-SHA256(
      key = BACKEND_AGENT_SECRET,
      msg = METHOD + "\n" + PATH + "\n" + TIMESTAMP + "\n"
            + hex(SHA256(body))))

Session-event POSTs additionally bind the event itself:

  X-Agent-Event-Signature: hex(HMAC-SHA256(
      key = BACKEND_AGENT_SECRET,
      msg = session_id + "+" + event_type))

e.g. ``<session_id>+disclosure_playback_confirmed`` for the
disclosure confirmation. Disclosure confirmation and the consent
revocation ack are agent-only on the backend, so when the secret is
set the signed agent credential is used INSTEAD of any bearer token
(an owner token would be rejected for those events, and a client
participant cannot forge the agent's confirmation). The secret and
signatures are never logged or stored in the outbox; signatures are
recomputed at send/flush time (fresh timestamp per attempt).

Consent authority: when BACKEND_URL plus a credential (token and/or
agent secret) are configured, the BACKEND is the authoritative consent
source. require_consent() polls the backend session + its consent
record (and the consent list for any additional participant subjects)
and raises ConsentError on revocation, expiry, missing scopes, a
terminal session, or ANY unverifiable response (network, non-2xx,
malformed JSON): unverifiable consent is not consent. The local
consent file is only the fallback for deployments with no backend.

Notes sync: bodies are chunked byte-safely (UTF-8, never splitting a
code point, each chunk within both the byte and character caps), each
chunk carries a deterministic Idempotency-Key (also in the body as
chunk_id / idempotency_key with chunk_index / chunk_count) so retries
and outbox replays cannot create duplicate logical chunks on a backend
that honours the key. Transient failures retry with backoff; failures
that remain are appended to the durable outbox queue file (0600,
fsynced, deduplicated by idempotency key) and replayed by
flush_outbox() on later runs. Note text therefore exists in the outbox
file only while delivery is outstanding; treat the sessions directory
as private.

Every send method returns True/False and never raises into the
meeting. Log lines carry the event label and failure class / HTTP
status only, never the URL, payload, token or secret.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import logging
import os
import re
import threading
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
import uuid
from datetime import datetime, timezone
from pathlib import Path

from .consent import ConsentError

log = logging.getLogger("ai-twin-agent")

DEFAULT_TIMEOUT_S = 3.0
# Backend note body cap is 20,000 chars. Chunk within BOTH caps so a
# multibyte (Telugu/Hindi/emoji) note can never produce a chunk the
# backend or a byte-limited proxy rejects.
NOTE_CHUNK_CHARS = 19_000
NOTE_CHUNK_BYTES = 19_000
_MAX_RESPONSE_BYTES = 262_144
DISCLOSURE_EVENT_TYPE = "disclosure_playback_confirmed"
CONSENT_REVOKED_ACK_EVENT = "consent_revocation_ack"
TAKEOVER_ACK_EVENT = "takeover_ack"
REQUIRED_CONSENT_SCOPES = ("meeting", "notes")
_TERMINAL_SESSION_STATUSES = ("completed", "terminated")
# Printable, whitespace-free token (URL-quoted at send time); rejects
# control characters and URL structure characters from metadata.
_SESSION_ID_RE = re.compile(r"^[^\s\x00-\x1f\x7f?#]{1,128}$")
# Failures worth queueing for replay: credential/mapping problems are
# fixable by the operator; validation errors would poison the queue.
_NON_QUEUEABLE_STATUSES = (400, 409, 422)
_MAX_OUTBOX_ATTEMPTS = 50


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Never follow redirects: credentials must not be forwarded to a
    redirected host. A 3xx is a sync failure."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _default_opener(request, timeout=None):
    opener = urllib.request.build_opener(_NoRedirect)
    return opener.open(request, timeout=timeout)


def valid_session_id(value) -> str:
    """Return the session id if it is a safe token, else ""."""
    value = str(value or "").strip()
    return value if _SESSION_ID_RE.match(value) else ""


def _metadata_dict(metadata) -> dict:
    if isinstance(metadata, dict):
        return metadata
    if isinstance(metadata, str) and metadata.strip():
        try:
            data = json.loads(metadata)
        except ValueError:
            return {}
        return data if isinstance(data, dict) else {}
    return {}


def session_id_from_metadata(metadata) -> str:
    """Backend session id from server-minted token/room metadata."""
    data = _metadata_dict(metadata)
    for key in ("session_id", "backend_session_id"):
        sid = valid_session_id(data.get(key))
        if sid:
            return sid
    return ""


def session_id_from_participants(participants) -> str:
    """The single session id in participant metadata, else "".

    Conflicting ids across participants return "" (never guess which
    backend session this meeting belongs to).
    """
    found = set()
    for participant in participants or []:
        sid = session_id_from_metadata(
            getattr(participant, "metadata", ""))
        if sid:
            found.add(sid)
    if len(found) > 1:
        log.warning("Conflicting backend session ids in participant "
                    "metadata; refusing to guess the mapping")
        return ""
    return found.pop() if found else ""


def session_id_from_room(room) -> str:
    """Session id from room metadata (JSON string or dict), else ""."""
    return session_id_from_metadata(getattr(room, "metadata", ""))


def chunk_text_bytes(text: str, max_bytes: int = NOTE_CHUNK_BYTES,
                     max_chars: int = NOTE_CHUNK_CHARS) -> list:
    """Split text into chunks within both byte and character caps.

    Byte-safe: a multi-byte code point is never split, and a break is
    not placed before a combining mark / variation selector / ZWJ
    sequence tail when it can be kept with its base character within
    the character cap (the byte cap may then be exceeded by that tail
    only, still far below the backend character limit).
    """
    text = str(text or "")
    if not text:
        return [""]
    chunks, current, current_bytes = [], [], 0
    for char in text:
        size = len(char.encode("utf-8"))
        tail = unicodedata.combining(char) or char in ("\u200d",) \
            or "\ufe00" <= char <= "\ufe0f"
        soft_bytes = max(0, max_bytes - 24)  # combining-tail headroom
        limit = max_bytes if tail else soft_bytes
        if current and (current_bytes + size > limit
                        or len(current) + 1 > max_chars):
            if tail and current_bytes + size <= max_bytes \
                    and len(current) + 1 <= max_chars:
                current.append(char)
                current_bytes += size
                continue
            chunks.append("".join(current))
            current, current_bytes = [], 0
        current.append(char)
        current_bytes += size
    if current:
        chunks.append("".join(current))
    return chunks or [""]


def session_ack_states(session) -> dict:
    """Separate ack states for a backend session record.

    Consent-revocation ack and control (takeover/resume/emergency
    stop) ack are different obligations and must never be conflated:
    a paused session awaiting a takeover ack is NOT a consent
    revocation, and treating it as one killed the meeting instead of
    suppressing audio (audit P0/P1). Newer backends expose
    ``consent_ack_required`` / ``control_ack_required`` separately;
    the legacy shared ``agent_ack_required`` flag is ambiguous, so it
    only counts as a consent ack when corroborated by revocation
    evidence (``consent_revoked_at`` / termination reason), and as a
    control ack when a control action/status is present.
    """
    session = session if isinstance(session, dict) else {}
    status = str(session.get("status") or "")
    consent = bool(session.get("consent_ack_required")
                   or session.get("revocation_ack_required"))
    control = bool(session.get("control_ack_required")
                   or session.get("takeover_ack_required"))
    explicit = any(key in session for key in (
        "consent_ack_required", "revocation_ack_required",
        "control_ack_required", "takeover_ack_required"))
    if session.get("agent_ack_required") and not explicit:
        revoked = bool(session.get("consent_revoked_at")) or \
            str(session.get("termination_reason") or "") == \
            "consent_revoked"
        if revoked:
            consent = True
        elif session.get("control_action") or status in (
                "paused", "active", "terminated"):
            control = True
        else:
            # Ambiguous legacy flag with no corroboration: surface it
            # as control (ack it, keep polling consent evidence)
            # rather than fabricating a revocation.
            control = True
    return {"consent_ack_required": consent,
            "control_ack_required": control}


def _parse_expiry(value):
    """Aware datetime for an ISO expiry, None if absent/unparseable."""
    if value in (None, ""):
        return None
    try:
        parsed = datetime.fromisoformat(
            str(value).replace("Z", "+00:00"))
    except ValueError:
        return "invalid"
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


class BackendSyncClient:
    """Backend events/notes/consent client; sends never raise."""

    def __init__(self, base_url="", api_token="", session_id="",
                 agent_secret="", outbox_path="",
                 timeout=DEFAULT_TIMEOUT_S, opener=None,
                 max_attempts=3, retry_base_s=0.1, sleeper=None,
                 consent_cache_ttl_s=1.5, clock=None):
        self.base_url = (base_url or "").strip().rstrip("/")
        if self.base_url and not self.base_url.endswith("/v1"):
            self.base_url += "/v1"
        self._api_token = (api_token or "").strip()
        self._agent_secret = (agent_secret or "").strip()
        self.session_id = valid_session_id(session_id)
        self.session_source = "env" if self.session_id else ""
        self.outbox_path = str(outbox_path or "")
        try:
            timeout = float(timeout)
        except (TypeError, ValueError):
            timeout = DEFAULT_TIMEOUT_S
        self.timeout = timeout if timeout > 0 else DEFAULT_TIMEOUT_S
        self.max_attempts = max(1, int(max_attempts or 1))
        self.retry_base_s = max(0.0, float(retry_base_s or 0.0))
        self._sleeper = sleeper or time.sleep
        self._clock = clock or time.monotonic
        self.consent_cache_ttl_s = max(0.0, float(consent_cache_ttl_s))
        self._consent_cache = None  # (monotonic, subjects, session)
        # Separate ack obligations, bound to the backend command id
        # they acknowledge (newer backends reject ack events without
        # the exact pending command_id; acking control never clears
        # revocation and vice versa).
        self._pending_control_command_id = ""
        self._pending_revocation_command_id = ""
        self._ack_contract_seen = False
        self._unsigned_warned = False
        self._lock = threading.Lock()
        self._opener = opener or _default_opener

    # -- construction ---------------------------------------------------
    @classmethod
    def from_config(cls, config, opener=None) -> "BackendSyncClient":
        outbox = getattr(config, "backend_outbox_path", "") or ""
        if not outbox:
            outbox = str(Path(getattr(config, "sessions_dir", "sessions"))
                         / "backend-outbox.jsonl")
        return cls(
            base_url=getattr(config, "backend_url", ""),
            api_token=getattr(config, "backend_api_token", ""),
            session_id=getattr(config, "backend_session_id", ""),
            agent_secret=getattr(config, "backend_agent_secret", ""),
            outbox_path=outbox,
            opener=opener,
        )

    @classmethod
    def from_env(cls, env=None, opener=None) -> "BackendSyncClient":
        env = os.environ if env is None else env
        outbox = (env.get("BACKEND_OUTBOX_PATH") or "").strip()
        if not outbox:
            outbox = str(Path((env.get("SESSIONS_DIR") or "sessions"))
                         / "backend-outbox.jsonl")
        return cls(
            base_url=env.get("BACKEND_URL", ""),
            api_token=env.get("BACKEND_API_TOKEN", ""),
            session_id=env.get("BACKEND_SESSION_ID", ""),
            agent_secret=env.get("BACKEND_AGENT_SECRET", ""),
            outbox_path=outbox,
            opener=opener,
        )

    # -- configuration state ---------------------------------------------
    @property
    def _has_credential(self) -> bool:
        return bool(self._api_token or self._agent_secret)

    @property
    def authoritative(self) -> bool:
        """Backend is the consent authority (URL + any credential)."""
        return bool(self.base_url and self._has_credential)

    @property
    def configured(self) -> bool:
        """Ready to sync events/notes: URL, credential, session mapped."""
        return bool(self.authoritative and self.session_id)

    @property
    def awaiting_session_mapping(self) -> bool:
        """URL + credential present; session id still to be mapped
        from room metadata / backend lookup (not an error)."""
        return bool(self.authoritative and not self.session_id)

    @property
    def partially_configured(self) -> bool:
        """Some backend setting present but unusable (missing URL or
        missing every credential). Awaiting session mapping is NOT
        partial configuration any more."""
        any_set = bool(self.base_url or self._has_credential
                       or self.session_id)
        return any_set and not self.authoritative

    @property
    def signed(self) -> bool:
        return bool(self._agent_secret)

    @property
    def pending_control_command_id(self) -> str:
        return self._pending_control_command_id

    @property
    def pending_revocation_command_id(self) -> str:
        return self._pending_revocation_command_id

    def note_session_ack_state(self, session) -> None:
        """Record pending ack command ids from a session record."""
        if not isinstance(session, dict):
            return
        if "pending_control_command_id" in session \
                or "pending_revocation_command_id" in session:
            self._ack_contract_seen = True
            self._pending_control_command_id = str(
                session.get("pending_control_command_id") or "")
            self._pending_revocation_command_id = str(
                session.get("pending_revocation_command_id") or "")

    def _refresh_ack_state(self) -> None:
        """Best-effort session fetch to learn pending command ids."""
        if not self.authoritative or not self.session_id:
            return
        status, body = self._request(
            "GET",
            f"sessions/{urllib.parse.quote(self.session_id, safe='')}",
            None, "ack_state_poll")
        if status is not None and 200 <= status < 300 \
                and isinstance(body, dict):
            self.note_session_ack_state(body)

    def _resolve_ack_command(self, category, command_id=""):
        """Command id to ack, "" for legacy, None when none owed.

        Newer backends reject ack events without the exact pending
        command_id, so an ack with no pending command is a no-op
        (nothing owed), never a doomed POST. Legacy backends (no ack
        contract in the session record) keep the old unbound ack.
        """
        command_id = str(command_id or "").strip()
        if command_id:
            return command_id
        pending = self._pending_control_command_id \
            if category == "control" \
            else self._pending_revocation_command_id
        if pending:
            return pending
        if not self._ack_contract_seen:
            self._refresh_ack_state()
            pending = self._pending_control_command_id \
                if category == "control" \
                else self._pending_revocation_command_id
            if pending:
                return pending
            if not self._ack_contract_seen:
                return ""  # legacy backend: unbound ack
        return None  # contract seen, nothing pending: not owed

    def __repr__(self):  # never include token/secret
        return (f"BackendSyncClient(configured={self.configured}, "
                f"signed={self.signed}, "
                f"session_id={self.session_id!r}, "
                f"session_source={self.session_source!r})")

    # -- session mapping (room metadata / backend lookup, not env-only) --
    def bind_session(self, session_id, source="room_metadata") -> bool:
        """Map this client to a backend session. Room-derived mapping
        wins over a stale BACKEND_SESSION_ID env value."""
        sid = valid_session_id(session_id)
        if not sid:
            return False
        with self._lock:
            if sid != self.session_id:
                if self.session_id:
                    log.warning(
                        "Backend session mapping from %s overrides "
                        "previous %s mapping", source,
                        self.session_source or "unknown")
                self.session_id = sid
                self._consent_cache = None
                # Ack obligations belong to the previous session.
                self._pending_control_command_id = ""
                self._pending_revocation_command_id = ""
                self._ack_contract_seen = False
            self.session_source = source
        return True

    def lookup_session_by_room(self, room_name) -> str:
        """Backend lookup: find the session whose room matches."""
        room_name = str(room_name or "").strip()
        if not room_name or not self.authoritative:
            return ""
        status, body = self._request("GET", "sessions", None,
                                     "session_lookup")
        if status is None or not 200 <= status < 300 \
                or not isinstance(body, dict):
            return ""
        matches = [s for s in body.get("sessions") or []
                   if isinstance(s, dict)
                   and str(s.get("room") or "") == room_name
                   and valid_session_id(s.get("id")
                                        or s.get("session_id"))]
        if len(matches) != 1:
            if len(matches) > 1:
                log.warning("Multiple backend sessions for this room; "
                            "refusing to guess the mapping")
            return ""
        return valid_session_id(matches[0].get("id")
                                or matches[0].get("session_id"))

    def resolve_session(self, participants=None, room=None) -> str:
        """Map the backend session without relying on env alone.

        Order: room metadata, participant token metadata, backend
        lookup by room name, then the BACKEND_SESSION_ID env fallback
        already held. Returns the mapped id or "".
        """
        sid = session_id_from_room(room)
        if sid:
            self.bind_session(sid, "room_metadata")
            return sid
        sid = session_id_from_participants(participants)
        if sid:
            self.bind_session(sid, "participant_metadata")
            return sid
        sid = self.lookup_session_by_room(getattr(room, "name", ""))
        if sid:
            self.bind_session(sid, "backend_room_lookup")
            return sid
        return self.session_id

    # -- signing ----------------------------------------------------------
    def agent_signature(self, session_id, event_type) -> str:
        """X-Agent-Signature value: HMAC-SHA256 of session_id+event."""
        if not self._agent_secret:
            return ""
        message = f"{session_id}+{event_type}".encode("utf-8")
        return hmac.new(self._agent_secret.encode("utf-8"), message,
                        hashlib.sha256).hexdigest()

    # -- authoritative consent polling ------------------------------------
    def require_consent(self, subjects=(), force=False) -> dict:
        """Raise ConsentError unless backend consent is active.

        Polls the mapped session and its consent record; additional
        participant subjects are checked against the consent list.
        Returns the backend session record ({} when only subjects were
        checked) so callers can also honour external session state
        (e.g. status "paused" = external takeover). Successful checks
        are cached for consent_cache_ttl_s so per-turn gating does not
        add an HTTP round trip to every turn; the 2s watchdog poll
        therefore always re-verifies against the backend. Failures
        are never cached.
        """
        subjects = tuple(sorted({str(s).strip() for s in subjects or ()
                                 if str(s).strip()}))
        if not self.authoritative:
            raise ConsentError("Backend consent authority not configured")
        now = self._clock()
        cache = self._consent_cache
        if not force and cache and cache[1] == subjects \
                and now - cache[0] < self.consent_cache_ttl_s:
            return dict(cache[2])
        session = {}
        covered = set()
        if self.session_id:
            session = self._fetch_record(
                f"sessions/{urllib.parse.quote(self.session_id, safe='')}",
                "consent_session_poll")
            status = str(session.get("status") or "")
            # Separate ack states: only a CONSENT ack obligation (or
            # terminal/revoked evidence) fails consent. A control ack
            # (takeover/resume) leaves consent active; the runtime
            # suppresses/resumes audio and acks via takeover_ack.
            self.note_session_ack_state(session)
            ack_states = session_ack_states(session)
            session["consent_ack_required"] = \
                ack_states["consent_ack_required"]
            session["control_ack_required"] = \
                ack_states["control_ack_required"]
            if status in _TERMINAL_SESSION_STATUSES \
                    or ack_states["consent_ack_required"] \
                    or session.get("consent_revoked_at") \
                    or str(session.get("termination_reason") or "") \
                    == "consent_revoked":
                raise ConsentError(
                    "Backend consent revoked / session "
                    f"{status or 'terminated'}; consent no longer "
                    "authorises this meeting")
            self._require_no_revocation_event()
            subject = str(session.get("consent_subject")
                          or session.get("subject") or "").strip()
            consent_id = str(session.get("consent_id") or "").strip()
            if consent_id:
                # The signed agent credential is scoped to session /
                # events / notes and cannot read consent records
                # (403): the session state + revocation-event poll
                # above is then the authoritative signal (backend
                # revocation terminates the session atomically).
                # With a bearer token the record is checked directly
                # (also catches natural expiry).
                status_code, record = self._request(
                    "GET",
                    "consents/"
                    + urllib.parse.quote(consent_id, safe=""),
                    None, "consent_poll")
                if status_code == 403 and self._agent_secret:
                    if subject:
                        covered.add(subject)
                elif status_code is None or not 200 <= status_code < 300 \
                        or not isinstance(record, dict) \
                        or record.get("error"):
                    raise ConsentError(
                        "Backend consent unverifiable (consent_poll "
                        f"HTTP {status_code}); refusing to continue")
                else:
                    self._require_active_record(record, subject)
                    if subject:
                        covered.add(subject)
            elif subject:
                # Session without a consent link: verify by subject
                # against the list below.
                pass
            else:
                raise ConsentError(
                    "Backend session carries no consent subject; "
                    "refusing to continue")
        remaining = [s for s in subjects if s not in covered]
        if remaining or (not self.session_id and subjects):
            records = self._fetch_list("consents", "consent_poll")
            for subject in remaining:
                if not any(self._record_active(r, subject)
                           for r in records):
                    raise ConsentError(
                        "No active backend consent covering meeting "
                        "and notes for a participant; refusing to "
                        "continue")
        if not self.session_id and not subjects:
            raise ConsentError(
                "Backend consent unverifiable: no session mapping and "
                "no consent subject")
        self._consent_cache = (now, subjects, dict(session))
        return dict(session)

    def _require_no_revocation_event(self) -> None:
        """Fail closed if the backend emitted consent_revoked for
        this session without a later agent ack (unified revocation:
        backend terminates the session and emits the event; the
        agent suppresses audio, stops, and acks)."""
        status, body = self._request(
            "GET",
            f"sessions/{urllib.parse.quote(self.session_id, safe='')}"
            "/events", None, "consent_event_poll")
        events = body.get("events") if isinstance(body, dict) else None
        if status is None or not 200 <= status < 300 \
                or not isinstance(events, list):
            raise ConsentError(
                "Backend consent unverifiable (consent_event_poll "
                f"HTTP {status}); refusing to continue")
        revoked_at = acked_at = -1
        for index, event in enumerate(events):
            if not isinstance(event, dict):
                continue
            if event.get("type") in ("consent_revoked",
                                     "consent_expired"):
                revoked_at = index
                payload = event.get("payload") \
                    if isinstance(event.get("payload"), dict) else {}
                command_id = str(event.get("command_id")
                                 or payload.get("command_id") or "")
                if command_id:
                    self._ack_contract_seen = True
                    self._pending_revocation_command_id = command_id
            elif event.get("type") == CONSENT_REVOKED_ACK_EVENT:
                acked_at = index
        if revoked_at > acked_at:
            raise ConsentError(
                "Backend consent_revoked event for this session; "
                "refusing to continue")

    def _require_active_record(self, record, subject) -> None:
        if not self._record_active(record, subject or None):
            raise ConsentError(
                "Backend consent was revoked, expired or does not "
                "cover meeting and notes; refusing to continue")

    @staticmethod
    def _record_active(record, subject=None) -> bool:
        if not isinstance(record, dict):
            return False
        if str(record.get("status") or "") != "active":
            return False
        if record.get("revoked_at"):
            return False
        scopes = record.get("scopes") or []
        if not set(REQUIRED_CONSENT_SCOPES).issubset(set(scopes)):
            return False
        if subject:
            record_subject = str(record.get("subject")
                                 or record.get("consent_subject")
                                 or "").strip()
            if record_subject != subject:
                return False
        expires = _parse_expiry(record.get("expires_at"))
        if expires == "invalid":
            return False
        if expires is not None and expires <= datetime.now(timezone.utc):
            return False
        return True

    def _fetch_record(self, resource, label) -> dict:
        status, body = self._request("GET", resource, None, label)
        if status is None or not 200 <= status < 300 \
                or not isinstance(body, dict) or body.get("error"):
            raise ConsentError(
                "Backend consent unverifiable "
                f"({label} HTTP {status}); refusing to continue")
        return body

    def _fetch_list(self, resource, label) -> list:
        status, body = self._request("GET", resource, None, label)
        records = body.get(resource) if isinstance(body, dict) else None
        if status is None or not 200 <= status < 300 \
                or not isinstance(records, list):
            raise ConsentError(
                "Backend consent unverifiable "
                f"({label} HTTP {status}); refusing to continue")
        return records

    # -- events -------------------------------------------------------------
    def post_event(self, event_type: str, payload=None,
                   idempotency_key=None) -> bool:
        event_type = str(event_type)
        body = {"type": event_type,
                "payload": dict(payload) if payload else {}}
        key = idempotency_key or f"event-{uuid.uuid4().hex}"
        return self._send(
            f"sessions/{urllib.parse.quote(self.session_id, safe='')}"
            "/events", body, event_type, idempotency_key=key,
            event_type=event_type, session_id=self.session_id)

    def disclosure_confirmed(self, payload=None) -> bool:
        """Signed disclosure confirmation (see module docstring).

        Deterministic idempotency key: replaying the confirmation for
        the same session is the same logical event.
        """
        if not self._agent_secret and not self._unsigned_warned:
            self._unsigned_warned = True
            log.warning("Disclosure confirmation is UNSIGNED: set "
                        "BACKEND_AGENT_SECRET so the backend can verify "
                        "the agent signature")
        return self.post_event(
            DISCLOSURE_EVENT_TYPE, payload,
            idempotency_key=f"disclosure-{self.session_id}")

    def consent_revoked_ack(self, payload=None,
                            command_id="") -> bool:
        """Acknowledge consent revocation + audio suppression.

        Bound to the pending revocation command_id when the backend
        issues one; with no revocation command pending on a
        command-bound backend there is nothing owed (True, no POST).
        Never touches the control ack obligation.
        """
        body = {"audio_suppressed": True, "state": "stopped"}
        body.update(payload or {})
        resolved = self._resolve_ack_command(
            "revocation", command_id or body.get("command_id"))
        if resolved is None:
            return True
        if resolved:
            body["command_id"] = resolved
        ok = self.post_event(
            CONSENT_REVOKED_ACK_EVENT, body,
            idempotency_key="consent-revocation-ack-"
            f"{self.session_id}-{resolved or 'legacy'}")
        if ok and resolved \
                and self._pending_revocation_command_id == resolved:
            self._pending_revocation_command_id = ""
        return ok

    def takeover_ack(self, active: bool, source="operator",
                     payload=None, command_id="") -> bool:
        """Acknowledge external audio control (takeover / resume).

        Bound to the pending control command_id when the backend
        issues one; an operator room-data takeover with no backend
        command pending owes no backend ack (True, no POST - the
        room ack still happens in src/main.py). Never touches the
        revocation ack obligation.
        """
        body = {"takeover": bool(active),
                "state": "takeover" if active else "resumed",
                "audio_suppressed": bool(active),
                "source": str(source)}
        body.update(payload or {})
        resolved = self._resolve_ack_command(
            "control", command_id or body.get("command_id"))
        if resolved is None:
            return True
        if resolved:
            body["command_id"] = resolved
        ok = self.post_event(
            TAKEOVER_ACK_EVENT, body,
            idempotency_key=f"takeover-ack-{self.session_id}-"
            f"{resolved}" if resolved else None)
        if ok and resolved \
                and self._pending_control_command_id == resolved:
            self._pending_control_command_id = ""
        return ok

    # -- notes ---------------------------------------------------------------
    def post_note(self, note, title=None) -> bool:
        """POST /v1/notes in byte-safe, idempotent chunks.

        Returns True only when every chunk was delivered; undelivered
        chunks are retried, then durably queued in the outbox.
        """
        if isinstance(note, dict) and "body" in note:
            body_text = str(note.get("body") or "")
            title = title or note.get("title")
        elif isinstance(note, str):
            body_text = note
        else:
            body_text = json.dumps(note, indent=2, default=str,
                                   ensure_ascii=False)
        if not body_text.strip():
            body_text = "Session notes (empty)."
        base_title = str(title or
                         f"Session notes {self.session_id}")[:180]
        chunks = chunk_text_bytes(body_text)
        ok = True
        for index, chunk in enumerate(chunks, 1):
            part_title = base_title if len(chunks) == 1 else \
                f"{base_title} (part {index}/{len(chunks)})"
            digest = hashlib.sha256(
                "\0".join([self.session_id, base_title, str(index),
                           str(len(chunks)), chunk]).encode("utf-8")
            ).hexdigest()
            key = f"note-{digest}"
            body = {"title": part_title[:200], "body": chunk,
                    "session_id": self.session_id,
                    "chunk_index": index, "chunk_count": len(chunks),
                    "chunk_id": key, "idempotency_key": key}
            ok = self._send("notes", body, "note",
                            idempotency_key=key,
                            session_id=self.session_id) and ok
        return ok

    # -- durable outbox --------------------------------------------------------
    def _outbox_entries(self) -> list:
        if not self.outbox_path:
            return []
        try:
            lines = Path(self.outbox_path).read_text(
                encoding="utf-8").splitlines()
        except FileNotFoundError:
            return []
        except OSError:
            log.warning("Backend outbox unreadable")
            return []
        entries = []
        for line in lines:
            if not line.strip():
                continue
            try:
                entry = json.loads(line)
            except ValueError:
                log.warning("Skipping corrupt backend outbox entry")
                continue
            if isinstance(entry, dict) and entry.get("id") \
                    and entry.get("resource") \
                    and isinstance(entry.get("body"), dict):
                entries.append(entry)
        return entries

    def outbox_pending(self) -> int:
        with self._lock:
            return len(self._outbox_entries())

    def _enqueue(self, entry) -> bool:
        """Append to the durable queue (dedupe by id, fsync, 0600)."""
        if not self.outbox_path:
            return False
        with self._lock:
            if any(e["id"] == entry["id"]
                   for e in self._outbox_entries()):
                return True  # already queued: idempotent enqueue
            path = Path(self.outbox_path)
            try:
                path.parent.mkdir(parents=True, exist_ok=True)
                fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND,
                             0o600)
                try:
                    os.fchmod(fd, 0o600)
                    os.write(fd, (json.dumps(entry, ensure_ascii=False)
                                  + "\n").encode("utf-8"))
                    os.fsync(fd)
                finally:
                    os.close(fd)
                dir_fd = os.open(path.parent, os.O_RDONLY)
                try:
                    os.fsync(dir_fd)
                finally:
                    os.close(dir_fd)
            except OSError as exc:
                log.warning("Backend outbox enqueue failed: %s",
                            type(exc).__name__)
                return False
        log.warning("Backend sync %s queued in durable outbox",
                    entry.get("label") or "item")
        return True

    def _rewrite_outbox(self, entries) -> None:
        path = Path(self.outbox_path)
        if not entries:
            try:
                path.unlink()
            except FileNotFoundError:
                pass
            except OSError:
                log.warning("Backend outbox cleanup failed")
            return
        tmp = path.with_suffix(path.suffix + ".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            os.fchmod(fd, 0o600)
            for entry in entries:
                os.write(fd, (json.dumps(entry, ensure_ascii=False)
                              + "\n").encode("utf-8"))
            os.fsync(fd)
        finally:
            os.close(fd)
        os.replace(tmp, path)

    def flush_outbox(self) -> int:
        """Replay queued items; returns how many remain queued.

        Delivered items are removed atomically; failures stay queued
        with an incremented attempt count (dropped after
        _MAX_OUTBOX_ATTEMPTS replays so a poison entry cannot block
        the queue forever). Never raises.
        """
        if not self.outbox_path or not self.authoritative:
            return self.outbox_pending()
        with self._lock:
            entries = self._outbox_entries()
        if not entries:
            return 0
        remaining = []
        for entry in entries:
            # Ack events queued before the pending command_id was
            # known get bound at replay time; an ack no longer owed
            # on a command-bound backend is dropped, not replayed
            # into a certain 400.
            event_type = entry.get("event_type") or ""
            if event_type in (TAKEOVER_ACK_EVENT,
                              CONSENT_REVOKED_ACK_EVENT) \
                    and (entry.get("session_id") or "") \
                    in ("", self.session_id):
                payload = entry["body"].get("payload")
                if isinstance(payload, dict) \
                        and not payload.get("command_id"):
                    category = "control" \
                        if event_type == TAKEOVER_ACK_EVENT \
                        else "revocation"
                    resolved = self._resolve_ack_command(category)
                    if resolved is None:
                        continue
                    if resolved:
                        payload["command_id"] = resolved
            delivered = self._attempt(
                entry["resource"], entry["body"],
                entry.get("label") or "outbox",
                idempotency_key=entry["id"],
                event_type=entry.get("event_type") or "",
                session_id=entry.get("session_id") or "")
            if delivered:
                continue
            entry["attempts"] = int(entry.get("attempts") or 0) + 1
            if entry["attempts"] >= _MAX_OUTBOX_ATTEMPTS:
                log.warning("Dropping backend outbox entry after %d "
                            "attempts", entry["attempts"])
                continue
            remaining.append(entry)
        with self._lock:
            # Entries enqueued while flushing must not be lost.
            current = self._outbox_entries()
            known = {e["id"] for e in entries}
            remaining.extend(e for e in current if e["id"] not in known)
            try:
                self._rewrite_outbox(remaining)
            except OSError:
                log.warning("Backend outbox rewrite failed")
        return len(remaining)

    # -- transport -------------------------------------------------------------
    def _send(self, resource, body, label, idempotency_key,
              event_type="", session_id="") -> bool:
        """Send with retry; queue in the outbox on final failure."""
        if not self.configured:
            return False
        status = None
        for attempt in range(1, self.max_attempts + 1):
            status = self._attempt_status(
                resource, body, label,
                idempotency_key=idempotency_key,
                event_type=event_type, session_id=session_id)
            if status is not None and 200 <= status < 300:
                return True
            retryable = status is None or status == 429 or status >= 500
            if not retryable or attempt == self.max_attempts:
                break
            self._sleeper(self.retry_base_s * (2 ** (attempt - 1)))
        if status not in _NON_QUEUEABLE_STATUSES:
            self._enqueue({
                "id": idempotency_key, "resource": resource,
                "body": body, "label": label,
                "event_type": event_type, "session_id": session_id,
                "attempts": 0,
                "queued_at": datetime.now(timezone.utc).isoformat(),
            })
        return False

    def _attempt(self, resource, body, label, idempotency_key="",
                 event_type="", session_id="") -> bool:
        status = self._attempt_status(
            resource, body, label, idempotency_key=idempotency_key,
            event_type=event_type, session_id=session_id)
        return status is not None and 200 <= status < 300

    def _attempt_status(self, resource, body, label,
                        idempotency_key="", event_type="",
                        session_id=""):
        status, _ = self._request(
            "POST", resource, body, label,
            idempotency_key=idempotency_key, event_type=event_type,
            session_id=session_id)
        return status

    def _request(self, method, resource, body, label,
                 idempotency_key="", event_type="", session_id=""):
        """One HTTP attempt. Returns (status|None, parsed_json|None).

        Never raises; never logs URL, payload or credentials.
        """
        if not self.authoritative:
            return None, None
        try:
            data = None
            headers = {"Accept": "application/json"}
            if body is not None:
                data = json.dumps(body, default=str,
                                  ensure_ascii=False).encode("utf-8")
                headers["Content-Type"] = "application/json"
            if self._agent_secret:
                # Signed agent credential (backend design): canonical
                # METHOD\nPATH\nTIMESTAMP\nSHA256(body). Used instead
                # of a bearer token: disclosure/ack events are
                # agent-only and an owner token would be rejected.
                timestamp = int(time.time())
                path = urllib.parse.urlparse(
                    f"{self.base_url}/{resource}").path
                canonical = "\n".join([
                    method.upper(), path, str(timestamp),
                    hashlib.sha256(data or b"").hexdigest()])
                headers["X-Agent-Timestamp"] = str(timestamp)
                headers["X-Agent-Signature"] = "sha256=" + hmac.new(
                    self._agent_secret.encode("utf-8"),
                    canonical.encode("utf-8"),
                    hashlib.sha256).hexdigest()
                if event_type:
                    headers["X-Agent-Event-Signature"] = \
                        self.agent_signature(
                            session_id or self.session_id, event_type)
            elif self._api_token:
                headers["Authorization"] = f"Bearer {self._api_token}"
            if idempotency_key:
                headers["Idempotency-Key"] = idempotency_key
            request = urllib.request.Request(
                f"{self.base_url}/{resource}", data=data, method=method,
                headers=headers)
            response = self._opener(request, timeout=self.timeout)
            status, raw = self._read_response(response)
        except urllib.error.HTTPError as exc:
            log.warning("Backend sync %s failed: HTTP %s",
                        label, exc.code)
            return exc.code, None
        except Exception as exc:  # never raise into the meeting
            log.warning("Backend sync %s failed: %s",
                        label, type(exc).__name__)
            return None, None
        if status is not None and not 200 <= status < 300:
            log.warning("Backend sync %s failed: HTTP %s", label, status)
        parsed = None
        if raw:
            try:
                parsed = json.loads(raw.decode("utf-8")
                                    if isinstance(raw, (bytes, bytearray))
                                    else raw)
            except (ValueError, UnicodeDecodeError):
                parsed = None
        return status, parsed

    @staticmethod
    def _read_response(response):
        """Best-effort (status, body); supports fake openers."""
        status = getattr(response, "status", None)
        if status is None:
            getcode = getattr(response, "getcode", None)
            if callable(getcode):
                try:
                    status = getcode()
                except Exception:
                    status = None
        raw = None
        try:
            read = getattr(response, "read", None)
            if callable(read):
                try:
                    raw = read(_MAX_RESPONSE_BYTES)
                except TypeError:
                    raw = read()
        except Exception:
            raw = None
        try:
            close = getattr(response, "close", None)
            if callable(close):
                close()
        except Exception:
            pass
        return status, raw
