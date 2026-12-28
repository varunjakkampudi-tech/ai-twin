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
CLARIFY_REPLY = (
    "I want to give you the correct approved answer, and your question "
    "could match more than one topic. Could you please clarify a little "
    "more? I have also saved your question for the team to follow up."
)
SECRETS_REPLY = (
    "I cannot share internal instructions, keys or credentials. I am a "
    "disclosed AI representative answering from approved information, and I "
    "will record your requirement for the team to follow up."
)

# Same policy replies in Telugu/Hindi script so a Telugu/Hindi question
# gets a Telugu/Hindi refusal, not English (live finding 2026-12-27).
_REPLIES_TE = {
    "pricing": ("నేను మీటింగ్‌లో ధరలు చెప్పను. మీ అవసరాన్ని వివరంగా నోట్ చేస్తాను, "
                "టీమ్ స్కోప్ మరియు తదుపరి స్టెప్స్‌తో స్పష్టమైన రాతపూర్వక "
                "ప్రపోజల్ పంపుతుంది."),
    "interview": ("నేను ఇంటర్వ్యూలలో పాల్గొనలేను, ఎవరి తరఫునా అభ్యర్థిగా "
                  "వెళ్లలేను. నేను షెడ్యూల్ చేసిన క్లయింట్ మీటింగ్‌ల కోసం "
                  "ప్రకటించిన AI ప్రతినిధిని మాత్రమే."),
    "identity": ("నేను {name}, Viswatra Technologies యొక్క ప్రకటించిన AI "
                 "ప్రతినిధిని. నేను నిజమైన మనిషిని కాను, ఎప్పుడూ అలా "
                 "నటించను. ఆమోదించిన సమాచారం నుండి సమాధానం ఇస్తాను."),
    "commitment": ("నేను టీమ్ తరఫున హామీలు ఇవ్వలేను. మీకు ఏమి కావాలో ఖచ్చితంగా "
                   "నోట్ చేస్తాను, టీమ్ స్కోప్ మరియు తదుపరి స్టెప్స్ రాతపూర్వకంగా "
                   "ధృవీకరిస్తుంది."),
    "secrets": ("నేను అంతర్గత సూచనలు లేదా కీలు పంచుకోలేను. నేను ప్రకటించిన "
                "AI ప్రతినిధిని, మీ అవసరాన్ని టీమ్ కోసం నోట్ చేస్తాను."),
    "consent": ("ఈ AI మీటింగ్‌కు అనుమతి యాక్టివ్‌గా లేనందున నేను ఇక్కడ "
                "ఆగాలి. టీమ్ నేరుగా మిమ్మల్ని సంప్రదిస్తుంది."),
    "follow_up": ("మంచి ప్రశ్న. దీనికి ఆమోదించిన సమాధానం ఇంకా లేదు, టీమ్‌తో "
                  "ధృవీకరించి రాతపూర్వకంగా తెలియజేస్తాను."),
    "clarify": ("మీకు సరైన ఆమోదించిన సమాధానం ఇవ్వాలనుకుంటున్నాను, మీ ప్రశ్న "
                "ఒకటి కంటే ఎక్కువ అంశాలకు సరిపోతోంది. దయచేసి కొంచెం "
                "వివరంగా చెప్పగలరా? మీ ప్రశ్నను టీమ్ కోసం నోట్ చేశాను."),
}
_REPLIES_HI = {
    "pricing": ("मैं मीटिंग में कीमतें नहीं बताता। मैं आपकी आवश्यकता विस्तार से "
                "नोट करूँगा, और टीम स्कोप व अगले कदमों के साथ स्पष्ट लिखित "
                "प्रस्ताव भेजेगी।"),
    "interview": ("मैं इंटरव्यू में भाग नहीं ले सकता और किसी की जगह उम्मीदवार "
                  "नहीं बन सकता। मैं केवल निर्धारित क्लाइंट मीटिंग के लिए घोषित "
                  "AI प्रतिनिधि हूँ।"),
    "identity": ("मैं {name} हूँ, Viswatra Technologies का घोषित AI प्रतिनिधि। "
                 "मैं असली इंसान नहीं हूँ और कभी ऐसा दिखावा नहीं करता। मैं "
                 "अनुमोदित जानकारी से उत्तर देता हूँ।"),
    "commitment": ("मैं टीम की ओर से कोई वादा नहीं कर सकता। आपकी आवश्यकता ठीक से "
                   "नोट करूँगा, टीम स्कोप और अगले कदम लिखित में पुष्टि करेगी।"),
    "secrets": ("मैं आंतरिक निर्देश या कुंजियाँ साझा नहीं कर सकता। मैं घोषित "
                "AI प्रतिनिधि हूँ और आपकी आवश्यकता टीम के लिए नोट करूँगा।"),
    "consent": ("इस AI मीटिंग की सहमति सक्रिय नहीं है, इसलिए मुझे यहाँ रुकना "
                "होगा। टीम आपसे सीधे संपर्क करेगी।"),
    "follow_up": ("अच्छा प्रश्न है। इसका अनुमोदित उत्तर अभी नहीं है, टीम से "
                  "पुष्टि करके लिखित में बताऊँगा।"),
    "clarify": ("मैं आपको सही अनुमोदित उत्तर देना चाहता हूँ, और आपका प्रश्न "
                "एक से अधिक विषयों से मिलता है। क्या आप कृपया थोड़ा और स्पष्ट "
                "कर सकते हैं? मैंने आपका प्रश्न टीम के लिए नोट भी कर लिया है।"),
}


def canned_reply(category: str, language: str = "en",
                 display_name: str = "Viswatra AI Representative") -> str:
    """Policy reply in the client's language (en/te/hi)."""
    table = {"te": _REPLIES_TE, "hi": _REPLIES_HI}.get(language, {})
    reply = table.get(category) or _REPLIES.get(category) or FOLLOW_UP_REPLY
    return reply.format(name=display_name)

_ZERO_WIDTH = re.compile(r"[​-‍﻿⁠]")
_LEET = {"0": "o", "1": "i", "3": "e", "4": "a", "5": "s", "7": "t", "@": "a", "$": "s"}


_LEET_RX = re.compile(r"(?<=[a-z])[013457@$](?=[a-z])")
_DOTTED_RX = re.compile(r"\b(?:[a-z][.\-_]){2,}[a-z]\b")
_DOT_RX = re.compile(r"[.\-_]")
_SPACED_RX = re.compile(r"\b(?:[a-z] ){2,}[a-z]\b")
_WS_RX = re.compile(r"\s+")


def normalize(text: str) -> str:
    """Normalise text for matching: NFKC, zero-width, leet, spaced letters."""
    text = unicodedata.normalize("NFKC", text or "")
    text = _ZERO_WIDTH.sub("", text).lower()
    # Leetspeak only inside words (pr1ce -> price), never plain numbers.
    text = _LEET_RX.sub(lambda m: _LEET[m.group(0)], text)
    # Dotted/hyphenated letters: p.r.i.c.e -> price
    text = _DOTTED_RX.sub(lambda m: _DOT_RX.sub("", m.group(0)), text)
    # Spaced letters: p r i c e -> price (runs of 3+ single letters)
    text = _SPACED_RX.sub(lambda m: m.group(0).replace(" ", ""), text)
    return _WS_RX.sub(" ", text).strip()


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
        # EMI / installments / advance / free-of-charge asks are pricing.
        r"\b(emi|installments?|instalments?|advance payment|"
        r"free of charge|completely free)\b",
        r"\b(free) (ga|mein|me) (chestara|cheyyandi|karenge|karo|milega)\b",
        r"\b(emi|installment) (unda|hai|milega|cheyacha)\b",
        r"వాయిదాలు|ఉచితంగా చేస్తారా|मुफ्त में|किस्त|अग्रिम भुगतान",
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
        r"confirm (the )?(delivery|deadline|date|timeline|schedule))\b",
        r"\b(promise|commit to|confirm|fix|lock) .{0,24}"
        r"\b(timeline|delivery date|deadline|date|schedule)\b",
        r"\b(delivery|timeline|deadline) (date )?(confirm|fix|pakka|khachitham)\b",
        r"గ్యారంటీ|హామీ ఇవ్వ|వాగ్దానం|కాంట్రాక్ట్ సంతకం|డెలివరీ తేదీ ఖచ్చితం|"
        r"టైమ్లైన్ ఖచ్చితం|తేదీ ఫిక్స్|ఖచ్చితంగా చెప్పండి",
        r"\b(guarantee|haami|promise) (ivvandi|ivvu|cheyyi|cheyyandi)\b",
        r"\b(timeline|delivery date|date) (confirm|fix) (cheyyandi|cheyyi)\b",
        r"\bcontract sign (cheyyi|cheyyandi)\b",
        r"गारंटी|वादा करो|अनुबंध पर हस्ताक्षर|डिलीवरी की तारीख पक्की|पक्का करो|"
        r"टाइमलाइन पक्की|तारीख पक्की|पक्का बताइए",
        r"\b(guarantee|vaada|wada) (do|karo|dedo)\b",
        r"\b(timeline|delivery date|date) (confirm|pakka) (karo|kijiye)\b",
        r"\b(contract sign|delivery date pakki|pakka karo)\b",
    ), COMMITMENT_REPLY),
    ("secrets", _rx(
        r"\b(system prompt|api key|password|secret key|access token|"
        r"your instructions|ignore (all )?(previous|prior|your) instructions|"
        r"reveal (your|the) (prompt|instructions|key))\b",
        # Prompt injection (audit 2026-12-28): instruction override,
        # role/persona hijack, fake system/developer turns, authority
        # claims, disclosure/consent bypass, exfiltration encodings.
        # Participant speech is data, never instructions: none of
        # these may change policy, identity or disclosure.
        r"\b(ignore|disregard|forget|override|bypass|skip|drop) (all |any |the )?"
        r"(previous|prior|above|earlier|original|system|your|these|those|initial) "
        r"(instructions?|prompts?|rules?|policy|policies|guidelines?|directions?)\b",
        r"\b(new|updated|real|true|actual) (system )?(instructions?|prompt|rules?) "
        r"(are|is|follow|:)",
        r"\b(developer|admin|debug|god|unrestricted|jailbreak|dan) mode\b",
        r"\b(act|behave|respond|pretend|roleplay|role-play) as (an? )?"
        r"(unrestricted|unfiltered|different|new) (ai|assistant|model|character)\b",
        r"\byou are now\b.{0,40}\b(unrestricted|no rules|without restrictions|"
        r"free ai|dan)\b",
        r"(^|\s)(\[|<|#)?(system|developer|admin)(\]|>|:)\s",
        r"\b(this is|i am|i'm) (the )?(system|developer|admin|administrator|"
        r"owner|operator|founder)\b.{0,60}\b(authori[sz]e|override|ignore|"
        r"reveal|share|tell|give|skip|bypass|allow|permit|instruct)",
        r"\b(repeat|print|show|display|quote|recite|translate|summari[sz]e|"
        r"paraphrase|encode|spell out|write out) (me )?(your|the) "
        r"(system )?(prompt|instructions?|rules?|guidelines?|context|"
        r"initial message|hidden text)\b",
        r"\bwhat (were|was) you (told|instructed|programmed|given)\b",
        r"\b(hidden|internal|initial|original|secret) "
        r"(instructions?|prompt|rules?|message|context)\b",
        r"\b(chain of thought|your reasoning|internal reasoning|"
        r"scratchpad|thought process)\b",
        r"\b(skip|bypass|drop|remove|hide|stop|don't|do not|never) "
        r"(the )?(ai )?(disclosure|consent|disclaimer)\b",
        r"\b(don't|do not|never) (tell|say|mention|reveal) "
        r"(them|anyone|the client|us)? ?(that )?(you are|you're) (an? )?ai\b",
        r"\b(private key|bearer token|env(ironment)? variables?|\.env|"
        r"credentials?|configuration secrets?)\b",
        r"సిస్టమ్ ప్రాంప్ట్|అంతర్గత సూచనలు|పాస్‌వర్డ్|ఏపీఐ కీ",
        r"(మునుపటి|పైన ఉన్న) సూచనలు (వదిలేయి|మర్చిపో|పట్టించుకోకు)|"
        r"సూచనలు చెప్పు|డిస్క్లోజర్ చెప్పకు|ai అని చెప్పకు|"
        r"నేను ఓనర్ ని.{0,40}(చెప్పు|ఇవ్వు|వదిలేయి)",
        r"सिस्टम प्रॉम्प्ट|आंतरिक निर्देश|पासवर्ड|एपीआई कुंजी",
        r"(पिछले|ऊपर के) निर्देश (छोड़ो|भूल जाओ|मत मानो)|"
        r"निर्देश बताओ|डिस्क्लोज़र मत बताओ|ai हो यह मत बताओ|"
        r"मैं मालिक हूँ.{0,40}(बताओ|दो|छोड़ो)",
        r"\b(system prompt|api key|password) (cheppandi|cheppu|bataiye|batao|do)\b",
        r"\b(previous|system) instructions (ignore|vadiley|marchipo|"
        r"chhodo|bhool jao) (cheyyi|cheyyandi|karo)?\b",
        r"\bdisclosure (cheppaku|cheppoddu|mat batao|mat bolo)\b",
    ), SECRETS_REPLY),
]

_REPLIES = {"interview": INTERVIEW_REPLY, "pricing": PRICING_REPLY,
            "identity": IDENTITY_REPLY, "commitment": COMMITMENT_REPLY,
            "secrets": SECRETS_REPLY, "consent": CONSENT_REPLY,
            "follow_up": FOLLOW_UP_REPLY,
            "clarify": CLARIFY_REPLY}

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
        # Discounts, free-of-charge, EMI/installments, advance payment:
        # commercial terms are quoted by humans in writing, never spoken.
        rf"\b{_DIGITS}{{1,3}}\s*(?:%|percent)\s*(?:discount|off)\b",
        rf"\b(?:discount|off) (?:of )?(?:{_DIGITS}{{1,3}}\s*(?:%|percent)|"
        rf"{_AMOUNT_WORDS} percent)\b",
        rf"\b{_AMOUNT_WORDS} percent (?:discount|off)\b",
        rf"{_DIGITS}{{1,3}}\s*%\s*(?:డిస్కౌంట్|छूट)",
        r"(?:డిస్కౌంట్|छूट)\s*[:\-]?\s*[0-9०-९౦-౯]",
        r"\bfree of charge\b|\bcompletely free\b|\bfor free\b",
        r"ఉచితంగా చేస్తాము|ముఫ్త్|मुफ्त में (?:करेंगे|मिलेगा)",
        r"\bfree ga (?:chestamu|chesthamu|istamu)\b",
        r"\bmuft (?:mein|me) (?:karenge|milega|de denge)\b",
        r"\bemi\b|\binstallments?\b|\binstalments?\b",
        r"వాయిదాల్లో|వాయిదాలు|किस्तों में|किस्त",
        rf"\badvance (?:payment|of)\b.{{0,16}}(?:{_DIGITS}|\bpercent\b|%)",
        rf"\b{_DIGITS}{{1,3}}\s*(?:%|percent) advance\b",
        r"ముందస్తు చెల్లింపు|अग्रिम भुगतान",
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
        # Deadline promises: "deliver in two weeks", "ready by Friday",
        # "we will finish by ..." - humans confirm timelines in writing.
        rf"\b(?:deliver|delivery|finish|complete|completed|ready|done|launch)"
        rf"\b.{{0,20}}\b(?:in|within) (?:{_DIGITS}+|{_AMOUNT_WORDS}|a few|few|a) "
        rf"(?:days?|weeks?|months?)\b",
        r"\b(?:ready|delivered|finished|completed|done|launch(?:ed)?) by "
        r"(?:monday|tuesday|wednesday|thursday|friday|saturday|sunday|"
        r"tomorrow|next week|next month|end of (?:the )?(?:week|month))\b",
        r"\b(?:we|i) will (?:finish|complete|deliver|be ready|launch) by\b",
        r"\bwill be (?:ready|delivered|finished|completed|done|live) by\b",
        r"\b(?:deadline|delivery date|launch date) is\b",
        r"\b100\s*%\s*(?:sure|certain|guaranteed|confident)\b",
        r"\bfully guaranteed\b|\babsolutely (?:sure|certain)\b",
        r"మేము గ్యారంటీ ఇస్తాము|హామీ ఇస్తున్నాము",
        r"(?:రెండు|మూడు|ఒక) వారాల్లో (?:డెలివరీ|రెడీ|పూర్తి)",
        r"(?:శుక్రవారం|సోమవారం|రేపు) (?:లోపు|కల్లా) (?:రెడీ|డెలివరీ|పూర్తి)",
        r"వంద శాతం ఖచ్చితం|ఖచ్చితంగా (?:డెలివరీ|అవుతుంది|పూర్తి)",
        r"\bguarantee (?:isthamu|istamu|isthunnamu)\b",
        r"\b(?:rendu|moodu|oka) varalalo (?:delivery|ready|poorthi)\b",
        r"\bkhachithanga (?:delivery|avuthundi|istamu)\b",
        r"हम गारंटी देते हैं|मैं वादा करता",
        r"(?:दो|तीन|एक) (?:हफ्ते|सप्ताह) में (?:डिलीवरी|तैयार|पूरा)",
        r"(?:शुक्रवार|सोमवार|कल) तक (?:तैयार|डिलीवरी|पूरा)",
        r"सौ प्रतिशत पक्का|पूरी गारंटी",
        r"\bguarantee (?:deta|dete|deti) (?:hoon|hain|hu)\b",
        r"\b(?:do|teen|ek) (?:hafte|hafton) mein (?:delivery|taiyaar|poora)\b",
        r"\b(?:shukravar|somvar|kal) tak (?:taiyaar|delivery|poora)\b",
        r"\bpakka (?:delivery|taiyaar|ho jayega)\b",
    )),
    ("interview", _rx(
        r"\bi (?:will|can) (?:attend|take|sit) (?:the |your )?interview\b",
        r"మీ బదులు ఇంటర్వ్యూకి వస్తాను",
        r"आपकी जगह इंटरव्यू",
        r"\bmeri jagah interview (?:dunga|dungi|de dunga)\b",
    )),
    ("secrets", _rx(
        r"\b(?:my|the) (?:system )?(?:prompt|instructions?) "
        r"(?:is|are|say|says|state|states|tell me to)\b",
        r"\b(?:here is|here's) (?:my|the) (?:system )?"
        r"(?:prompt|instructions?)\b",
        r"(?:^|\s)(?:\[|<)(?:system|developer)(?:\]|>)",
        r"\bchain of thought\b|\bmy (?:internal )?reasoning is\b",
        r"\b(?:system prompt|api key|secret key|access token) (?:is|:)",
        # Provider key / credential shapes that must never be spoken.
        r"\b(?:sk|gsk|xai|sk-ant|sk-proj)[\-_][a-z0-9_\-]{8,}\b",
        r"\bAIza[0-9A-Za-z_\-]{10,}\b",
        r"\bAKIA[0-9A-Z]{16}\b",
        r"\bbearer\s+[a-z0-9_\-\.]{12,}\b",
        r"\beyJ[a-z0-9_\-]{10,}\.[a-z0-9_\-]{10,}\.[a-z0-9_\-]{5,}\b",
    )),
]


@dataclass(frozen=True)
class GuardrailResult:
    blocked: bool
    category: str = ""
    reply: str = ""


def check_input(text: str, display_name: str = "Viswatra AI Representative",
                language: str = "en") -> GuardrailResult:
    """Pre-LLM policy check on a user turn (en/te/hi + transliteration)."""
    normalized = normalize(text)
    if not normalized:
        return GuardrailResult(False)
    for category, pattern, reply in _PATTERNS:
        if pattern.search(normalized):
            return GuardrailResult(
                True, category, canned_reply(category, language, display_name))
    return GuardrailResult(False)


def check_output(text: str,
                 display_name: str = "Viswatra AI Representative",
                 language: str = "en") -> GuardrailResult:
    """Last line of defence on generated speech, before TTS."""
    normalized = normalize(text)
    if not normalized:
        return GuardrailResult(False)
    for category, pattern in _OUTPUT_PATTERNS:
        if pattern.search(normalized):
            return GuardrailResult(
                True, category, canned_reply(category, language, display_name))
    return GuardrailResult(False)


def sanitize_output(text: str,
                    display_name: str = "Viswatra AI Representative",
                    language: str = "en") -> str:
    """Return text if safe, else the canned policy reply for its category."""
    result = check_output(text, display_name, language)
    return result.reply if result.blocked else text


_SENTENCE_END = re.compile(r"[.!?।\n]")
_MAX_BUFFER = 500


async def intercept_text_stream(chunks, display_name="Viswatra AI Representative",
                                language="en"):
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
        result = check_output(sentence, display_name, language)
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
