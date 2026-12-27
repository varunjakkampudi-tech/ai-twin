"""Reply-language detection/routing for English, Telugu and Hindi.

Live finding 2026-12-27: Telugu/Hindi questions were understood but
answered in English (English knowledge/canned replies + Cartesia TTS
fixed to language="en"). Detection is script-first, then common
transliteration markers from STT output; English is the default.
"""
from __future__ import annotations

import re

_TELUGU_SCRIPT = re.compile(r"[ఀ-౿]")
_DEVANAGARI = re.compile(r"[ऀ-ॿ]")

# Transliterated markers (STT often romanises Telugu/Hindi). Whole-word
# matches only, scored; needs >=2 markers or 1 strong marker to switch.
_TE_WORDS = {
    "meeru", "nuvvu", "naa", "naaku", "maaku", "kosam", "cheyagalara",
    "cheyandi", "cheppandi", "enti", "entha", "ela", "ekkada", "eppudu",
    "kaavali", "kavali", "undi", "unnaru", "chestara", "chestunnaru",
    "avuthundi", "avtundi", "meeru", "businesski", "websiteki",
}
_TE_STRONG = {"cheyagalara", "cheppandi", "cheyandi", "meeru", "naaku"}
_HI_WORDS = {
    "kya", "aap", "mera", "meri", "mere", "hai", "hain", "sakte",
    "sakta", "sakti", "chahiye", "kaise", "kab", "kahan", "kyun",
    "bana", "banaye", "bataiye", "batao", "liye", "mujhe", "aapka",
    "aapki", "hoga", "hogi", "karenge", "kijiye",
}
_HI_STRONG = {"bataiye", "chahiye", "mujhe", "aapka", "kijiye"}


def detect_language(text: str) -> str:
    """Return 'te', 'hi' or 'en' for a user turn."""
    text = text or ""
    if len(_TELUGU_SCRIPT.findall(text)) >= 2:
        return "te"
    if len(_DEVANAGARI.findall(text)) >= 2:
        return "hi"
    words = set(re.findall(r"[a-z]+", text.lower()))
    te = len(words & _TE_WORDS) + (2 if words & _TE_STRONG else 0)
    hi = len(words & _HI_WORDS) + (2 if words & _HI_STRONG else 0)
    if te >= 2 and te > hi:
        return "te"
    if hi >= 2 and hi > te:
        return "hi"
    return "en"


# Explicit switch requests (live finding 2026-12-27): "Please speak in Telugu",
# "Hindi mein baat karo", "Speak in English", script forms too. The
# chosen language persists for following turns until changed.
_SWITCH_PATTERNS = [
    ("te", re.compile(
        r"\b(speak|talk|reply|answer|continue|switch|change|set)\b.{0,24}\btelugu\b|"
        r"\btelugu\b.{0,20}\b(lo|matlad|matladandi|cheppandi|please)\b|"
        r"\b(matladandi|cheppandi)\b.{0,16}\btelugu\b|"
        r"\blanguage\b.{0,16}\btelugu\b|"
        r"తెలుగులో|తెలుగు మాట్లాడ", re.I)),
    ("hi", re.compile(
        r"\b(speak|talk|reply|answer|continue|switch|change|set)\b.{0,24}\bhindi\b|"
        r"\bhindi\b.{0,20}\b(mein|me|baat|bolo|boliye|please)\b|"
        r"\b(baat karo|boliye|bolo)\b.{0,16}\bhindi\b|"
        r"\b(language|bhasha)\b.{0,16}\bhindi\b|"
        r"हिंदी में|हिन्दी में|हिंदी बोल", re.I)),
    ("en", re.compile(
        r"\b(speak|talk|reply|answer|continue|switch|change|set)\b.{0,24}\benglish\b|"
        r"\benglish\b.{0,20}\b(mein|lo|bolo|matladandi|please)\b|"
        r"\blanguage\b.{0,16}\benglish\b|"
        r"ఇంగ్లీషులో|अंग्रेज़ी में|अंग्रेजी में", re.I)),
]

# Acknowledgement wording (overnight audit): polite, natural, and
# gender-neutral so the same lines work for every voice/user. Telugu
# uses the respectful "andi" address; Hindi avoids gendered verb forms
# ("baatcheet ... hogi" instead of "main ... karunga/karungi").
SWITCH_ACK = {
    "te": "సరే అండి, ఇకపై తెలుగులోనే మాట్లాడతాను. చెప్పండి, మీకు ఎలా సహాయం చేయగలను?",
    "hi": "ठीक है, अब से हमारी बातचीत हिंदी में ही होगी। बताइए, मैं आपकी कैसे मदद करूँ?",
    "en": "Sure, I will speak in English from now on. How can I help you?",
}
# One-line acknowledgement prefixed to a real answer when the switch
# request and the question arrive in the same turn.
SWITCH_ACK_SHORT = {
    "te": "సరే అండి, తెలుగులోనే చెబుతాను.",
    "hi": "ठीक है, हिंदी में ही जवाब मिलेगा।",
    "en": "Sure, in English.",
}

# Words that make up a bare switch request. Anything substantive left
# after removing them is a real question/requirement that must be
# answered in full, not swallowed by the acknowledgement.
_SWITCH_FILLER = {
    "please", "speak", "talk", "reply", "answer", "continue", "switch",
    "change", "set", "language", "bhasha", "in", "to", "me", "now",
    "from", "on", "telugu", "hindi", "english", "mein", "baat", "karo",
    "bolo", "boliye", "lo", "matladandi", "matlad", "cheppandi",
    "kijiye", "karna", "hai", "na", "only", "just",
    "తెలుగులో", "తెలుగు", "మాట్లాడండి", "చెప్పండి", "ఇంగ్లీషులో",
    "हिंदी", "हिन्दी", "में", "बात", "कीजिए", "बोलिए", "अंग्रेज़ी", "अंग्रेजी",
}
# Whitespace/punctuation split keeps Telugu/Devanagari words whole
# (combining vowel signs would split them under a \\w pattern).
_WORD = re.compile(r"[^\s,.!?;:\"'()]+")


def switch_request_only(text: str) -> bool:
    """True when the turn is only a language-switch request.

    "Please speak in Telugu" -> True (acknowledge only).
    "Hindi mein bataiye, aap kya services dete hain?" -> False: the
    question must be answered in full in the new language; returning
    the acknowledgement alone drops the client's question (overnight
    audit Hindi full-answer fix).
    """
    words = [w.lower() for w in _WORD.findall(text or "")]
    residual = [w for w in words if w not in _SWITCH_FILLER]
    if len(residual) >= 3:
        return False
    if "?" in (text or "") and len(residual) >= 2:
        return False
    return True


def detect_language_request(text: str):
    """Explicit 'speak in X' request -> 'te'/'hi'/'en', else None."""
    for lang, pattern in _SWITCH_PATTERNS:
        if pattern.search(text or ""):
            return lang
    return None


# -- TTS language capability (audit #2 item 5) ---------------------------
# Cartesia sonic-3 speaks en/te/hi (language set per turn). Deepgram Aura
# voices are single-language, named aura-2-<voice>-<lang> (the pinned
# livekit-agents 1.8.13 plugin lists only -en Aura models); feeding
# Telugu/Hindi script to an English Aura voice garbles it. Rule: a reply
# whose language the TTS provider cannot speak is NEVER sent to TTS in
# that language - the pipeline speaks TTS_LANGUAGE_NOTICE in English
# instead and logs the substitution. Use Cartesia for te/hi meetings.
TTS_LANGUAGE_NOTICE = (
    "I cannot speak that language clearly with the current voice, so I "
    "will continue in English and note your question for the team to "
    "follow up."
)


def tts_supports_language(provider: str, language: str,
                          model: str = "") -> bool:
    """True only when the TTS provider can actually speak ``language``."""
    provider = (provider or "").strip().lower()
    language = (language or "en").strip().lower()
    if provider == "cartesia":
        return language in ("en", "te", "hi")
    if provider == "deepgram":
        # Aura model suffix is its only language (aura-2-zeus-en -> en).
        suffix = (model or "").strip().lower().rsplit("-", 1)[-1]
        spoken = suffix if suffix in ("en", "es") else "en"
        return language == spoken
    return False  # unknown provider: fail closed, never garble


def script_language(text: str):
    """'te'/'hi' when text contains that script, else None."""
    if _TELUGU_SCRIPT.search(text or ""):
        return "te"
    if _DEVANAGARI.search(text or ""):
        return "hi"
    return None


def safe_tts_text(text: str, reply_language: str, provider: str,
                  model: str = ""):
    """Return (text_to_speak, spoken_language, substituted).

    Substitutes the English notice when the reply language (or the
    script actually present in the text) cannot be spoken by the
    provider - the last line of defence before synthesis.
    """
    needed = script_language(text) or (reply_language or "en")
    if tts_supports_language(provider, needed, model):
        return text, needed, False
    return TTS_LANGUAGE_NOTICE, "en", True


REPLY_INSTRUCTIONS = {
    "te": ("LANGUAGE FOR THIS REPLY: The client spoke Telugu. Reply ONLY "
           "in Telugu, written in Telugu script (not English, not "
           "romanised Telugu). Answer the question fully in two or "
           "three complete sentences - never a one-line or partial "
           "answer - using only the approved knowledge, keeping "
           "business and place names accurate."),
    "hi": ("LANGUAGE FOR THIS REPLY: The client spoke Hindi. Reply ONLY "
           "in Hindi, written in Devanagari script (not English, not "
           "romanised Hindi). Answer the question fully in two or "
           "three complete sentences - never a one-line or partial "
           "answer - using only the approved knowledge, keeping "
           "business and place names accurate."),
    "en": ("LANGUAGE FOR THIS REPLY: Reply in English. Answer the "
           "question fully in two or three complete sentences."),
}

SWITCH_ACK_INSTRUCTION = (
    " The client just asked to switch language and asked a question in "
    "the same turn: begin with a one-line acknowledgement in the new "
    "language, then answer their question fully. Do not stop at the "
    "acknowledgement."
)
