"""Structured session notes: attendees, Q&A, requirements, actions, follow-ups.

Privacy rules (audit P0/P1):
- Encryption at rest: with a key, notes are written ONLY as AES-256-GCM
  ciphertext (``.json.enc`` / ``.md.enc``); no plaintext copy is left.
  ``require_encryption=True`` (live default) refuses to write plaintext
  when no key is configured - fail closed, never silently downgrade.
- Retention: ``cleanup_retention`` deletes note files older than the
  retention window. It runs at session finish AND standalone via
  scripts/retention_cleanup.py (cron/systemd timer), so expiry does not
  depend on a future session happening (audit #2 item 16).
- Minimisation: government-ID / payment-card shaped numbers are redacted
  before they can enter notes.
- Files are owner-only (0600) in an owner-only directory (0700), and the
  session id can never escape the notes directory.
"""
from __future__ import annotations

import base64
import json
import logging
import os
import re
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

log = logging.getLogger("ai-twin-agent")

ENCRYPTION_ALG = "AES-256-GCM"
DEFAULT_RETENTION_DAYS = 30


class NotesError(RuntimeError):
    pass


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


# Aadhaar-shaped (4-4-4 digits), card-shaped (13-19 digits with separators),
# and long digit runs. Contact details the client asks us to use (email,
# phone) are kept - they are the follow-up channel; identity/payment
# numbers never are.
_SENSITIVE = [
    re.compile(r"\b\d{4}[ -]\d{4}[ -]\d{4}\b"),
    re.compile(r"\b(?:\d[ -]?){13,19}\b"),
    # PAN-shaped identity numbers (ABCDE1234F).
    re.compile(r"\b[A-Za-z]{5}\d{4}[A-Za-z]\b"),
    # Provider API-key / bearer credential shapes.
    re.compile(r"\b(?:sk|gsk|xai)[\-_][A-Za-z0-9_\-]{8,}\b"),
    re.compile(r"\bAIza[0-9A-Za-z_\-]{10,}\b"),
    re.compile(r"(?i)\bbearer\s+[A-Za-z0-9_\-\.]{12,}\b"),
    # Labelled secrets: "otp is 123456", "password: hunter2", "cvv 123".
    re.compile(r"(?i)\b(otp|one[- ]time (?:code|password)|password|passwd|"
               r"cvv|pin)\b(\s*(?:is|:|=)?\s*)\S+"),
]


def redact_sensitive(text: str) -> str:
    out = text or ""
    for pattern in _SENSITIVE:
        if pattern.groups >= 2:  # labelled secret: keep the label
            out = pattern.sub(r"\1\2[redacted]", out)
        else:
            out = pattern.sub("[redacted]", out)
    return out


def load_encryption_key(raw: str) -> bytes:
    """Decode a base64 32-byte key; raise NotesError on anything else."""
    try:
        key = base64.b64decode((raw or "").strip(), validate=True)
    except Exception as exc:
        raise NotesError("NOTES_ENCRYPTION_KEY must be base64") from exc
    if len(key) != 32:
        raise NotesError(
            f"NOTES_ENCRYPTION_KEY must decode to 32 bytes, got {len(key)}")
    return key


def _encrypt(key: bytes, plaintext: str, associated: str) -> str:
    try:
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    except ImportError as exc:
        raise NotesError(
            "cryptography package required for encrypted notes; "
            "refusing to write plaintext instead") from exc
    nonce = os.urandom(12)
    ciphertext = AESGCM(key).encrypt(
        nonce, plaintext.encode("utf-8"), associated.encode("utf-8"))
    return json.dumps({
        "alg": ENCRYPTION_ALG, "version": 1,
        "nonce": base64.b64encode(nonce).decode(),
        "ciphertext": base64.b64encode(ciphertext).decode(),
    }, indent=2)


def decrypt_notes_text(envelope: str, key: bytes, associated: str) -> str:
    """Decrypt one ``.enc`` envelope; tampering/wrong key raises NotesError."""
    try:
        data = json.loads(envelope)
        if data.get("alg") != ENCRYPTION_ALG or data.get("version") != 1:
            raise NotesError("Unknown notes encryption envelope")
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
        plaintext = AESGCM(key).decrypt(
            base64.b64decode(data["nonce"]),
            base64.b64decode(data["ciphertext"]),
            associated.encode("utf-8"))
        return plaintext.decode("utf-8")
    except NotesError:
        raise
    except Exception as exc:
        raise NotesError("Notes decryption failed (wrong key or tampered file)") from exc


_RETAINED_STORES = ("usage-ledger.json", "consent.json")
_NOTE_SUFFIXES = (".json", ".md", ".enc")


def cleanup_retention(directory, retention_days=DEFAULT_RETENTION_DAYS,
                      now=None, dry_run=False) -> dict:
    """Delete expired session notes; standalone, session-independent.

    Safe to run from cron/a timer when no session is live (and harmless
    during one: only files older than the retention window go). Walks
    the sessions directory recursively so per-session subdirectories are
    covered; the usage ledger and consent store are never touched, and
    only note-shaped files (``*.json``/``*.md``/``*.enc``) are deleted.
    Returns {"deleted": [Path], "kept": int, "dry_run": bool}.
    """
    if retention_days <= 0:
        raise NotesError("retention_days must be positive")
    directory = Path(directory)
    result = {"deleted": [], "kept": 0, "dry_run": bool(dry_run)}
    if not directory.exists():
        return result
    cutoff = (now if now is not None else time.time()) - retention_days * 86400
    for path in sorted(directory.rglob("*")):
        if not path.is_file() or path.suffix not in _NOTE_SUFFIXES:
            continue
        if path.name in _RETAINED_STORES:
            continue
        if path.stat().st_mtime < cutoff:
            if not dry_run:
                path.unlink()
            result["deleted"].append(path)
        else:
            result["kept"] += 1
    return result


def purge_expired(directory, retention_days=DEFAULT_RETENTION_DAYS, now=None) -> list:
    """Back-compat wrapper: deleted paths from cleanup_retention()."""
    return cleanup_retention(directory, retention_days, now)["deleted"]


# Deterministic extraction from normal (LLM) turns, so requirements and
# next steps are captured even when no canned/knowledge reply fires.
# Keyword-based on purpose: no extra LLM call, no invented detail - the
# client's own words are stored (redacted, deduped).
_REQUIREMENT_INTENT = re.compile(
    r"(\b(i|we) (need|want|require|are looking for|am looking for)\b|"
    r"\bour requirement is\b|\blooking for (a|an)\b|"
    r"కావాలి|అవసరం|चाहिए|जरूरत|"
    r"\b(kavali|kaavali|chahiye)\b)", re.I)
_FEATURE_NOUNS = re.compile(
    r"\b(website|web ?site|app|application|booking|e-?commerce|online store|"
    r"online ordering|payments?|whatsapp|seo|logo|branding|chatbot|"
    r"dashboard|portal|redesign|landing page)\b|"
    r"వెబ్‌?సైట్|యాప్|బుకింగ్|वेबसाइट|ऐप|बुकिंग", re.I)
_NEXT_STEP_INTENT = re.compile(
    r"(\b(send|share) (me )?(the )?(proposal|details|quotation|quote|"
    r"information)\b|"
    r"\b(schedule|book|arrange) (a )?(call|demo|meeting)\b|"
    r"\b(call|contact|reach) me\b|\bfollow up\b|\bnext steps?\b|"
    r"\b(send|share) .{0,24}\b(whatsapp|email)\b|"
    r"కాల్ చేయండి|పంపండి|संपर्क (कीजिए|करें)|कॉल कीजिए|भेजिए|"
    r"\b(call cheyyandi|pampandi|call kijiye|bhejiye|sampark kijiye)\b)",
    re.I)
_FOLLOW_UP_INTENT = re.compile(
    r"(\b(please )?(confirm|check) (and|then) (tell|let) (me|us)\b|"
    r"\blet (me|us) know\b|"
    r"ధృవీకరించి చెప్పండి|पुष्टि करके बताइए)", re.I)


def has_next_step_intent(text: str) -> bool:
    """True for schedule/send/contact-me turns (conversation, not facts)."""
    return bool(_NEXT_STEP_INTENT.search(text or ""))


@dataclass
class SessionNotes:
    session_id: str
    platform: str = ""            # zoom | teams | meet | livekit
    client: str = ""
    goal: str = ""
    attendees: list = field(default_factory=list)
    started_at: str = field(default_factory=_now)
    ended_at: str = ""
    disclosure_given: bool = False
    consent_scope: str = ""       # scopes verified server-side, e.g. "meeting,notes"
    qa: list = field(default_factory=list)            # {question, answer, source}
    requirements: list = field(default_factory=list)  # strings
    action_items: list = field(default_factory=list)  # {task, owner, due}
    follow_ups: list = field(default_factory=list)    # open questions owed an answer
    next_steps: list = field(default_factory=list)    # agreed/requested next steps
    latency_summary: dict = field(default_factory=dict)
    minutes_used: float = 0.0
    retention_days: int = DEFAULT_RETENTION_DAYS

    def add_qa(self, question, answer, source="knowledge"):
        self.qa.append({"question": redact_sensitive(question.strip()),
                        "answer": redact_sensitive(answer.strip()),
                        "source": source})

    def add_requirement(self, text):
        text = redact_sensitive(text.strip())
        if text and text not in self.requirements:
            self.requirements.append(text)

    def add_action(self, task, owner="team", due=""):
        if task.strip():
            self.action_items.append(
                {"task": redact_sensitive(task.strip()), "owner": owner, "due": due})

    def add_follow_up(self, question):
        question = redact_sensitive(question.strip())
        if question and question not in self.follow_ups:
            self.follow_ups.append(question)

    def add_next_step(self, text):
        text = redact_sensitive(text.strip())
        if text and text not in self.next_steps:
            self.next_steps.append(text)

    def extract_from_turn(self, text, speaker="client"):
        """Capture requirements/next steps/follow-ups from a normal turn.

        Called for LLM (conversational) turns. Stores the client's own
        words only; returns the kinds captured, for tests/logging.
        """
        stripped = (text or "").strip()
        if not stripped:
            return []
        captured = []
        if _REQUIREMENT_INTENT.search(stripped) and (
                _FEATURE_NOUNS.search(stripped)
                or re.search(r"\b(i|we) (need|want|require)\b",
                             stripped, re.I)):
            self.add_requirement(stripped)
            captured.append("requirement")
        if _NEXT_STEP_INTENT.search(stripped):
            self.add_next_step(stripped)
            captured.append("next_step")
        if _FOLLOW_UP_INTENT.search(stripped):
            self.add_follow_up(stripped)
            captured.append("follow_up")
        # Competitor fix (Otter/Read: no owners/dates): structured
        # action items with explicit owner or "unassigned", never guessed.
        try:
            from datetime import date
            try:
                from .competitor_features import extract_action_items, extract_decisions, extract_open_questions
            except ImportError:
                from competitor_features import extract_action_items, extract_decisions, extract_open_questions
            utt = [{"speaker": speaker, "text": stripped}]
            for item in extract_action_items(utt, reference=date.today(), known_names=self.attendees):
                if not any(a["task"] == item.task for a in self.action_items):
                    self.add_action(item.task, owner=item.owner, due=item.due or "")
                    captured.append("action_item")
            for d in extract_decisions(utt):
                self.add_next_step(d)
            for q in extract_open_questions(utt):
                self.add_follow_up(q)
        except Exception as exc:
            # Extraction is best-effort; the turn itself is already
            # captured above. Log the failure type only -- never the
            # utterance, which is client content.
            log.warning("notes extraction failed: %s",
                        type(exc).__name__)
        return captured

    def finish(self, latency_summary=None, minutes_used=0.0):
        self.ended_at = _now()
        if latency_summary:
            self.latency_summary = latency_summary
        self.minutes_used = round(float(minutes_used), 2)
        return self

    def to_dict(self):
        return {
            "session_id": self.session_id, "platform": self.platform,
            "client": self.client, "goal": self.goal,
            "attendees": self.attendees, "started_at": self.started_at,
            "ended_at": self.ended_at, "disclosure_given": self.disclosure_given,
            "consent_scope": self.consent_scope,
            "qa": self.qa, "requirements": self.requirements,
            "action_items": self.action_items, "follow_ups": self.follow_ups,
            "next_steps": self.next_steps,
            "latency_summary": self.latency_summary,
            "minutes_used": self.minutes_used,
            "retention_days": self.retention_days,
        }

    def to_markdown(self) -> str:
        lines = [
            f"# Meeting notes - {self.client or 'Client meeting'}",
            "",
            f"- Session: `{self.session_id}` ({self.platform or 'platform not recorded'})",
            f"- Started: {self.started_at}  Ended: {self.ended_at or 'in progress'}",
            f"- Attendees: {', '.join(self.attendees) or 'not recorded'}",
            f"- AI disclosure given: {'yes' if self.disclosure_given else 'NO - check recording'}",
            f"- Consent scopes verified: {self.consent_scope or 'not recorded'}",
            f"- Goal: {self.goal or 'not recorded'}",
            f"- Minutes used: {self.minutes_used}",
            f"- Retention: delete after {self.retention_days} days",
            "", "## Requirements", "",
        ]
        lines += [f"- {r}" for r in self.requirements] or ["- None captured"]
        lines += ["", "## Questions and answers", ""]
        for item in self.qa:
            lines += [f"**Q:** {item['question']}", f"**A ({item['source']}):** {item['answer']}", ""]
        if not self.qa:
            lines.append("- None captured")
        lines += ["", "## Action items", ""]
        lines += [
            f"- [ ] {a['task']} (owner: {a['owner']}{', due: ' + a['due'] if a['due'] else ''})"
            for a in self.action_items
        ] or ["- None captured"]
        lines += ["", "## Follow-ups owed (answer in writing)", ""]
        lines += [f"- {q}" for q in self.follow_ups] or ["- None"]
        lines += ["", "## Next steps", ""]
        lines += [f"- {s}" for s in self.next_steps] or ["- None captured"]
        if self.latency_summary:
            lines += ["", "## Latency", "", f"```json\n{json.dumps(self.latency_summary, indent=2)}\n```"]
        return "\n".join(lines) + "\n"

    def write(self, directory, encryption_key=None, require_encryption=False):
        """Write JSON + Markdown notes, encrypted when a key is given.

        With ``require_encryption`` and no key, raises NotesError and
        writes nothing (live sessions must never fall back to plaintext).
        """
        if require_encryption and not encryption_key:
            raise NotesError(
                "NOTES_ENCRYPTION_KEY is required for live notes; "
                "refusing to write plaintext meeting notes")
        directory = Path(directory)
        directory.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(directory, 0o700)
        except OSError:
            pass
        safe = re.sub(r"[^A-Za-z0-9_.-]+", "-", self.session_id).strip("-.") or "session"
        json_text = json.dumps(self.to_dict(), indent=2, ensure_ascii=False)
        md_text = self.to_markdown()
        written = []
        for suffix, text in ((".json", json_text), (".md", md_text)):
            if encryption_key:
                path = directory / f"{safe}{suffix}.enc"
                payload = _encrypt(encryption_key, text, f"{safe}{suffix}")
            else:
                path = directory / f"{safe}{suffix}"
                payload = text
            if path.resolve().parent != directory.resolve():
                raise NotesError("Notes path escapes the notes directory")
            flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC
            if hasattr(os, "O_NOFOLLOW"):  # never write through a symlink
                flags |= os.O_NOFOLLOW
            fd = os.open(path, flags, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(payload)
            os.chmod(path, 0o600)
            written.append(path)
        return tuple(written)
