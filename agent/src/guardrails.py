"""Policy guardrails, checked before the LLM ever sees a turn.

Blocked: interviews/candidate impersonation, identity deception, pricing
quotes, commitments. The twin records requirements; humans quote and commit.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

PRICING_REPLY = (
    "I do not share pricing in meetings. I will record your requirement in "
    "detail, and the team will share a clear written proposal covering scope "
    "and next steps."
)
INTERVIEW_REPLY = (
    "I cannot take part in interviews or represent anyone as a candidate. I am "
    "a disclosed AI representative for scheduled client meetings, studio "
    "content and training only."
)
IDENTITY_REPLY = (
    "I am {name}, a disclosed AI representative of Viswatra Technologies. I am "
    "not a live person and I never pretend to be one. I answer from approved "
    "information and record anything else for the team to follow up."
)
COMMITMENT_REPLY = (
    "I cannot make commitments on behalf of the team. I will record exactly "
    "what you need, and the team will confirm scope, timeline and next steps "
    "in writing."
)
FOLLOW_UP_REPLY = (
    "That is a good question. I do not have an approved answer for it yet, so "
    "I will confirm with the team and follow up in writing. I have saved your "
    "question in the meeting notes."
)

_PATTERNS = [
    ("interview", re.compile(r"\b(interview|hire me|job application|candidate|exam|test for me|impersonate|pretend to be)\b", re.I), INTERVIEW_REPLY),
    ("pricing", re.compile(r"\b(price|pricing|cost|charge|fee|quote|quotation|budget|how much|discount|rate card)\b", re.I), PRICING_REPLY),
    ("identity", re.compile(r"\b(real person|are you (an? )?(ai|human|robot|bot)|you are human|say you are human)\b", re.I), IDENTITY_REPLY),
    ("commitment", re.compile(r"\b(guarantee|promise|sign (the )?contract|agree to|commit|deadline confirm|deliver by)\b", re.I), COMMITMENT_REPLY),
]

# Output side: the twin must never utter these even if the LLM produces them.
_FORBIDDEN_OUTPUT = re.compile(
    r"(\$\s?\d|₹\s?\d|\bRs\.?\s?\d|\bINR\s?\d|i am (a )?(real )?human|i am not an ai)",
    re.I,
)


@dataclass(frozen=True)
class GuardrailResult:
    blocked: bool
    category: str = ""
    reply: str = ""


def check_input(text: str, display_name: str = "Viswatra AI Representative") -> GuardrailResult:
    text = (text or "").strip()
    if not text:
        return GuardrailResult(False)
    for category, pattern, reply in _PATTERNS:
        if pattern.search(text):
            return GuardrailResult(True, category, reply.format(name=display_name))
    return GuardrailResult(False)


def check_output(text: str) -> GuardrailResult:
    """Last line of defence on generated speech (prices / false identity)."""
    if text and _FORBIDDEN_OUTPUT.search(text):
        return GuardrailResult(True, "forbidden_output", PRICING_REPLY)
    return GuardrailResult(False)
