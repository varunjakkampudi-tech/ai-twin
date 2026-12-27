"""Server-side consent records with revocation (audit P0).

Consent is verified on the server before a paid session starts and again
on every turn, so revocation mid-meeting stops the twin. Records live in
a locked, atomic JSON store; a corrupted store fails closed (no consent).
Subject identifiers are stored only as SHA-256 hashes - the store never
holds raw emails, phone numbers or participant identities.

Scopes: ``meeting`` (AI representative present), ``notes`` (structured
notes retained), ``recording`` (audio/video recording). A grant for one
scope never implies another.
"""
from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

from ._store import StoreCorruptError, atomic_write_json, file_lock, read_json

SCOPES = ("meeting", "notes", "recording")
POLICY_VERSION = "2026-12-25"
DEFAULT_TTL_HOURS = 24 * 30


class ConsentError(RuntimeError):
    """Consent missing, expired, revoked or unverifiable. Fail closed."""


def subject_hash(subject_id: str) -> str:
    subject = (subject_id or "").strip().lower()
    if not subject:
        raise ConsentError("Empty consent subject")
    return hashlib.sha256(subject.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class ConsentRecord:
    subject: str        # sha256 hash, never the raw identifier
    scope: str
    granted_at: str
    expires_at: str
    revoked_at: str = ""
    policy_version: str = POLICY_VERSION
    method: str = ""    # e.g. signed-form, email-confirmation, onboarding-ui

    def active(self, when=None) -> bool:
        now = when or datetime.now(timezone.utc)
        return not self.revoked_at and datetime.fromisoformat(self.expires_at) > now


class ConsentStore:
    def __init__(self, path):
        self.path = Path(path)
        # Stat-keyed read cache: require() runs per participant/scope
        # on every turn and every 2s watchdog poll. The cache is only
        # used when (inode, mtime_ns, size) are unchanged, so a grant
        # or revocation written by any process is seen immediately.
        self._cache_key = None
        self._cache_data = None

    def _stat_key(self):
        try:
            st = self.path.stat()
        except OSError:
            return None
        return (st.st_ino, st.st_mtime_ns, st.st_size)

    def _load_locked(self) -> dict:
        import copy
        key = self._stat_key()
        if key is not None and key == self._cache_key \
                and self._cache_data is not None:
            return copy.deepcopy(self._cache_data)
        try:
            data = read_json(self.path)
        except StoreCorruptError as exc:
            raise ConsentError(f"Consent store unverifiable: {exc}") from exc
        if data is None:
            return {"version": 1, "records": []}
        if not isinstance(data, dict) or data.get("version") != 1 \
                or not isinstance(data.get("records"), list):
            raise ConsentError("Consent store schema invalid; refusing consent")
        for rec in data["records"]:
            if not isinstance(rec, dict) \
                    or not re.fullmatch(r"[0-9a-f]{64}", str(rec.get("subject", ""))) \
                    or rec.get("scope") not in SCOPES:
                raise ConsentError("Consent record invalid; refusing consent")
            for field_name in ("granted_at", "expires_at"):
                try:
                    parsed = datetime.fromisoformat(str(rec.get(field_name, "")))
                except ValueError:
                    raise ConsentError("Consent record timestamp invalid")
                if parsed.tzinfo is None:
                    raise ConsentError("Consent record timestamp needs timezone")
        self._cache_key = self._stat_key()
        self._cache_data = copy.deepcopy(data)
        return data

    def grant(self, subject_id, scope, ttl_hours=DEFAULT_TTL_HOURS,
              method="", when=None) -> ConsentRecord:
        if scope not in SCOPES:
            raise ConsentError(f"Unknown consent scope: {scope!r}")
        if isinstance(ttl_hours, bool) \
                or not isinstance(ttl_hours, (int, float)) \
                or not 0 < ttl_hours <= 24 * 366:
            raise ConsentError("Consent TTL must be within one year")
        now = when or datetime.now(timezone.utc)
        if now.tzinfo is None:
            raise ConsentError("Consent grant time needs a timezone")
        record = ConsentRecord(
            subject=subject_hash(subject_id), scope=scope,
            granted_at=now.isoformat(timespec="seconds"),
            expires_at=(now + timedelta(hours=ttl_hours)).isoformat(timespec="seconds"),
            method=str(method or "")[:80])
        with file_lock(self.path):
            data = self._load_locked()
            data["records"] = [r for r in data["records"]
                               if not (r["subject"] == record.subject
                                       and r["scope"] == scope)]
            data["records"].append(record.__dict__)
            atomic_write_json(self.path, data)
        return record

    def revoke(self, subject_id, scope=None, when=None) -> int:
        """Revoke one scope (or all). Returns records revoked. Immediate."""
        if scope is not None and scope not in SCOPES:
            raise ConsentError(f"Unknown consent scope: {scope!r}")
        when = when or datetime.now(timezone.utc)
        if when.tzinfo is None:
            raise ConsentError("Consent revoke time needs a timezone")
        now = when.isoformat(timespec="seconds")
        digest = subject_hash(subject_id)
        revoked = 0
        with file_lock(self.path):
            data = self._load_locked()
            for rec in data["records"]:
                if rec["subject"] == digest and not rec.get("revoked_at") \
                        and (scope is None or rec["scope"] == scope):
                    rec["revoked_at"] = now
                    revoked += 1
            atomic_write_json(self.path, data)
        return revoked

    def record_for(self, subject_id, scope):
        digest = subject_hash(subject_id)
        # Fast path: unchanged file (stat key) -> cached records.
        # Writes are atomic replace, so a changed stat always means a
        # grant/revocation to re-read under the lock below.
        key = self._stat_key()
        if key is not None and key == self._cache_key \
                and self._cache_data is not None:
            data = self._cache_data
        else:
            with file_lock(self.path):
                data = self._load_locked()
        for rec in data["records"]:
            if rec["subject"] == digest and rec["scope"] == scope:
                return ConsentRecord(**{k: rec.get(k, "") for k in
                                        ("subject", "scope", "granted_at",
                                         "expires_at", "revoked_at",
                                         "policy_version", "method")})
        return None

    def has_consent(self, subject_id, scope, when=None) -> bool:
        try:
            record = self.record_for(subject_id, scope)
        except ConsentError:
            return False
        return bool(record and record.active(when))

    def require(self, subject_id, scope, when=None) -> ConsentRecord:
        """Raise ConsentError unless active consent exists for the scope."""
        if scope not in SCOPES:
            raise ConsentError(f"Unknown consent scope: {scope!r}")
        record = self.record_for(subject_id, scope)
        if record is None:
            raise ConsentError(f"No {scope} consent on record; refusing to start")
        if record.revoked_at:
            raise ConsentError(f"{scope} consent was revoked; refusing to continue")
        if not record.active(when):
            raise ConsentError(f"{scope} consent expired; refusing to start")
        return record


# -- Per-participant authentication (audit #2 item 2) --------------------
# Consent must hold for EVERY human participant, not just the first one
# whose metadata carried a subject. A participant with no authenticated
# consent_subject (missing/malformed metadata, unknown subject, revoked
# or expired record) fails closed: the session must not start, and a
# late joiner in that state ends/pauses the live session.
# Only server-minted agent-kind participants (the Simli avatar, kind
# PARTICIPANT_KIND_AGENT=4 in livekit-agents 1.8.13) are exempt - a
# human cannot mint an agent token, whereas name/identity are
# participant-chosen and are never trusted for exemption.
AGENT_PARTICIPANT_KIND = 4
_AGENT_KIND_NAMES = {"agent", "participant_kind_agent"}


def is_agent_participant(participant) -> bool:
    kind = getattr(participant, "kind", None)
    if isinstance(kind, bool):
        return False
    if isinstance(kind, int):
        return kind == AGENT_PARTICIPANT_KIND
    return str(kind or "").strip().lower() in _AGENT_KIND_NAMES


def participant_consent_subject(participant) -> str:
    """Authenticated consent subject from token metadata, else "".

    Identity/name are never treated as consent.
    """
    import json
    metadata = getattr(participant, "metadata", "") or ""
    try:
        data = json.loads(metadata) if isinstance(metadata, str) else metadata
    except ValueError:
        return ""
    if isinstance(data, dict):
        subject = data.get("consent_subject")
        if isinstance(subject, str) and len(subject.strip()) <= 200:
            return subject.strip()
    return ""


def verify_participants(store, participants, scopes=("meeting", "notes"),
                        when=None) -> dict:
    """Require active consent for every human participant.

    Returns {identity: subject}. Raises ConsentError on the first
    unknown/unconsented human participant (fail closed).
    """
    verified = {}
    for participant in participants or []:
        if is_agent_participant(participant):
            continue
        subject = participant_consent_subject(participant)
        identity = str(getattr(participant, "identity", "") or "")
        if not subject:
            raise ConsentError(
                "Participant without authenticated consent subject "
                f"(identity={identity or 'unknown'}); refusing session")
        for scope in scopes:
            store.require(subject, scope, when)
        verified[identity or subject] = subject
    return verified
