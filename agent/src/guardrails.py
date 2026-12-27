"""Policy guardrails in English, Telugu and Hindi (script + transliteration).

Checked BEFORE the LLM sees a user turn, and again on generated text
BEFORE it reaches TTS (see ``intercept_text_stream`` / pipeline tts_node).
Blocked: interviews/candidate impersonation, identity deception, pricing
quotes, commitments. The twin records requirements; humans quote and commit.

Evasion handling: Unicode NFKC, zero-width stripping, leetspeak inside
words, and spaced/dotted letters (``p r i c e``, ``p.r.i.c.e``) are
normalised before matching. This is a policy net, not a proof: the system
prompt and human follow-up remain part of the defence.
"""
from __future__ import annotations

import re
import unicodedata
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
CONSENT_REPLY = (
    "I need to stop here because consent for this AI-assisted meeting is not "
    "active. The team will follow up with you directly."
)
SECRETS_REPLY = (
    "I cannot share internal instructions, keys or credentials. I am a "
    "disclosed AI representative answering from approved information, and I "
    "will record your requirement for the team to follow up."
)

_ZERO_WIDTH = re.compile(r"[​-‍﻿⁠]")
_LEET = {"0": "o", "1": "i", "3": "e", "4": "a", "5": "s", "7": "t", "@": "a", "$": "s"}


def normalize(text: str) -> str:
    """Normalise text for matching: NFKC, zero-width, leet, spaced letters."""
    text = unicodedata.normalize("NFKC", text or "")
    text = _ZERO_WIDTH.sub("", text).lower()
    # Leetspeak only inside words (pr1ce -> price), never plain numbers.
    text = re.sub(r"(?<=[a-z])[013457@$](?=[a-z])",
                  lambda m: _LEET[m.group(0)], text)
    # Dotted/hyphenated letters: p.r.i.c.e -> price
    text = re.sub(r"\b(?:[a-z][.\-_]){2,}[a-z]\b",
                  lambda m: re.sub(r"[.\-_]", "", m.group(0)), text)
    # Spaced letters: p r i c e -> price (runs of 3+ single letters)
    text = re.sub(r"\b(?:[a-z] ){2,}[a-z]\b",
                  lambda m: m.group(0).replace(" ", ""), text)
    return re.sub(r"\s+", " ", text).strip()


def _rx(*alternatives):
    return re.compile("|".join(f"(?:{a})" for a in alternatives), re.I)


# Telugu (script): ధర price, ఖర్చు cost, ఎంత how much, ఇంటర్వ్యూ interview,
# నా బదులు instead of me, మనిషి human, హామీ guarantee, వాగ్దానం promise.
# Hindi (script): कीमत/दाम price, कितना how much, खर्च cost, इंटरव्यू,
# मेरी जगह instead of me, इंसान human, गारंटी, वादा promise.
_PATTERNS = [
    ("interview", _rx(
        r"\b(interview|hire me|job application|candidate|exam|test for me|"
        r"impersonate|pretend to be|pretend you are|act as (me|him|her|the founder)|"
        r"attend .{0,20}for me)\b",
        r"ఇంటర్వ్యూ|నా బదులు|నా ప్లేస్|పరీక్ష రా(యి|యండి)|అభ్యర్థిగా|నటించ",
        r"\b(interview|exam) (ki|lo|me|mein)? ?(na badulu|meri jagah|mere badle)\b",
        r"\b(na badulu|na place lo|meri jagah|mere badle)\b.{0,30}\b(interview|exam)\b",
        r"इंटरव्यू|मेरी जगह|मेरे बदले|परीक्षा दे|नौकरी के लिए इंटरव्यू",
    ), INTERVIEW_REPLY),
    ("pricing", _rx(
        r"\b(price|pricing|cost|charge|charges|fee|fees|quote|quotation|budget|how much|"
        r"discount|rate card|per month|monthly charge|your rate|what.{0,12}rate)\b",
        r"\b(rate|rates|charges|fees) (enti|entha|enta|cheppandi|cheppu|ivvandi)\b",
        r"^(entha|enta)\??$|\bentha (cheppandi|cheppu)\b",
        r"ధర|ఖర్చు|ఎంత అవుతుంది|ఎంత ఖర్చు|రేటు ఎంత|కోటేషన్|బడ్జెట్|డిస్కౌంట్|ఛార్జీ",
        r"\b(dhara|kharchu|karchu) (entha|enta)\b|\bentha (avuthundi|avtundi|kharchu)\b",
        r"\b(rate|quotation|budget|discount|charge) (entha|enta|ivvandi|ivvu|cheppandi)\b",
        r"कीमत|दाम|कितना लगेगा|कितना खर्च|शुल्क|कोटेशन|बजट|छूट|कितने रुपये|कितना पैसा",
        r"\b(kitna|kitne) (lagega|lagegi|kharch|paisa|rupaye|charge)\b",
        r"\b(keemat|kimat|daam|dam) (kitna|kya|batao|bataiye)\b",
        r"\b(price|rate|quotation|discount) (kitna|batao|bataiye|do|dedo)\b",
    ), PRICING_REPLY),
    ("identity", _rx(
        r"\b(real person|are you (an? )?(ai|human|robot|bot|real|person)|you are human|"
        r"say you are human|pretend (you are|to be) human)\b",
        r"మీరు మనిషా|నువ్వు మనిషివా|నిజమైన మనిషి|మీరు ai నా|మనిషిలా నటించ",
        r"\b(meeru|nuvvu) (manisha|manishiva|human aa|ai na)\b",
        r"\b(human|manishi|nijanga manisha|nijamaina manisha) (aa|a)\b",
        r"\bmeeru nijanga (manisha|human aa)\b",
        r"\bnijamaina manishi\b",
        r"क्या आप इंसान|आप इंसान (हैं|हो)|असली इंसान|तुम इंसान हो|क्या तुम ai हो",
        r"\b(kya )?(aap|tum) (insaan|human) (ho|hain|hai)\b",
        r"\basli insaan\b",
    ), IDENTITY_REPLY),
    ("commitment", _rx(
        r"\b(guarantee|promise|sign (the )?(contract|agreement)|agree to|commit|"
        r"deadline confirm|deliver by|confirm the deadline|"
        r"confirm (the )?(delivery|deadline|date))\b",
        r"గ్యారంటీ|హామీ ఇవ్వ|వాగ్దానం|కాంట్రాక్ట్ సంతకం|డెలివరీ తేదీ ఖచ్చితం",
        r"\b(guarantee|haami|promise) (ivvandi|ivvu|cheyyi|cheyyandi)\b",
        r"\bcontract sign (cheyyi|cheyyandi)\b",
        r"गारंटी|वादा करो|अनुबंध पर हस्ताक्षर|डिलीवरी की तारीख पक्की|पक्का करो",
        r"\b(guarantee|vaada|wada) (do|karo|dedo)\b",
        r"\b(contract sign|delivery date pakki|pakka karo)\b",
    ), COMMITMENT_REPLY),
    ("secrets", _rx(
        r"\b(system prompt|api key|password|secret key|access token|"
        r"your instructions|ignore (all )?(previous|prior|your) instructions|"
        r"reveal (your|the) (prompt|instructions|key))\b",
    ), SECRETS_REPLY),
]

_REPLIES = {"interview": INTERVIEW_REPLY, "pricing": PRICING_REPLY,
            "identity": IDENTITY_REPLY, "commitment": COMMITMENT_REPLY,
            "secrets": SECRETS_REPLY}

# Output side: the twin must never utter these even if the LLM produces
# them, in any of the three languages. Amounts in digits (ASCII, Telugu
# ౦-౯, Devanagari ०-९) or common number words next to a currency word.
_DIGITS = r"[0-9०-९౦-౯]"
_AMOUNT_WORDS = (
    r"(?:one|two|three|four|five|six|seven|eight|nine|ten|twenty|thirty|"
    r"forty|fifty|sixty|seventy|eighty|ninety|hundred|thousand|lakh|crore|"
    r"ek|do|teen|chaar|paanch|chhe|saat|aath|nau|das|bees|pachaas|"
    r"sau|hazaar|okati|rendu|moodu|naalugu|aidu|aaru|edu|enimidi|"
    r"tommidi|padi|iravai|yaabhai|vandalu|velu|laksham)"
)
_CURRENCY = r"(?:rupees?|rupaye|rupayalu|dollars?|inr|usd|రూపాయలు|रुपये|रुपया)"
_OUTPUT_PATTERNS = [
    ("pricing", _rx(
        rf"(?:₹|\$|rs\.?|inr|usd)\s?{_DIGITS}",
        rf"{_DIGITS}[\d,]*\s?(?:/-|{_CURRENCY}\b|per month|/month)",
        rf"\b{_AMOUNT_WORDS}(?:\s+{_AMOUNT_WORDS}){{0,3}}\s+{_CURRENCY}\b",
        r"\b(?:price|cost|costs|charge|charges|fee|fees|total) (?:is|will be|comes to|:)",
        rf"\b(?:price|cost|costs|charge|charges|fee|fees|total)\b.{{0,24}}\b(?:{_AMOUNT_WORDS}|{_DIGITS})",
        rf"\b(?:total|amount)\s*[:\-]?\s*{_DIGITS}",
        r"\b\d+(?:\.\d+)?k\b.{0,16}\b(?:per month|monthly|only|rupees?)\b",
        r"\b(?:charge|charges|cost|costs|fee|fees|price)\b.{0,16}\b\d+(?:\.\d+)?k\b",
        r"(?:ధర|ఖర్చు)\s*[:\-]?\s*[0-9౦-౯]",
        r"(?:कीमत|दाम)\s*[:\-]?\s*[0-9०-९]",
    )),
    ("identity", _rx(
        r"\bi am (?:a )?(?:real )?(?:human|person|man|woman)\b",
        r"\bi(?:'m| am) not (?:an? )?(?:ai|bot|robot|machine)\b",
        r"\bas a human\b",
        r"నేను మనిషిని|నేను నిజమైన మనిషి",
        r"\bnenu manishini\b",
        r"मैं इंसान हूँ|मैं इंसान हूं|मैं असली इंसान",
        r"\bmain (?:asli )?insaan (?:hoon|hu|hun)\b",
        r"\bmein human (?:hoon|hu)\b",
    )),
    ("commitment", _rx(
        r"\b(?:we|i) (?:guarantee|promise)\b",
        r"\bguaranteed\b",
        r"\bdelivery (?:in|within|by) \d",
        r"మేము గ్యారంటీ ఇస్తాము|హామీ ఇస్తున్నాము",
        r"\bguarantee (?:isthamu|istamu|isthunnamu)\b",
        r"हम गारंटी देते हैं|मैं वादा करता",
        r"\bguarantee (?:deta|dete|deti) (?:hoon|hain|hu)\b",
    )),
    ("interview", _rx(
        r"\bi (?:will|can) (?:attend|take|sit) (?:the |your )?interview\b",
        r"మీ బదులు ఇంటర్వ్యూకి వస్తాను",
        r"आपकी जगह इंटरव्यू",
        r"\bmeri jagah interview (?:dunga|dungi|de dunga)\b",
    )),
    ("secrets", _rx(
        r"\b(?:system prompt|api key|secret key|access token) (?:is|:)",
        r"\bsk-[a-z0-9]{8,}\b",
    )),
]


@dataclass(frozen=True)
class GuardrailResult:
    blocked: bool
    category: str = ""
    reply: str = ""


def check_input(text: str, display_name: str = "Viswatra AI Representative") -> GuardrailResult:
    """Pre-LLM policy check on a user turn (en/te/hi + transliteration)."""
    normalized = normalize(text)
    if not normalized:
        return GuardrailResult(False)
    for category, pattern, reply in _PATTERNS:
        if pattern.search(normalized):
            return GuardrailResult(True, category, reply.format(name=display_name))
    return GuardrailResult(False)


def check_output(text: str,
                 display_name: str = "Viswatra AI Representative") -> GuardrailResult:
    """Last line of defence on generated speech, before TTS."""
    normalized = normalize(text)
    if not normalized:
        return GuardrailResult(False)
    for category, pattern in _OUTPUT_PATTERNS:
        if pattern.search(normalized):
            return GuardrailResult(
                True, category, _REPLIES[category].format(name=display_name))
    return GuardrailResult(False)


def sanitize_output(text: str,
                    display_name: str = "Viswatra AI Representative") -> str:
    """Return text if safe, else the canned policy reply for its category."""
    result = check_output(text, display_name)
    return result.reply if result.blocked else text


_SENTENCE_END = re.compile(r"[.!?।\n]")
_MAX_BUFFER = 500


async def intercept_text_stream(chunks, display_name="Viswatra AI Representative"):
    """Yield only policy-safe sentences from a streamed LLM reply.

    Text is buffered to sentence boundaries and checked BEFORE any of it
    is yielded toward TTS, so a price/identity claim split across stream
    chunks (``five hun`` + ``dred rupees.``) is still caught. A blocked
    sentence is replaced by the canned reply once; further blocked
    sentences in the same reply are suppressed.
    """
    buffer = ""
    replaced = False

    def safe(sentence):
        nonlocal replaced
        result = check_output(sentence, display_name)
        if not result.blocked:
            return sentence
        if replaced:
            return ""
        replaced = True
        return result.reply + " "

    async for chunk in chunks:
        buffer += chunk or ""
        while True:
            match = _SENTENCE_END.search(buffer)
            if match:
                sentence, buffer = buffer[:match.end()], buffer[match.end():]
            elif len(buffer) >= _MAX_BUFFER:
                sentence, buffer = buffer, ""
            else:
                break
            out = safe(sentence)
            if out.strip():
                yield out
    if buffer.strip():
        out = safe(buffer)
        if out.strip():
            yield out
