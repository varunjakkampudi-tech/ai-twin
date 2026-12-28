"""Meeting toolkit: exports, reminders, glossary, consent receipt, forecast.

Zero-credit, pure-stdlib, deterministic helpers that close the gaps
customers complain about in rival meeting/avatar tools (see
docs/COMPETITOR-FEATURES-2026-12-28.md for provenance):

1. Export formats rivals paywall or omit: action-item CSV (formula-
   injection safe), SRT/WebVTT captions, iCalendar (.ics) reminders,
   and a plain-text summary that pastes cleanly into WhatsApp/email.
2. Action-item reminders: overdue / due-today / due-soon buckets with
   a next-reminder date and per-owner message drafts. Nothing is sent;
   a human approves and sends, like every other follow-up here.
3. Multilingual captions glossary: per-client terms with known STT
   mishearings and Telugu/Hindi forms. Produces the STT keyterm list,
   corrects known mishearings in transcripts/captions, and wraps
   caption cues to broadcast line limits. It never machine-translates
   and never invents a correction it was not taught.
4. Consent receipt: a human-readable + machine-verifiable record of
   exactly which scopes were granted, when, until when, and how to
   revoke -- the opposite of delegating consent to the customer.
   Subject identifiers appear only as their existing SHA-256 hash.
5. Usage forecast alerts: burn-rate projection of included minutes
   with 50/80/95% threshold alerts and a projected exhaustion date,
   so a bill is never a surprise. Low-data forecasts say so.

Privacy: operates only on data the caller already holds. Exports run
through the same sensitive-number redaction as session notes. This
module stores nothing, sends nothing, and imports no provider SDK,
so it is unit-testable offline and safe to wire in later.
"""
from __future__ import annotations

import csv
import hashlib
import hmac
import io
import json
import math
import re
import textwrap
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone

try:  # package import (agent) and plain-module import (scripts/tests)
    from .consent import POLICY_VERSION, SCOPES
    from .notes import redact_sensitive
except ImportError:  # pragma: no cover - exercised by script imports
    from consent import POLICY_VERSION, SCOPES
    from notes import redact_sensitive

__all__ = [
    "action_items_to_csv", "action_items_to_ics", "summary_to_text",
    "transcript_to_srt", "transcript_to_vtt",
    "reminder_schedule", "reminder_messages",
    "Glossary", "GlossaryTerm", "default_glossary", "caption_cues",
    "build_consent_receipt", "verify_consent_receipt",
    "consent_receipt_to_text", "forecast_usage",
]


def _clean(value) -> str:
    """Stringify + redact sensitive numbers for any exported text."""
    return redact_sensitive(str(value or "").strip())


def _as_date(value) -> date | None:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, str) and value.strip():
        try:
            return date.fromisoformat(value.strip()[:10])
        except ValueError:
            return None
    return None


# --------------------------------------------------------------------------
# 1. Export formats (CSV / SRT / VTT / ICS / plain text)
# --------------------------------------------------------------------------

def _csv_safe(value: str) -> str:
    """Neutralise spreadsheet formula injection (=, +, -, @, tab, CR)."""
    text = _clean(value)
    if text[:1] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + text
    return text


def action_items_to_csv(action_items: list[dict]) -> str:
    """Action items as CSV a spreadsheet/CRM can open directly.

    Columns: task, owner, due, status. Unassigned owners and missing
    due dates stay explicit ("unassigned" / "") instead of vanishing,
    which is how rival summaries quietly lose who owes what.
    """
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow(["task", "owner", "due", "status"])
    for item in action_items or []:
        if not isinstance(item, dict):
            continue
        writer.writerow([
            _csv_safe(item.get("task")),
            _csv_safe(item.get("owner") or "unassigned"),
            _csv_safe(item.get("due")),
            _csv_safe(item.get("status") or "open"),
        ])
    return buf.getvalue()


def _cue_times(utterances: list[dict]) -> list[tuple[float, float, str, str]]:
    """(start_s, end_s, speaker, text) with sane sequential fallbacks.

    Uses start_s/end_s (or start/end) when present and valid; otherwise
    lays cues end-to-end at a reading-speed estimate so an untimed
    transcript still exports as usable captions. Cues never overlap
    and never end before they start.
    """
    cues = []
    cursor = 0.0
    for utt in utterances or []:
        if not isinstance(utt, dict):
            continue
        text = _clean(utt.get("text"))
        if not text:
            continue
        start = utt.get("start_s", utt.get("start"))
        end = utt.get("end_s", utt.get("end"))
        start = float(start) if _is_number(start) else cursor
        start = max(start, cursor, 0.0)
        if _is_number(end) and float(end) > start:
            end = float(end)
        else:
            # ~15 chars/sec reading speed, min 1.2s; no upper cap, or a
            # long untimed turn would be squeezed/truncated.
            end = start + max(1.2, len(text) / 15.0)
        speaker = " ".join(_clean(utt.get("speaker")).split())
        # Long turns split into sequential sub-cues instead of being
        # truncated to two display lines: caption exports must never
        # silently drop transcript text (the rival complaint).
        chunks = _split_caption_text(text, speaker)
        span = end - start
        total_chars = sum(len(c) for c in chunks) or 1
        offset = 0.0
        for index, chunk in enumerate(chunks):
            chunk_end = end if index == len(chunks) - 1 else \
                start + span * (offset + len(chunk)) / total_chars
            cues.append((start + span * offset / total_chars,
                         max(chunk_end, start + span * offset / total_chars),
                         speaker, chunk))
            offset += len(chunk)
        cursor = end
    return cues


def _is_number(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) \
        and math.isfinite(value)


def _timestamp(seconds: float, *, comma: bool) -> str:
    total_ms = int(round(max(seconds, 0.0) * 1000))
    hours, rem = divmod(total_ms, 3_600_000)
    minutes, rem = divmod(rem, 60_000)
    secs, ms = divmod(rem, 1000)
    sep = "," if comma else "."
    return f"{hours:02d}:{minutes:02d}:{secs:02d}{sep}{ms:03d}"


def _split_caption_text(text: str, speaker: str = "",
                        width: int = 42) -> list[str]:
    """Split a turn into <=2-line chunks; no text is ever dropped."""
    budget = max(20, 2 * width - (len(speaker) + 2 if speaker else 0))
    lines = textwrap.wrap(text, width=width) or [text]
    chunks, current = [], ""
    for line in lines:
        candidate = f"{current} {line}".strip()
        if current and len(candidate) > budget:
            chunks.append(current)
            current = line
        else:
            current = candidate
    if current:
        chunks.append(current)
    return chunks or [text]


def _wrap_caption(text: str, width: int = 42) -> str:
    """Broadcast-style caption wrap: <=42 chars/line, all lines kept."""
    return "\n".join(textwrap.wrap(text, width=width) or [text])


def transcript_to_srt(utterances: list[dict]) -> str:
    """SubRip captions with speaker labels, from timed/untimed turns."""
    blocks = []
    for idx, (start, end, speaker, text) in enumerate(
            _cue_times(utterances), start=1):
        label = f"{speaker}: " if speaker else ""
        safe = (label + text).replace("-->", "->")
        blocks.append(
            f"{idx}\n{_timestamp(start, comma=True)} --> "
            f"{_timestamp(end, comma=True)}\n{_wrap_caption(safe)}")
    return "\n\n".join(blocks) + ("\n" if blocks else "")


def transcript_to_vtt(utterances: list[dict]) -> str:
    """WebVTT captions (browser <track> ready) with voice tags."""
    blocks = ["WEBVTT"]
    for start, end, speaker, text in _cue_times(utterances):
        # Escape markup (speaker included) so transcript text can never
        # inject VTT/HTML; wrap first so entities are never split.
        def esc(value: str) -> str:
            return (value.replace("&", "&amp;").replace("<", "&lt;")
                    .replace(">", "&gt;").replace("-->", "->"))
        voice = f"<v {esc(speaker)}>" if speaker else ""
        body = "\n".join(esc(line)
                           for line in _wrap_caption(text).split("\n"))
        blocks.append(
            f"{_timestamp(start, comma=False)} --> "
            f"{_timestamp(end, comma=False)}\n{voice}{body}")
    return "\n\n".join(blocks) + "\n"


def _ics_escape(text: str) -> str:
    return (text.replace("\\", "\\\\").replace(";", "\\;")
            .replace(",", "\\,").replace("\r\n", "\\n").replace("\n", "\\n"))


def _ics_fold(line: str) -> str:
    """Fold long content lines at 75 octets (RFC 5545), UTF-8 safe."""
    raw = line.encode("utf-8")
    if len(raw) <= 75:
        return line
    parts, current = [], b""
    for char in line:
        encoded = char.encode("utf-8")
        if len(current) + len(encoded) > 74:
            parts.append(current.decode("utf-8"))
            current = b" "
        current += encoded
    parts.append(current.decode("utf-8"))
    return "\r\n".join(parts)


def action_items_to_ics(action_items: list[dict], *,
                        calendar_name: str = "AI Twin action items",
                        generated_at: datetime | None = None) -> str:
    """All-day calendar events (with a day-before alarm) per dated item.

    Items without a parseable due date are skipped here and reported
    by reminder_schedule() as needing review -- never silently dated.
    UIDs are deterministic hashes, so re-importing an updated export
    updates the same events instead of duplicating them.
    """
    stamp_at = generated_at or datetime.now(timezone.utc)
    if stamp_at.tzinfo is None:  # naive means UTC here, not local time
        stamp_at = stamp_at.replace(tzinfo=timezone.utc)
    stamp = stamp_at.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    lines = ["BEGIN:VCALENDAR", "VERSION:2.0",
             "PRODID:-//AI Twin//Meeting Toolkit//EN",
             f"X-WR-CALNAME:{_ics_escape(_clean(calendar_name))}"]
    for index, item in enumerate(action_items or []):
        if not isinstance(item, dict):
            continue
        due = _as_date(item.get("due"))
        task = _clean(item.get("task"))
        if due is None or not task or str(
                item.get("status") or "open").strip().lower() in _DONE:
            continue
        owner = _clean(item.get("owner") or "unassigned")
        uid_src = f"{index}|{task}|{owner}|{due.isoformat()}"
        uid = hashlib.sha256(uid_src.encode("utf-8")).hexdigest()[:24]
        lines += [
            "BEGIN:VEVENT",
            f"UID:{uid}@ai-twin",
            f"DTSTAMP:{stamp}",
            f"DTSTART;VALUE=DATE:{due.strftime('%Y%m%d')}",
            f"DTEND;VALUE=DATE:{(due + timedelta(days=1)).strftime('%Y%m%d')}",
            f"SUMMARY:{_ics_escape(task)}",
            f"DESCRIPTION:{_ics_escape(f'Owner: {owner}. From AI Twin meeting notes.')}",
            "BEGIN:VALARM", "TRIGGER:-P1D", "ACTION:DISPLAY",
            f"DESCRIPTION:{_ics_escape('Due tomorrow: ' + task)}",
            "END:VALARM", "END:VEVENT",
        ]
    lines.append("END:VCALENDAR")
    return "\r\n".join(_ics_fold(line) for line in lines) + "\r\n"


def summary_to_text(notes: dict) -> str:
    """Plain-text summary that pastes cleanly into WhatsApp/email.

    Accepts a SessionNotes.to_dict()-shaped mapping. No markdown
    tables or HTML; disclosure and consent state stay at the top so
    a forwarded summary still shows the meeting was disclosed.
    """
    notes = notes if isinstance(notes, dict) else {}
    client = _clean(notes.get("client")) or "Client meeting"
    lines = [f"Meeting summary - {client}", ""]
    lines.append("AI disclosure given: "
                 + ("yes" if notes.get("disclosure_given")
                    else "NO - check before sharing"))
    if notes.get("consent_scope"):
        lines.append(f"Consent scopes verified: {_clean(notes['consent_scope'])}")
    if notes.get("goal"):
        lines.append(f"Goal: {_clean(notes['goal'])}")

    def section(title, values):
        lines.extend(["", title])
        cleaned = [_clean(v) for v in values or [] if _clean(v)]
        lines.extend([f"- {v}" for v in cleaned] or ["- None captured"])

    section("Requirements", notes.get("requirements"))
    lines.extend(["", "Action items"])
    actions = [a for a in notes.get("action_items") or []
               if isinstance(a, dict) and _clean(a.get("task"))]
    if actions:
        for a in actions:
            due = f", due {_clean(a['due'])}" if a.get("due") else ", no due date"
            box = "x" if str(a.get("status") or "").strip().lower() \
                in _DONE else " "
            lines.append(f"- [{box}] {_clean(a['task'])} "
                         f"(owner: {_clean(a.get('owner') or 'unassigned')}{due})")
    else:
        lines.append("- None captured")
    section("Follow-ups owed (answer in writing)", notes.get("follow_ups"))
    section("Next steps", notes.get("next_steps"))
    return "\n".join(lines) + "\n"


# --------------------------------------------------------------------------
# 2. Action-item reminders (drafts only; a human sends)
# --------------------------------------------------------------------------

_DONE = {"done", "completed", "closed", "cancelled", "canceled"}


def reminder_schedule(action_items: list[dict], *, today: date,
                      lead_days: int = 2) -> dict:
    """Bucket open action items by urgency relative to ``today``.

    Returns {overdue, due_today, due_soon, upcoming, needs_review,
    counts}. Each entry gains days_until_due, urgency and
    next_reminder_on (overdue/today: today; due-soon: today;
    upcoming: due - lead_days). Undated or unparseable items land in
    needs_review with the reason -- they are never dropped or guessed.
    Unassigned owners are flagged on every entry.
    """
    if lead_days < 0:
        raise ValueError("lead_days must be non-negative")
    buckets = {"overdue": [], "due_today": [], "due_soon": [],
               "upcoming": [], "needs_review": []}
    for item in action_items or []:
        if not isinstance(item, dict):
            continue
        status = str(item.get("status") or "open").strip().lower()
        if status in _DONE:
            continue
        task = _clean(item.get("task"))
        if not task:
            continue
        owner = _clean(item.get("owner") or "unassigned")
        entry = {"task": task, "owner": owner,
                 "unassigned": owner.lower() == "unassigned",
                 "due": _clean(item.get("due")) or None}
        due = _as_date(item.get("due"))
        if due is None:
            entry.update(urgency="needs_review", days_until_due=None,
                         next_reminder_on=None,
                         reason="no due date" if not entry["due"]
                         else "unparseable due date")
            buckets["needs_review"].append(entry)
            continue
        days = (due - today).days
        if days < 0:
            bucket, remind = "overdue", today
        elif days == 0:
            bucket, remind = "due_today", today
        elif days <= lead_days:
            bucket, remind = "due_soon", today
        else:
            bucket, remind = "upcoming", due - timedelta(days=lead_days)
        entry.update(due=due.isoformat(), urgency=bucket,
                     days_until_due=days,
                     next_reminder_on=remind.isoformat())
        buckets[bucket].append(entry)
    for bucket in buckets.values():
        bucket.sort(key=lambda e: (e["due"] or "9999-12-31", e["task"]))
    buckets["counts"] = {name: len(items) for name, items in buckets.items()}
    buckets["counts"]["unassigned"] = sum(
        1 for items in buckets.values() if isinstance(items, list)
        for e in items if e["unassigned"])
    return buckets


def reminder_messages(schedule: dict) -> list[dict]:
    """Per-owner reminder drafts for overdue/today/due-soon items.

    Drafts only (``auto_send: False``): the owner reviews and sends
    through their normal channel, matching the no-spam rule.
    """
    by_owner: dict[str, list[dict]] = {}
    for bucket in ("overdue", "due_today", "due_soon"):
        for entry in schedule.get(bucket, []):
            by_owner.setdefault(entry["owner"], []).append(entry)
    messages = []
    for owner in sorted(by_owner):
        items = by_owner[owner]
        lines = [f"Reminder for {owner}:"]
        for e in items:
            when = ("overdue since " + e["due"] if e["urgency"] == "overdue"
                    else "due today" if e["urgency"] == "due_today"
                    else "due " + e["due"])
            lines.append(f"- {e['task']} ({when})")
        messages.append({"owner": owner, "items": len(items),
                         "text": "\n".join(lines), "auto_send": False})
    return messages


# --------------------------------------------------------------------------
# 3. Multilingual captions glossary
# --------------------------------------------------------------------------

@dataclass
class GlossaryTerm:
    term: str                              # canonical spelling
    mishearings: list[str] = field(default_factory=list)
    telugu: str = ""                       # Telugu-script form, if known
    hindi: str = ""                        # Devanagari form, if known
    note: str = ""                         # e.g. "client company name"


class Glossary:
    """Per-client vocabulary: STT keyterms + known-mishearing fixes.

    Rival transcripts mangle exactly the words that carry meaning --
    company names, people, product terms -- especially code-mixed
    Telugu/Hindi/English. A taught glossary fixes the known cases
    deterministically and feeds the STT keyterm list so fewer occur.
    """

    def __init__(self, terms: list[GlossaryTerm] | None = None):
        self.terms: list[GlossaryTerm] = []
        for term in terms or []:
            self.add(term)

    def add(self, term: GlossaryTerm) -> None:
        canonical = (term.term or "").strip()
        if not canonical:
            raise ValueError("glossary term must not be empty")
        term.term = canonical
        term.mishearings = [m.strip() for m in term.mishearings if m.strip()
                            and m.strip().lower() != canonical.lower()]
        existing = next((t for t in self.terms
                         if t.term.lower() == canonical.lower()), None)
        if existing is None:
            self.terms.append(term)
        else:  # merge, never duplicate a canonical term
            for m in term.mishearings:
                if m.lower() not in {x.lower() for x in existing.mishearings}:
                    existing.mishearings.append(m)
            existing.telugu = existing.telugu or term.telugu
            existing.hindi = existing.hindi or term.hindi
            existing.note = existing.note or term.note

    def keyterms(self, *, extra: list[str] | None = None,
                 limit: int = 100) -> list[str]:
        """STT keyterm list: canonical + Telugu/Hindi forms, deduped.

        ``extra`` carries the pipeline's built-in vocabulary so callers
        merge in one place; order is stable (extra first, then glossary
        insertion order) and the list is capped for provider limits.
        """
        if limit <= 0:
            return []
        seen, out = set(), []
        candidates = list(extra or [])
        for term in self.terms:
            candidates += [term.term, term.telugu, term.hindi]
        for candidate in candidates:
            candidate = (candidate or "").strip()
            if candidate and candidate.lower() not in seen:
                seen.add(candidate.lower())
                out.append(candidate)
                if len(out) >= limit:
                    break
        return out

    def correct(self, text: str) -> tuple[str, list[dict]]:
        """Replace known mishearings; return (text, corrections made).

        Whole-phrase, case-insensitive, longest mishearing first so
        "viswa tra" wins over "viswa". Only taught corrections apply.
        """
        corrected = text or ""
        corrections = []
        pairs = sorted(
            ((m, t.term) for t in self.terms for m in t.mishearings),
            key=lambda p: len(p[0]), reverse=True)
        for mishearing, canonical in pairs:
            pattern = re.compile(
                r"(?<!\w)" + re.escape(mishearing) + r"(?!\w)",
                re.IGNORECASE)
            corrected, count = pattern.subn(lambda _m: canonical, corrected)
            if count:
                corrections.append({"heard": mishearing,
                                    "corrected_to": canonical,
                                    "count": count})
        return corrected, corrections

    def to_dict(self) -> dict:
        return {"terms": [
            {"term": t.term, "mishearings": list(t.mishearings),
             "telugu": t.telugu, "hindi": t.hindi, "note": t.note}
            for t in self.terms]}

    @classmethod
    def from_dict(cls, data: dict) -> "Glossary":
        terms = []
        for raw in (data or {}).get("terms", []):
            if isinstance(raw, dict) and str(raw.get("term") or "").strip():
                terms.append(GlossaryTerm(
                    term=str(raw["term"]),
                    mishearings=[str(m) for m in raw.get("mishearings") or []],
                    telugu=str(raw.get("telugu") or ""),
                    hindi=str(raw.get("hindi") or ""),
                    note=str(raw.get("note") or "")))
        return cls(terms)


def default_glossary() -> Glossary:
    """Seed vocabulary for agency discovery meetings (extend per client)."""
    return Glossary([
        GlossaryTerm("Viswatra", ["viswa tra", "vishwa tra", "viswathra"],
                     note="company name"),
        GlossaryTerm("Telugu", ["tene hu", "tenehu", "tellugu"],
                     telugu="తెలుగు", note="language name"),
        GlossaryTerm("Hindi", ["hindhi"], hindi="हिंदी",
                     note="language name"),
        GlossaryTerm("quotation", ["quote station", "quotations"],
                     note="written price follow-up"),
        GlossaryTerm("WhatsApp", ["whats app", "watsapp"]),
        GlossaryTerm("Hyderabad", ["hyderbad", "hydrabad"]),
        GlossaryTerm("Bhimavaram", ["bheemavaram", "bhimavaran"]),
    ])


def caption_cues(utterances: list[dict], *, glossary: Glossary | None = None,
                 language: str = "en") -> list[dict]:
    """Caption-ready cues: glossary-corrected, wrapped, timed.

    ``language`` is recorded per cue (en/te/hi) so a player can pick
    the right track; the text itself is the speaker's own words with
    only taught mishearing corrections -- never a translation.
    """
    glossary = glossary or Glossary()
    cues = []
    for start, end, speaker, text in _cue_times(utterances):
        fixed, corrections = glossary.correct(text)
        cues.append({
            "start_s": round(start, 3), "end_s": round(end, 3),
            "speaker": speaker, "language": language,
            "text": fixed, "display": _wrap_caption(fixed),
            "corrections": corrections,
        })
    return cues


# --------------------------------------------------------------------------
# 4. Consent receipt (human-readable + verifiable)
# --------------------------------------------------------------------------

_SCOPE_LABELS = {
    "meeting": "AI representative present in the meeting",
    "notes": "Structured meeting notes retained",
    "recording": "Audio/video recording",
}
_RECEIPT_DISCLOSURE = {
    "en": "You spoke with a disclosed AI representative, not a human.",
    "te": "మీరు మనిషితో కాదు, ముందే తెలియజేసిన AI ప్రతినిధితో మాట్లాడారు.",
    "hi": "आपने किसी इंसान से नहीं, पहले से बताए गए AI प्रतिनिधि से बात की।",
}


def _parse_moment(value) -> datetime | None:
    if isinstance(value, datetime):
        moment = value
    elif isinstance(value, str) and value.strip():
        try:
            moment = datetime.fromisoformat(
                value.strip().replace("Z", "+00:00"))
        except ValueError:
            return None
    else:
        return None
    return moment if moment.tzinfo else moment.replace(
        tzinfo=timezone.utc)


def _subject_hash_only(value) -> str:
    """Hash-only subject: a raw identifier passed by a caller is hashed
    here, never copied into the receipt verbatim."""
    subject = str(value or "").strip()
    if not subject:
        return ""
    if re.fullmatch(r"[0-9a-f]{64}", subject):
        return subject
    return hashlib.sha256(subject.lower().encode("utf-8")).hexdigest()


def _receipt_body(records: list[dict], *, session_id: str,
                  issued_at: datetime) -> dict:
    if issued_at.tzinfo is None:  # naive means UTC, not local time
        issued_at = issued_at.replace(tzinfo=timezone.utc)
    scopes = {}
    for scope in SCOPES:
        # Latest record wins: a re-grant after revocation (or the
        # reverse) must not be masked by an older record in the list.
        candidates = [r for r in records if r.get("scope") == scope]
        record = max(
            candidates,
            key=lambda r: str(r.get("revoked_at")
                              or r.get("granted_at") or ""),
            default=None)
        if record is None:
            scopes[scope] = {"granted": False}
            continue
        expires = _parse_moment(record.get("expires_at"))
        scopes[scope] = {
            # Expired consent is not granted consent.
            "granted": not record.get("revoked_at")
            and (expires is None or expires > issued_at),
            "granted_at": str(record.get("granted_at") or ""),
            "expires_at": str(record.get("expires_at") or ""),
            "revoked_at": str(record.get("revoked_at") or ""),
            "method": str(record.get("method") or ""),
            "policy_version": str(record.get("policy_version")
                                  or POLICY_VERSION),
            # Hash only, exactly as stored; raw identifiers never appear.
            "subject_hash": _subject_hash_only(record.get("subject")),
        }
    return {
        "schema": "ai-twin.consent-receipt/v1",
        "session_id": str(session_id or ""),
        "issued_at": issued_at.astimezone(timezone.utc).isoformat(
            timespec="seconds"),
        "disclosure": _RECEIPT_DISCLOSURE["en"],
        "scopes": scopes,
        "revoke_how": ("Reply to the meeting organiser or use the "
                       "consent controls in the studio; revocation "
                       "stops the AI representative immediately."),
        "training_use": "Meeting content is not used to train models.",
    }


def _fingerprint(body: dict) -> str:
    canonical = json.dumps(body, sort_keys=True, ensure_ascii=False,
                           separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def build_consent_receipt(records: list, *, session_id: str = "",
                          issued_at: datetime | None = None) -> dict:
    """Receipt from ConsentRecord objects or stored record dicts.

    Every known scope is listed -- granted, revoked or never granted
    -- so the receipt proves what was NOT consented to as well.
    ``fingerprint`` is a SHA-256 over the canonical body; any later
    edit to the receipt is detectable with verify_consent_receipt().
    """
    normalised = []
    for record in records or []:
        if isinstance(record, dict):
            normalised.append(record)
        else:  # ConsentRecord dataclass
            normalised.append({name: getattr(record, name, "")
                               for name in ("subject", "scope", "granted_at",
                                            "expires_at", "revoked_at",
                                            "policy_version", "method")})
    body = _receipt_body(normalised, session_id=session_id,
                         issued_at=issued_at or datetime.now(timezone.utc))
    return {**body, "fingerprint": _fingerprint(body)}


def verify_consent_receipt(receipt: dict) -> bool:
    """True only if the fingerprint matches the receipt body exactly."""
    if not isinstance(receipt, dict):
        return False
    fingerprint = receipt.get("fingerprint")
    if not isinstance(fingerprint, str) or not fingerprint:
        return False
    body = {k: v for k, v in receipt.items() if k != "fingerprint"}
    return hmac.compare_digest(_fingerprint(body), fingerprint)


def consent_receipt_to_text(receipt: dict, *, language: str = "en") -> str:
    """Plain-language receipt (en/te/hi disclosure line) to send/share."""
    disclosure = _RECEIPT_DISCLOSURE.get(language, _RECEIPT_DISCLOSURE["en"])
    lines = ["Consent receipt - AI Twin meeting", "", disclosure, ""]
    if receipt.get("session_id"):
        lines.append(f"Session: {receipt['session_id']}")
    lines.append(f"Issued: {receipt.get('issued_at', '')}")
    lines.append("")
    for scope in SCOPES:
        info = (receipt.get("scopes") or {}).get(scope) or {}
        label = _SCOPE_LABELS[scope]
        if info.get("granted"):
            lines.append(f"- {label}: YES "
                         f"(granted {info.get('granted_at', '')}, "
                         f"expires {info.get('expires_at', '')})")
        elif info.get("revoked_at"):
            lines.append(f"- {label}: REVOKED at {info['revoked_at']}")
        elif info.get("expires_at"):
            lines.append(f"- {label}: EXPIRED at {info['expires_at']}")
        else:
            lines.append(f"- {label}: NO")
    lines.extend(["", f"To revoke: {receipt.get('revoke_how', '')}",
                  str(receipt.get("training_use", "")),
                  f"Receipt fingerprint: {receipt.get('fingerprint', '')}"])
    return "\n".join(lines) + "\n"


# --------------------------------------------------------------------------
# 5. Usage forecast + threshold alerts (no surprise bills)
# --------------------------------------------------------------------------

_ALERT_THRESHOLDS = (50, 80, 95)


def forecast_usage(*, included_minutes: float, used_minutes: float,
                   period_start: date, period_end: date, today: date,
                   daily_minutes: list[float] | None = None,
                   overage_rate_inr_per_minute: float | None = None) -> dict:
    """Project included-minute usage to period end and raise alerts.

    Method (stated in the result, never hidden): linear burn from
    period start, blended with the recent daily average when
    ``daily_minutes`` history is supplied; the higher rate drives the
    projection so the alert errs early, not late. With under 3 days
    elapsed or no usage yet, confidence is "low" and no exhaustion
    date is promised. Pure arithmetic -- no provider calls.
    """
    for name, value in (("included_minutes", included_minutes),
                        ("used_minutes", used_minutes)):
        if not _is_number(value) or value < 0:
            raise ValueError(f"{name} must be a finite non-negative number")
    if included_minutes == 0:
        raise ValueError("included_minutes must be positive")
    total_days = (period_end - period_start).days
    if total_days <= 0:
        raise ValueError("period_end must be after period_start")
    elapsed_days = min(max((today - period_start).days, 0), total_days)
    remaining_days = total_days - elapsed_days
    used_pct = round(100.0 * used_minutes / included_minutes, 1)
    remaining = max(0.0, included_minutes - used_minutes)

    overall_rate = used_minutes / elapsed_days if elapsed_days else 0.0
    daily = list(daily_minutes or [])
    if any(not _is_number(d) or d < 0 for d in daily):
        raise ValueError(
            "daily_minutes must be finite non-negative numbers")
    recent = [float(d) for d in daily][-7:]
    recent_rate = sum(recent) / len(recent) if recent else 0.0
    burn_rate = max(overall_rate, recent_rate)
    projected_total = used_minutes + burn_rate * remaining_days
    projected_overage = max(0.0, projected_total - included_minutes)

    # Low-data forecasts promise no exhaustion date (docstring); only
    # an already-exhausted balance is a fact, not a projection.
    low_data = elapsed_days < 3 or used_minutes == 0
    exhaustion = None
    if remaining <= 0:
        exhaustion = today.isoformat()
    elif not low_data and burn_rate > 0 and remaining_days > 0:
        days_left = remaining / burn_rate
        if days_left <= remaining_days:
            exhaustion = (today + timedelta(days=math.ceil(days_left))
                          ).isoformat()

    if used_minutes >= included_minutes:
        level, action = "exhausted", (
            "Included minutes are used up; new sessions need a top-up "
            "or the next period.")
    elif projected_overage > 0 or used_pct >= 95:
        level, action = "critical", (
            "At the current pace included minutes run out before the "
            "period ends; plan a top-up or shorter meetings.")
    elif used_pct >= 80:
        level, action = "warning", (
            "Over 80% of included minutes used; watch upcoming meetings.")
    elif used_pct >= 50:
        level, action = "watch", "Half of included minutes used."
    else:
        level, action = "ok", "Usage is within the included minutes."

    confidence = "low" if low_data else \
        "medium" if len(recent) < 3 else "high"
    result = {
        "included_minutes": float(included_minutes),
        "used_minutes": float(used_minutes),
        "remaining_minutes": round(remaining, 2),
        "used_pct": used_pct,
        "elapsed_days": elapsed_days,
        "remaining_days": remaining_days,
        "burn_rate_minutes_per_day": round(burn_rate, 2),
        "projected_total_minutes": round(projected_total, 2),
        "projected_overage_minutes": round(projected_overage, 2),
        "projected_exhaustion_on": exhaustion,
        "thresholds_crossed_pct": [t for t in _ALERT_THRESHOLDS
                                   if used_pct >= t],
        "alert_level": level,
        "recommended_action": action,
        "confidence": confidence,
        "method": ("higher of period-average and last-7-day burn rate, "
                   "projected linearly to period end"),
    }
    if overage_rate_inr_per_minute is not None:
        if not _is_number(overage_rate_inr_per_minute) \
                or overage_rate_inr_per_minute < 0:
            raise ValueError("overage rate must be finite and non-negative")
        result["projected_overage_inr"] = round(
            projected_overage * overage_rate_inr_per_minute, 2)
    return result
