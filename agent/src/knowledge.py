"""Approved-knowledge loader and matcher (mirrors the Phase 1 web app logic).

Answers come from approved entries only; no match means an honest follow-up,
never an invented answer.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path

STOPWORDS = set(
    "the a an and or to of for in on is are do does can you your we our i me "
    "my it this that with from will would what how when where who why".split()
)
GENERIC = set(
    "support help work works need needs start begin make give tell know want "
    "like good best also about there their them then than".split()
)


def tokens(text: str) -> set:
    words = re.sub(r"[^a-z0-9\s]", " ", (text or "").lower()).split()
    return {w for w in words if len(w) > 2 and w not in STOPWORDS}


@dataclass(frozen=True)
class Entry:
    question: str
    answer: str
    tags: str = ""


@dataclass(frozen=True)
class Match:
    entry: Entry
    score: int


class KnowledgeBase:
    def __init__(self, entries):
        self.entries = list(entries)
        for e in self.entries:
            if not e.question.strip() or not e.answer.strip():
                raise ValueError("Knowledge entries need a question and an answer")

    @classmethod
    def load(cls, path) -> "KnowledgeBase":
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        raw = data["entries"] if isinstance(data, dict) else data
        return cls(Entry(q.get("q", ""), q.get("a", ""), q.get("tags", "")) for q in raw)

    def match(self, question: str):
        """Best approved answer, or None (caller uses the follow-up reply)."""
        q_tokens = tokens(question)
        if not q_tokens:
            return None
        best, best_score, best_strong = None, 0, False
        for entry in self.entries:
            hay = tokens(entry.question) | tokens(entry.tags)
            hits = q_tokens & hay
            strong = any(t not in GENERIC and len(t) >= 5 for t in hits)
            if len(hits) > best_score:
                best, best_score, best_strong = entry, len(hits), strong
        if best is not None and (best_score >= 2 or best_strong):
            return Match(best, best_score)
        return None

    def as_prompt_block(self) -> str:
        lines = ["Approved knowledge (answer only from this; otherwise follow up):"]
        for e in self.entries:
            lines.append(f"- Q: {e.question}\n  A: {e.answer}")
        return "\n".join(lines)
