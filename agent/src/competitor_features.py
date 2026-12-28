"""Zero-credit meeting-intelligence features learned from competitors.

Isolated, pure-stdlib, deterministic text analysis. No network, no LLM,
no provider credits, and no import from the live pipeline, so this module
can be unit-tested and wired in later without touching session behaviour.

Features (see docs/COMPETITOR-DEEPER-2026-12-28.md for provenance):
- Confusion / frustration signal detection (Tavus Raven-style perception,
  approximated from transcript text only; never biometric inference).
- Agenda tracker with coverage + time-box warnings (Otter Work Mode /
  Dupl pre-meeting brief, made live).
- Action-item extraction with owner + due date (Otter summaries, but
  structured and owner/due-complete instead of free text).
- Decision + open-question extraction for the follow-up draft.
- Owner-whisper suggested replies (Dupl "Slack whispers": question plus
  three one-tap replies for the human owner).
- Talk-ratio / unanswered-question meeting health summary.

Privacy: operates only on text the caller already holds. It stores
nothing, sends nothing, and infers no emotion from voice or face.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, timedelta

# --------------------------------------------------------------------------
# Shared helpers
# --------------------------------------------------------------------------

_STOP = {
    "the", "a", "an", "and", "or", "of", "to", "for", "in", "on", "is",
    "are", "we", "you", "i", "it", "this", "that", "with", "about",
    "please", "will", "would", "can", "could", "should", "our", "your",
    "me", "us", "they", "them", "he", "she", "be", "do", "does", "did",
}


def _tokens(text: str) -> set[str]:
    return {t for t in re.findall(r"[a-z0-9]+", (text or "").lower())
            if len(t) > 2 and t not in _STOP}


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "").strip().lower())


# --------------------------------------------------------------------------
# 1. Confusion / frustration detection (transcript-text signals only)
# --------------------------------------------------------------------------

# (phrase, weight, kind). English + common romanised Telugu/Hindi, matching
# the code-mixed speech this product already routes.
_CONFUSION_SIGNALS: list[tuple[str, int, str]] = [
    ("i don't understand", 3, "confusion"),
    ("i do not understand", 3, "confusion"),
    ("not understanding", 3, "confusion"),
    ("what do you mean", 2, "confusion"),
    ("can you explain again", 2, "confusion"),
    ("explain again", 2, "confusion"),
    ("say that again", 2, "confusion"),
    ("repeat that", 2, "confusion"),
    ("not clear", 2, "confusion"),
    ("confused", 2, "confusion"),
    ("confusing", 2, "confusion"),
    ("ardham kaledu", 3, "confusion"),       # Telugu: didn't understand
    ("ardham kaaledu", 3, "confusion"),
    ("malli cheppandi", 2, "confusion"),     # Telugu: please say again
    ("samajh nahi aaya", 3, "confusion"),    # Hindi: didn't understand
    ("phir se batao", 2, "confusion"),       # Hindi: tell again
    ("this is frustrating", 3, "frustration"),
    ("frustrated", 2, "frustration"),
    ("not working", 2, "frustration"),
    ("still not", 1, "frustration"),
    ("how many times", 3, "frustration"),
    ("waste of time", 3, "frustration"),
    ("already told you", 3, "frustration"),
    ("listen to me", 2, "frustration"),
    ("not happy", 2, "frustration"),
    ("disappointed", 2, "frustration"),
]


@dataclass
class ConfusionSignal:
    score: int
    level: str            # "none" | "mild" | "high"
    kinds: list[str]      # subset of {"confusion", "frustration", "repeat"}
    matched: list[str]
    suggested_action: str  # "continue" | "clarify" | "escalate_to_owner"

    def to_dict(self) -> dict:
        return {"score": self.score, "level": self.level,
                "kinds": list(self.kinds), "matched": list(self.matched),
                "suggested_action": self.suggested_action}


def detect_confusion(text: str, *, previous_texts: list[str] | None = None,
                     ) -> ConfusionSignal:
    """Score one client utterance for confusion/frustration.

    A near-duplicate of an earlier utterance (same content tokens) counts
    as a repeated question, which is the strongest practical signal that
    the previous answer did not land.
    """
    low = _norm(text).replace("\u2019", "'")
    score, matched, kinds = 0, [], set()
    for phrase, weight, kind in _CONFUSION_SIGNALS:
        if phrase in low:
            score += weight
            matched.append(phrase)
            kinds.add(kind)
    tokens = _tokens(text)
    if tokens and previous_texts:
        for prev in previous_texts:
            prev_tokens = _tokens(prev)
            if not prev_tokens:
                continue
            overlap = len(tokens & prev_tokens) / max(len(tokens), 1)
            if overlap >= 0.8 and len(tokens) >= 3:
                score += 3
                matched.append("repeated_question")
                kinds.add("repeat")
                break
    if score >= 4:
        level, action = "high", "escalate_to_owner"
    elif score >= 2:
        level, action = "mild", "clarify"
    else:
        level, action = "none", "continue"
    return ConfusionSignal(score=score, level=level, kinds=sorted(kinds),
                           matched=matched, suggested_action=action)


# --------------------------------------------------------------------------
# 2. Agenda tracker
# --------------------------------------------------------------------------

@dataclass
class AgendaItem:
    title: str
    keywords: set[str] = field(default_factory=set)
    covered: bool = False
    covered_by: str = ""

    def to_dict(self) -> dict:
        return {"title": self.title, "covered": self.covered,
                "covered_by": self.covered_by}


class AgendaTracker:
    """Track which agenda items the conversation has actually touched.

    An item is covered when an utterance shares at least half of the
    item's content keywords (min 1, or 2 for longer titles). Deterministic
    and explainable: ``covered_by`` keeps the utterance that matched.
    """

    def __init__(self, items: list[str]):
        self.items = [AgendaItem(title=t.strip(), keywords=_tokens(t))
                      for t in items if t and t.strip()]

    def observe(self, text: str) -> list[str]:
        """Feed one utterance; return titles newly covered by it."""
        tokens = _tokens(text)
        newly = []
        for item in self.items:
            if item.covered or not item.keywords:
                continue
            hits = len(tokens & item.keywords)
            needed = 1 if len(item.keywords) <= 2 else 2
            if hits >= needed and hits / len(item.keywords) >= 0.4:
                item.covered = True
                item.covered_by = (text or "").strip()[:200]
                newly.append(item.title)
        return newly

    @property
    def covered(self) -> list[str]:
        return [i.title for i in self.items if i.covered]

    @property
    def remaining(self) -> list[str]:
        return [i.title for i in self.items if not i.covered]

    @property
    def coverage_pct(self) -> int:
        if not self.items:
            return 100
        return round(100 * len(self.covered) / len(self.items))

    def next_prompt(self) -> str | None:
        """Polite steer back to the first uncovered item, if any."""
        rest = self.remaining
        if not rest:
            return None
        return f"Before we close, shall we cover: {rest[0]}?"

    def timebox_warning(self, *, elapsed_minutes: float,
                        total_minutes: float) -> str | None:
        """Warn when time is nearly up but agenda items remain."""
        if total_minutes <= 0 or not self.remaining:
            return None
        fraction = elapsed_minutes / total_minutes
        if fraction >= 0.9:
            return (f"Only about {max(total_minutes - elapsed_minutes, 0):.0f} "
                    f"minutes left and {len(self.remaining)} agenda item(s) "
                    f"remain: {', '.join(self.remaining)}.")
        if fraction >= 0.75 and len(self.remaining) > len(self.items) / 2:
            return ("Three quarters of the time is used and most agenda "
                    f"items remain: {', '.join(self.remaining)}.")
        return None

    def to_dict(self) -> dict:
        return {"items": [i.to_dict() for i in self.items],
                "coverage_pct": self.coverage_pct,
                "remaining": self.remaining}


# --------------------------------------------------------------------------
# 3. Action items with owner + due date
# --------------------------------------------------------------------------

_WEEKDAYS = {"monday": 0, "tuesday": 1, "wednesday": 2, "thursday": 3,
             "friday": 4, "saturday": 5, "sunday": 6}
_MONTHS = {m: i + 1 for i, m in enumerate(
    ["january", "february", "march", "april", "may", "june", "july",
     "august", "september", "october", "november", "december"])}
_MONTHS.update({m[:3]: n for m, n in list(_MONTHS.items())})


def parse_due(text: str, *, reference: date) -> date | None:
    """Parse a due date phrase relative to ``reference`` (meeting day)."""
    low = _norm(text)
    if re.search(r"\b(today|eod|end of day)\b", low):
        return reference
    if re.search(r"\b(tomorrow|repu)\b", low):  # repu = tomorrow (Telugu)
        return reference + timedelta(days=1)
    m = re.search(r"\bin (\d{1,2}) days?\b", low)
    if m:
        return reference + timedelta(days=int(m.group(1)))
    m = re.search(r"\bnext week\b", low)
    if m:
        return reference + timedelta(days=7)
    m = re.search(r"\b(\d{4})-(\d{2})-(\d{2})\b", low)
    if m:
        try:
            return date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        except ValueError:
            return None
    m = re.search(r"\b(\d{1,2})(?:st|nd|rd|th)?\s+"
                  r"(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)"
                  r"[a-z]*(?:\s+(\d{4}))?\b", low)
    if m:
        year = int(m.group(3)) if m.group(3) else reference.year
        try:
            due = date(year, _MONTHS[m.group(2)], int(m.group(1)))
        except ValueError:
            return None
        if not m.group(3) and due < reference:
            due = date(year + 1, due.month, due.day)
        return due
    m = re.search(r"\b(?:by|before|on)\s+(next\s+)?"
                  r"(monday|tuesday|wednesday|thursday|friday|saturday|sunday)\b",
                  low)
    if m:
        # "by Friday" = upcoming Friday (today counts); "by next Friday"
        # = the Friday of the following week (upcoming Friday + 7 days).
        delta = (_WEEKDAYS[m.group(2)] - reference.weekday()) % 7
        if m.group(1):
            delta += 7
        return reference + timedelta(days=delta)
    return None


@dataclass
class ActionItem:
    task: str
    owner: str = "unassigned"
    due: str | None = None       # ISO date
    source: str = ""

    def to_dict(self) -> dict:
        return {"task": self.task, "owner": self.owner,
                "due": self.due, "source": self.source}


# "Priya will send the proposal by Friday" / "I will share pricing tomorrow"
# / "Please send the invoice by 5 January" / "We need to confirm scope"
_ACTION_PATTERNS = [
    re.compile(r"^(?P<owner>[A-Z][a-z]+(?:\s[A-Z][a-z]+)?)\s+"
               r"(?:will|shall|is going to|needs to|has to)\s+(?P<task>.+)$"),
    re.compile(r"^(?P<owner>I|We)\s+(?:will|shall|need to|have to)\s+"
               r"(?P<task>.+)$", re.IGNORECASE),
    re.compile(r"^please\s+(?P<task>.+)$", re.IGNORECASE),
    re.compile(r"^(?:action(?: item)?|todo|next step)\s*[:\-]\s*"
               r"(?P<task>.+)$", re.IGNORECASE),
]
_DUE_TAIL = re.compile(
    r"\s+(?:by|before|on)\s+(?:today|tomorrow|eod|end of day|next week|"
    r"(?:next\s+)?(?:monday|tuesday|wednesday|thursday|friday|saturday|"
    r"sunday)|\d{4}-\d{2}-\d{2}|\d{1,2}(?:st|nd|rd|th)?\s+[a-z]+"
    r"(?:\s+\d{4})?)\s*$", re.IGNORECASE)
_NOT_OWNERS = {"it", "this", "that", "there", "the", "we", "i"}


def extract_action_items(utterances: list[dict], *,
                         reference: date,
                         known_names: list[str] | None = None,
                         ) -> list[ActionItem]:
    """Extract structured action items from ``[{speaker, text}, ...]``.

    Owner resolution: explicit name in the sentence, else the speaker for
    "I will...", else "team" for "we will...", else "unassigned" so a
    human can assign it in review rather than the system guessing.
    """
    names = {n.lower(): n for n in (known_names or [])}
    items: list[ActionItem] = []
    seen: set[str] = set()
    for utt in utterances or []:
        speaker = (utt.get("speaker") or "").strip()
        for sentence in re.split(r"(?<=[.!?])\s+", (utt.get("text") or "")):
            sentence = sentence.strip().rstrip(".")
            if len(sentence) < 8:
                continue
            for pattern in _ACTION_PATTERNS:
                m = pattern.match(sentence)
                if not m:
                    continue
                task = m.group("task").strip()
                owner_raw = (m.groupdict().get("owner") or "").strip()
                if owner_raw.lower() in _NOT_OWNERS and owner_raw.lower() not in ("i", "we"):
                    continue
                if owner_raw.lower() == "i":
                    owner = speaker or "unassigned"
                elif owner_raw.lower() == "we":
                    owner = "team"
                elif owner_raw:
                    owner = names.get(owner_raw.lower(), owner_raw)
                else:
                    owner = "unassigned"
                due = parse_due(sentence, reference=reference)
                task = _DUE_TAIL.sub("", task).strip().rstrip(",")
                if len(task) < 4:
                    break
                key = _norm(task)
                if key in seen:
                    break
                seen.add(key)
                items.append(ActionItem(
                    task=task[0].upper() + task[1:], owner=owner,
                    due=due.isoformat() if due else None,
                    source=sentence[:200]))
                break
    return items


# --------------------------------------------------------------------------
# 4. Decisions + open questions
# --------------------------------------------------------------------------

_DECISION = re.compile(
    r"\b(we (?:have )?decided|decided to|agreed(?: to| that)?|"
    r"let'?s go with|finali[sz]ed|confirmed that|decision is)\b",
    re.IGNORECASE)
_QUESTION_START = re.compile(
    r"^(what|when|where|why|how|who|which|can|could|do|does|did|is|are|"
    r"will|would|should)\b", re.IGNORECASE)


def extract_decisions(utterances: list[dict]) -> list[str]:
    out, seen = [], set()
    for utt in utterances or []:
        for sentence in re.split(r"(?<=[.!?])\s+", (utt.get("text") or "")):
            s = sentence.strip()
            if s and _DECISION.search(s) and _norm(s) not in seen:
                seen.add(_norm(s))
                out.append(s.rstrip("."))
    return out


def extract_open_questions(utterances: list[dict]) -> list[str]:
    """Questions with no later utterance from a different speaker."""
    turns = [(u.get("speaker") or "", (u.get("text") or "").strip())
             for u in utterances or [] if (u.get("text") or "").strip()]
    open_qs: list[str] = []
    for idx, (speaker, text) in enumerate(turns):
        for sentence in re.split(r"(?<=[.!?])\s+", text):
            s = sentence.strip()
            if not s.endswith("?") or not _QUESTION_START.match(s):
                continue
            answered = any(other != speaker and len(reply) > 3
                           for other, reply in turns[idx + 1:])
            if not answered and s not in open_qs:
                open_qs.append(s)
    return open_qs


# --------------------------------------------------------------------------
# 5. Owner whisper: question + three one-tap suggested replies
# --------------------------------------------------------------------------

def owner_whisper(question: str, *, reason: str) -> dict:
    """Dupl-style escalation payload for the human owner.

    Deterministic templates only: the owner picks/edits a reply; nothing
    is sent to the client automatically.
    """
    replies_by_reason = {
        "pricing": [
            "Share the approved pricing range.",
            "Say pricing will be confirmed in the written proposal.",
            "Ask the owner to join the call now.",
        ],
        "confusion": [
            "Re-explain in simpler words with an example.",
            "Offer to continue in Telugu/Hindi.",
            "Ask the owner to join the call now.",
        ],
        "commitment": [
            "Confirm only what is already approved.",
            "Say the owner will confirm after the meeting.",
            "Ask the owner to join the call now.",
        ],
    }
    replies = replies_by_reason.get(reason, [
        "Answer from approved knowledge only.",
        "Say the owner will confirm after the meeting.",
        "Ask the owner to join the call now.",
    ])
    return {"question": (question or "").strip(), "reason": reason,
            "suggested_replies": replies,
            "auto_send": False}


# --------------------------------------------------------------------------
# 6. Meeting health summary
# --------------------------------------------------------------------------

def meeting_health(utterances: list[dict], *,
                   agenda: AgendaTracker | None = None) -> dict:
    """Talk ratio, confusion events and unanswered questions at a glance."""
    words_by_speaker: dict[str, int] = {}
    confusion_events = 0
    previous: list[str] = []
    for utt in utterances or []:
        speaker = (utt.get("speaker") or "unknown").strip() or "unknown"
        text = utt.get("text") or ""
        words_by_speaker[speaker] = (words_by_speaker.get(speaker, 0)
                                     + len(text.split()))
        if detect_confusion(text, previous_texts=previous).level != "none":
            confusion_events += 1
        previous.append(text)
    total = sum(words_by_speaker.values())
    talk_ratio = {s: round(100 * w / total) if total else 0
                  for s, w in sorted(words_by_speaker.items())}
    health = {
        "turns": len(utterances or []),
        "talk_ratio_pct": talk_ratio,
        "confusion_events": confusion_events,
        "open_questions": extract_open_questions(utterances or []),
        "decisions": extract_decisions(utterances or []),
    }
    if agenda is not None:
        health["agenda"] = agenda.to_dict()
    return health
