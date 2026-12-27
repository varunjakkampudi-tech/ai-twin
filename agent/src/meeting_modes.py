"""Competitor-inspired meeting modes — pure logic, zero provider credits.

Reverse-engineered from Dupl (listen/participate modes, pre-meeting brief,
Slack whispers/escalation), Otter (pre-brief + follow-up drafts), Sarvam
(mid-call language switching, human transfer) and Tavus/Anam (perception-led
escalation). Disclosure-first: every mode keeps AI disclosure on; listen mode
never speaks except disclosure + escalation notice.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum


class MeetingMode(Enum):
    LISTEN = "listen"          # Dupl listen: capture only, speak only disclosure/escalation
    PARTICIPATE = "participate"  # answer from approved knowledge, capture requirements
    PRESENT = "present"        # scripted presentation + Q&A from approved knowledge


# Escalation ("whisper to owner") triggers — pricing/commitment/human requests
# must reach the owner, never be answered by the twin.
ESCALATION_TRIGGERS = (
    "price", "pricing", "cost", "discount", "deadline", "contract", "sign",
    "payment", "advance", "emi", "human", "owner", "manager", "escalate",
    "धर", "कीमत", "छूट", "ధర", "ఖర్చు", "డిస్కౌంట్",
)


@dataclass
class Escalation:
    reason: str
    transcript_excerpt: str
    urgency: str = "normal"  # normal | high


def check_escalation(transcript: str) -> Escalation | None:
    text = (transcript or "").lower()
    for trigger in ESCALATION_TRIGGERS:
        if trigger in text:
            urgency = "high" if trigger in ("contract", "sign", "payment", "human", "owner") else "normal"
            return Escalation(reason=f"trigger:{trigger}", transcript_excerpt=transcript[:200], urgency=urgency)
    return None


def mode_allows_speech(mode: MeetingMode, *, is_disclosure: bool = False, is_escalation_notice: bool = False) -> bool:
    if mode is MeetingMode.LISTEN:
        return is_disclosure or is_escalation_notice
    return True


@dataclass
class PreMeetingBrief:
    title: str
    attendees: list[str] = field(default_factory=list)
    goal: str = ""
    approved_topics: list[str] = field(default_factory=list)
    forbidden_topics: list[str] = field(default_factory=lambda: ["pricing", "deadlines", "contracts"])
    language: str = "en"
    mode: MeetingMode = MeetingMode.PARTICIPATE

    def render(self) -> str:
        lines = [
            f"Meeting: {self.title}",
            f"Mode: {self.mode.value} | Language: {self.language}",
            f"Attendees: {', '.join(self.attendees) or 'not listed'}",
            f"Goal: {self.goal or 'discovery and requirement capture'}",
            f"Approved topics: {', '.join(self.approved_topics) or 'approved knowledge only'}",
            f"Never commit on: {', '.join(self.forbidden_topics)} — escalate to owner.",
            "Disclosure: AI representative, not a live person — state at start, keep label visible.",
        ]
        return "\n".join(lines)


def follow_up_draft(*, title: str, requirements: list[str], next_steps: list[str], open_questions: list[str]) -> str:
    """Otter-style post-meeting follow-up draft (owner reviews before sending)."""
    def block(name: str, items: list[str]) -> str:
        body = "\n".join(f"- {i}" for i in items) if items else "- None captured"
        return f"{name}:\n{body}"
    return "\n\n".join([
        f"Subject: Follow-up — {title}",
        "Thank you for the meeting. Our AI representative captured the points below for the team to review.",
        block("Requirements captured", requirements),
        block("Next steps", next_steps),
        block("Open questions for the team", open_questions),
        "The team will confirm scope, timeline and pricing separately.",
    ])
