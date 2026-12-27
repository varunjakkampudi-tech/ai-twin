"""Approved-knowledge loader and matcher (mirrors the Phase 1 web app logic).

Answers come from approved entries only; no match means an honest follow-up,
never an invented answer.

Multilingual (audit fix): tokenisation keeps Unicode letters/marks/numbers,
so Telugu/Hindi script words survive as whole tokens (``\\w`` would split
them at combining vowel signs). A native-script question therefore matches
native-script tags on an entry; the pipeline still lets the LLM phrase the
approved answer in the client's language instead of speaking English text.
"""
from __future__ import annotations

import json
import re
import unicodedata
from dataclasses import dataclass
from pathlib import Path

STOPWORDS = set(
    "the a an and or to of for in on is are do does can you your we our i me "
    "my it this that with from will would what how when where who why".split()
)
# Minimal Telugu/Hindi stopwords (script + common STT transliteration):
# pronouns, postpositions and question words only - never content words.
STOPWORDS |= set(
    "మీరు నువ్వు నా నాకు మాకు మీ కోసం ఏమి ఎలా ఎక్కడ ఎప్పుడు ఎవరు ఎందుకు ఉందా ఎంత "
    "meeru nuvvu naa naaku maaku kosam enti ela ekkada eppudu evaru enduku "
    "unda unnara cheyagalara cheyandi cheppandi chestara".split()
)
STOPWORDS |= set(
    "आप तुम क्या मेरा मेरी मेरे मुझे लिए कैसे कब कहाँ कौन क्यों है हैं का की के कितना कितने "
    "में और "
    "aap tum kya mera meri mere mujhe liye kaise kab kahan kaun kyun hai "
    "hain ka ki ke mein aur bana banaye sakte sakta sakti karenge "
    "kijiye bataiye batao".split()
)
GENERIC = set(
    "support help work works need needs start begin make give tell know want "
    "like good best also about there their them then than".split()
)
# Generic te/hi words must not count as a strong single-token match either.
GENERIC |= {"సహాయం", "కావాలి", "sahayam", "kavali", "kaavali",
            "मदद", "चाहिए", "madad", "chahiye"}

_ZERO_WIDTH = dict.fromkeys(map(ord, "​‌‍﻿⁠"), None)


def _is_word_char(ch: str) -> bool:
    return unicodedata.category(ch)[0] in ("L", "M", "N")


def tokens(text: str) -> set:
    """Word tokens in any script; combining marks stay with their letter."""
    cleaned = unicodedata.normalize("NFC", text or "").translate(_ZERO_WIDTH)
    words, current = [], []
    for ch in cleaned.lower():
        if _is_word_char(ch):
            current.append(ch)
        elif current:
            words.append("".join(current))
            current = []
    if current:
        words.append("".join(current))
    out = set()
    for word in words:
        # Short Latin words are noise; short script words (ధర, दाम) are not.
        if word in STOPWORDS or (len(word) <= 2 and word.isascii()):
            continue
        if len(word) < 2:
            continue
        out.add(word)
        # Crude plural fold so websites/payments match website/payment tags.
        if word.isascii() and len(word) > 4 and word.endswith("s"):
            out.add(word[:-1])
    return out


def _strong(token: str) -> bool:
    if token in GENERIC:
        return False
    return len(token) >= 5 if token.isascii() else len(token) >= 3


@dataclass(frozen=True)
class Entry:
    question: str
    answer: str
    tags: str = ""


@dataclass(frozen=True)
class Match:
    entry: Entry
    score: int
    confidence: float = 0.0
    runner_up_score: int = 0


# Confidence/ambiguity gates (audit #2 item 8). A single strong token in
# a long unrelated question, or two entries scoring almost equally, must
# not produce a confident approved answer: weak -> unknown (follow-up),
# ambiguous -> clarify/defer. Weighted hits: strong token 2, other 1,
# generic 0.5; confidence = weighted hits / weighted query tokens.
MIN_CONFIDENCE = 0.30
AMBIGUITY_RATIO = 0.80   # runner-up >= 80% of best weighted score ...
AMBIGUITY_MIN_SCORE = 2  # ... and itself a plausible match


def _weight(token: str) -> float:
    if token in GENERIC:
        return 0.5
    return 2.0 if _strong(token) else 1.0


@dataclass(frozen=True)
class Assessment:
    """status: 'match' | 'ambiguous' | 'unknown'."""
    status: str
    match: object = None          # Match when status == 'match'
    confidence: float = 0.0
    best_score: int = 0
    runner_up_score: int = 0
    candidates: tuple = ()        # top entries (Entry, score), best first


class KnowledgeBase:
    def __init__(self, entries):
        self.entries = list(entries)
        for e in self.entries:
            if not e.question.strip() or not e.answer.strip():
                raise ValueError("Knowledge entries need a question and an answer")
        # Precompute per-entry token sets + prompt block once: assess()
        # runs on every user turn and previously re-tokenised every
        # entry each time (offline benchmark ~570us/call, 10 entries).
        self._hay = [tokens(e.question) | tokens(e.tags)
                     for e in self.entries]
        lines = ["Approved knowledge (answer only from this; otherwise follow up):"]
        for e in self.entries:
            lines.append(f"- Q: {e.question}\n  A: {e.answer}")
        self._prompt_block = "\n".join(lines)

    @classmethod
    def load(cls, path) -> "KnowledgeBase":
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        raw = data["entries"] if isinstance(data, dict) else data
        if not isinstance(raw, list) or not raw or len(raw) > 500:
            raise ValueError("Knowledge file needs 1..500 entries")
        entries = []
        for q in raw:
            if not isinstance(q, dict):
                raise ValueError("Knowledge entries must be objects")
            entries.append(Entry(str(q.get("q", "")), str(q.get("a", "")),
                                 str(q.get("tags", ""))))
        return cls(entries)

    def assess(self, question: str) -> Assessment:
        """Classify a question: confident match, ambiguous, or unknown.

        Works for English, Telugu and Hindi (script or transliteration)
        questions against entry questions/tags in the same languages.
        """
        q_tokens = tokens(question)
        if not q_tokens:
            return Assessment("unknown")
        # Plural folds (business/busines) count once in the denominator.
        query_weight = sum(_weight(t) for t in q_tokens
                           if not (t + "s" in q_tokens)) or 1.0
        scored = []
        for entry, hay in zip(self.entries, self._hay):
            hits = q_tokens & hay
            if not hits:
                continue
            scored.append((entry, len(hits),
                           sum(_weight(t) for t in hits),
                           any(_strong(t) for t in hits)))
        if not scored:
            return Assessment("unknown")
        scored.sort(key=lambda item: (item[2], item[1]), reverse=True)
        entry, score, weight, strong = scored[0]
        runner_score = scored[1][1] if len(scored) > 1 else 0
        runner_weight = scored[1][2] if len(scored) > 1 else 0.0
        confidence = weight / query_weight
        candidates = tuple((e, sc) for e, sc, _w, _s in scored[:2])
        plausible = score >= 2 or strong
        if not plausible or confidence < MIN_CONFIDENCE:
            return Assessment("unknown", None, confidence, score,
                              runner_score, candidates)
        if (runner_score >= AMBIGUITY_MIN_SCORE
                and runner_weight >= AMBIGUITY_RATIO * weight):
            return Assessment("ambiguous", None, confidence, score,
                              runner_score, candidates)
        return Assessment(
            "match", Match(entry, score, round(confidence, 3), runner_score),
            confidence, score, runner_score, candidates)

    def match(self, question: str):
        """Best approved answer, or None (weak/ambiguous/unknown).

        Callers that need to distinguish ambiguity (clarify) from
        unknown (follow-up) use assess() instead.
        """
        return self.assess(question).match

    def as_prompt_block(self) -> str:
        return self._prompt_block


# -- Turn classification for grounding ------------------------------------
# Unknown *factual questions* must not go freely to the LLM (it invents
# company facts); requirement statements, greetings, acknowledgements and
# clarifications are conversation and do go to the LLM. Deterministic and
# deliberately conservative: anything not clearly a question is treated as
# conversation, anything clearly a question with no approved match gets the
# canned follow-up in the pipeline.
_GREETING = re.compile(
    r"^\s*(hi|hello|hey|namaste|namaskar|good (morning|afternoon|evening)|"
    r"నమస్కారం|నమస్తే|नमस्ते|नमस्कार)\b[\s!.]*$", re.I)
_ACK = re.compile(
    r"^\s*(ok|okay|sure|yes|yeah|great|good|nice|perfect|sounds good|"
    r"thank(s| you)( so much)?|got it|understood|alright|fine|"
    r"సరే|అవును|ధన్యవాదాలు|ठीक है|हाँ|धन्यवाद|शुक्रिया|"
    r"sare|avunu|theek hai|thik hai|dhanyavadalu|shukriya)"
    r"[\s!.]*$", re.I)
_CLARIFICATION = re.compile(
    r"(repeat (that|please)|say (that )?again|didn'?t (hear|understand)|"
    r"what do you mean|can you hear me|are you there|"
    r"మళ్ళీ చెప్పండి|వినిపించడం లేదు|फिर से (बताइए|कहिए)|सुनाई नहीं)",
    re.I)
_REQUIREMENT = re.compile(
    r"(\b(i|we) (need|want|require|are looking for|am looking for)\b"
    r"(?!\s+to (know|ask|understand))|"
    r"\bour requirement is\b|\blooking for (a|an)\b|"
    r"నాకు .{0,40}కావాలి|మాకు .{0,40}కావాలి|"
    r"मुझे .{0,40}चाहिए|हमें .{0,40}चाहिए|"
    r"\b(naaku|maaku)\b.{0,40}\b(kavali|kaavali)\b|"
    r"\b(mujhe|humein|hamein)\b.{0,40}\bchahiye\b)",
    re.I)
_QUESTION_START = re.compile(
    r"^\s*(what|how|when|where|who|whom|whose|why|which|can|could|do|does|"
    r"did|is|are|was|were|will|would|should|tell me|explain|describe|list|"
    r"give me (details|information))\b", re.I)
_QUESTION_WORDS = re.compile(
    r"(ఏమి|ఎలా|ఎక్కడ|ఎప్పుడు|ఎవరు|ఎందుకు|చేస్తారా|ఉందా|అవుతుందా|ఇస్తారా|"
    r"क्या|कैसे|कब|कहाँ|कौन|क्यों|बताइए|"
    r"\b(enti|ela|ekkada|eppudu|evaru|enduku|chestara|avuthunda|istara|"
    r"kya|kaise|kab|kahan|kaun|kyun|bataiye|batao)\b)", re.I)


def classify_turn(text: str) -> str:
    """'greeting'|'ack'|'clarification'|'requirement'|'question'|'statement'."""
    stripped = (text or "").strip()
    if not stripped:
        return "statement"
    if _GREETING.match(stripped):
        return "greeting"
    if _ACK.match(stripped):
        return "ack"
    if _CLARIFICATION.search(stripped):
        return "clarification"
    if _REQUIREMENT.search(stripped) and "?" not in stripped:
        return "requirement"
    if "?" in stripped or _QUESTION_START.search(stripped) \
            or _QUESTION_WORDS.search(stripped):
        return "question"
    return "statement"
