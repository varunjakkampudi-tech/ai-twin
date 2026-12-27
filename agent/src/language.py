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


# Explicit switch requests (Varun 2026-12-27): "Please speak in Telugu",
# "Hindi mein baat karo", "Speak in English", script forms too. The
# chosen language persists for following turns until changed.
_SWITCH_PATTERNS = [
    ("te", re.compile(
        r"\b(speak|talk|reply|answer|continue|switch)\b.{0,20}\btelugu\b|"
        r"\btelugu\b.{0,20}\b(lo|matlad|matladandi|cheppandi|please)\b|"
        r"తెలుగులో|తెలుగు మాట్లాడ", re.I)),
    ("hi", re.compile(
        r"\b(speak|talk|reply|answer|continue|switch)\b.{0,20}\bhindi\b|"
        r"\bhindi\b.{0,20}\b(mein|me|baat|bolo|boliye|please)\b|"
        r"हिंदी में|हिन्दी में|हिंदी बोल", re.I)),
    ("en", re.compile(
        r"\b(speak|talk|reply|answer|continue|switch)\b.{0,20}\benglish\b|"
        r"\benglish\b.{0,20}\b(mein|lo|bolo|matladandi|please)\b|"
        r"ఇంగ్లీషులో|अंग्रेज़ी में|अंग्रेजी में", re.I)),
]

SWITCH_ACK = {
    "te": "సరే, ఇక నుండి తెలుగులోనే మాట్లాడతాను. మీకు ఎలా సహాయం చేయగలను?",
    "hi": "ठीक है, अब से मैं हिंदी में ही बात करूँगा। मैं आपकी कैसे मदद कर सकता हूँ?",
    "en": "Sure, I will speak in English from now on. How can I help you?",
}


def detect_language_request(text: str):
    """Explicit 'speak in X' request -> 'te'/'hi'/'en', else None."""
    for lang, pattern in _SWITCH_PATTERNS:
        if pattern.search(text or ""):
            return lang
    return None


REPLY_INSTRUCTIONS = {
    "te": ("LANGUAGE FOR THIS REPLY: The client spoke Telugu. Reply ONLY "
           "in Telugu, written in Telugu script (not English, not "
           "romanised Telugu). Keep it to one or two short sentences."),
    "hi": ("LANGUAGE FOR THIS REPLY: The client spoke Hindi. Reply ONLY "
           "in Hindi, written in Devanagari script (not English, not "
           "romanised Hindi). Keep it to one or two short sentences."),
    "en": ("LANGUAGE FOR THIS REPLY: Reply in English, one or two short "
           "sentences."),
}
