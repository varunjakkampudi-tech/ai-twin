"""Live-gate preparation harnesses (stdlib only, fail-closed, honest).

Everything here prepares/measures gates WITHOUT faking a pass:
- Provider status reports key PRESENCE booleans only, never values.
- Interruption / AV-sync verdicts are NOT_MEASURED below minimum samples.
- Telugu/Hindi STT fixtures score a transcript; no transcript = NOT_MEASURED.
- OBS checklist + disclosure tile are generated/validated in code; the
  physical rig run itself remains an operator step.
"""
from __future__ import annotations

import html
import math
import re
import statistics

# provider -> (required env vars, where the owner gets each value)
PROVIDERS = {
    "livekit": (
        ("LIVEKIT_URL", "LIVEKIT_API_KEY", "LIVEKIT_API_SECRET"),
        "LiveKit Cloud dashboard -> project ai-twin -> Settings -> API Keys: "
        "copy Project URL, API Key and API Secret into agent/.env only.",
    ),
    "simli": (
        ("SIMLI_API_KEY", "SIMLI_FACE_ID"),
        "Simli dashboard -> API keys: copy the key into SIMLI_API_KEY; "
        "Avatars -> pick a stock/template avatar -> copy its Face ID into "
        "SIMLI_FACE_ID. No photo/video upload, no payment.",
    ),
    "deepgram": (
        ("DEEPGRAM_API_KEY",),
        "Deepgram console -> project -> API Keys -> create key (Member role); "
        "paste into DEEPGRAM_API_KEY. Do not add a card ($200 credit).",
    ),
    "cartesia": (
        ("CARTESIA_API_KEY", "CARTESIA_VOICE_ID"),
        "Cartesia dashboard -> API Keys -> create key into CARTESIA_API_KEY; "
        "CARTESIA_VOICE_ID is already prefilled (Krishna) - keep it.",
    ),
    "llm": (
        ("LLM_API_KEY",),
        "Paste an existing OpenAI/OpenRouter key into LLM_API_KEY "
        "(+ LLM_BASE_URL=https://openrouter.ai/api/v1 for OpenRouter).",
    ),
    "notes": (
        ("NOTES_ENCRYPTION_KEY",),
        "Generate locally, never share: python3 -c \"import os,base64;"
        "print(base64.b64encode(os.urandom(32)).decode())\" and paste the "
        "output only into NOTES_ENCRYPTION_KEY in agent/.env.",
    ),
}


def provider_status(env) -> dict:
    """{provider: {present: {VAR: bool}, missing: [...], ready: bool, how}}.

    Booleans only - a value can never leak through this structure.
    """
    out = {}
    for name, (vars_, how) in PROVIDERS.items():
        present = {v: bool((env.get(v) or "").strip()) for v in vars_}
        missing = [v for v, ok in present.items() if not ok]
        out[name] = {"present": present, "missing": missing,
                     "ready": not missing, "how": how}
    return out


def missing_key_message(provider: str, missing) -> str:
    how = PROVIDERS[provider][1]
    return (f"{provider}: NOT_MEASURED - missing {', '.join(missing)} in "
            f"agent/.env (fail-closed, no network call made). {how} "
            "Never paste keys in chat.")


def _samples(values, what):
    vals = []
    for v in values or []:
        if isinstance(v, bool) or not isinstance(v, (int, float)) \
                or not math.isfinite(v) or v < 0:
            raise ValueError(f"{what} samples must be finite non-negative numbers")
        vals.append(float(v))
    return vals


def _p95(sorted_vals):
    if len(sorted_vals) == 1:
        return sorted_vals[0]
    rank = 0.95 * (len(sorted_vals) - 1)
    lo, hi = int(rank), min(int(rank) + 1, len(sorted_vals) - 1)
    return sorted_vals[lo] + (sorted_vals[hi] - sorted_vals[lo]) * (rank - lo)


def interruption_verdict(stop_ms_samples, min_samples=10, max_ms=300) -> dict:
    """Barge-in gate: avatar speech must stop <=300 ms, >=10 trials."""
    vals = sorted(_samples(stop_ms_samples, "interruption"))
    if len(vals) < min_samples:
        return {"gate": "interruption_stop_le_300ms", "status": "NOT_MEASURED",
                "samples": len(vals), "needed": min_samples,
                "reason": "barge in mid-answer and time speech-stop per trial"}
    median, p95 = statistics.median(vals), _p95(vals)
    return {"gate": "interruption_stop_le_300ms",
            "status": "PASS" if p95 <= max_ms else "FAIL",
            "samples": len(vals), "median_ms": round(median, 1),
            "p95_ms": round(p95, 1), "max_ms": vals[-1], "threshold_ms": max_ms}


def av_sync_verdict(offset_ms_samples, min_samples=20, max_ms=100) -> dict:
    """Lip-sync gate: |audio-video offset| p95 <=100 ms over a 2-min record."""
    raw = _samples([abs(v) if isinstance(v, (int, float)) and not isinstance(v, bool)
                    else v for v in (offset_ms_samples or [])], "av-sync")
    vals = sorted(raw)
    if len(vals) < min_samples:
        return {"gate": "av_sync_offset_le_100ms", "status": "NOT_MEASURED",
                "samples": len(vals), "needed": min_samples,
                "reason": "record 2 min, sample lip/audio offset per phrase"}
    median, p95 = statistics.median(vals), _p95(vals)
    return {"gate": "av_sync_offset_le_100ms",
            "status": "PASS" if p95 <= max_ms else "FAIL",
            "samples": len(vals), "median_abs_ms": round(median, 1),
            "p95_abs_ms": round(p95, 1), "threshold_ms": max_ms}


# STT fixtures: speak each line live; score the returned transcript.
# expected = tokens that must survive (names/places are the hard part).
STT_FIXTURES = (
    {"id": "en-1", "lang": "en",
     "say": "We need a website for our shop in Tanuku.",
     "expected": ("website", "shop", "tanuku")},
    {"id": "en-2", "lang": "en",
     "say": "Please share the details on WhatsApp after this call.",
     "expected": ("whatsapp", "call")},
    {"id": "te-1", "lang": "te",
     "say": "నమస్కారం, మాకు భీమవరంలో ఒక వెబ్‌సైట్ కావాలి.",
     "transliteration": "Namaskaram, maku Bhimavaram lo oka website kavali.",
     "expected": ("భీమవరం", "వెబ్")},
    {"id": "te-2", "lang": "te",
     "say": "మీరు రేపు ఉదయం కాల్ చేయగలరా?",
     "transliteration": "Meeru repu udayam call cheyagalara?",
     "expected": ("రేపు", "కాల్")},
    {"id": "hi-1", "lang": "hi",
     "say": "नमस्ते, हमें अपनी दुकान के लिए वेबसाइट चाहिए।",
     "transliteration": "Namaste, hamein apni dukaan ke liye website chahiye.",
     "expected": ("दुकान", "वेबसाइट")},
    {"id": "mix-1", "lang": "te-en",
     "say": "Website lo online payment kuda undala?",
     "expected": ("website", "online", "payment")},
)


def score_transcript(fixture, transcript) -> dict:
    """Token-recall score; empty transcript is NOT_MEASURED, never 0% PASS."""
    text = (transcript or "").strip().lower()
    if not text:
        return {"fixture": fixture["id"], "status": "NOT_MEASURED",
                "reason": "no transcript supplied (live STT not run)"}
    hits = [t for t in fixture["expected"] if t.lower() in text]
    recall = len(hits) / len(fixture["expected"])
    return {"fixture": fixture["id"], "lang": fixture["lang"],
            "status": "PASS" if recall == 1.0 else "FAIL",
            "recall": round(recall, 2), "missing_tokens":
            [t for t in fixture["expected"] if t not in hits]}


OBS_CHECKLIST = (
    ("obs_virtual_camera", "OBS Studio installed, Virtual Camera enabled"),
    ("virtual_mic", "VB-CABLE (Windows) / BlackHole (macOS) installed"),
    ("disclosure_banner", "Disclosure banner burned into avatar tile, always visible"),
    ("display_name", "Meeting display name: 'Viswatra AI Representative - disclosed AI'"),
    ("camera_source", "Meeting camera = OBS Virtual Camera"),
    ("mic_source", "Meeting microphone = virtual cable output (no desktop-audio echo)"),
    ("invite_disclosure", "Disclosure stated in invite/chat before starting"),
    ("takeover", "Takeover tested: stop virtual cam, meeting continues human-only"),
    ("recording_consent", "Recording/notes consent confirmed for every participant"),
)


def obs_checklist_verdict(done: dict) -> dict:
    """done: {item_id: True/False}. Unanswered items = NOT_MEASURED."""
    items, unanswered, failed = [], [], []
    for item_id, label in OBS_CHECKLIST:
        state = (done or {}).get(item_id)
        status = "NOT_MEASURED" if state is None else ("PASS" if state else "FAIL")
        if state is None:
            unanswered.append(item_id)
        elif not state:
            failed.append(item_id)
        items.append({"id": item_id, "label": label, "status": status})
    overall = "FAIL" if failed else ("NOT_MEASURED" if unanswered else "PASS")
    return {"gate": "obs_virtual_cam_mic_rig", "status": overall,
            "items": items, "unanswered": unanswered, "failed": failed}


def disclosure_tile_html(display_name="Viswatra AI Representative") -> str:
    """Standalone OBS browser-source tile: name + permanent disclosure."""
    name = html.escape(display_name)
    return (
        "<!doctype html><html><head><meta charset='utf-8'>"
        f"<title>{name} - disclosed AI</title><style>"
        "body{margin:0;font-family:system-ui,sans-serif;background:#0b1220;color:#fff}"
        ".tile{display:flex;flex-direction:column;align-items:center;justify-content:center;"
        "height:100vh;gap:12px;text-align:center}"
        ".name{font-size:32px;font-weight:700}"
        ".badge{background:#c9a227;color:#111;font-weight:800;padding:8px 18px;"
        "border-radius:999px;letter-spacing:.04em}"
        "</style></head><body><div class='tile'>"
        f"<div class='name'>{name}</div>"
        "<div class='badge'>AI AVATAR — DISCLOSED · NOT A LIVE PERSON</div>"
        "</div></body></html>\n"
    )


def gate_table(latency_verdict=None, interruption=(), av_offsets=(),
               obs_done=None, provider_env=None) -> list:
    """One honest table: measured PASS/FAIL vs NOT_MEASURED, nothing faked."""
    rows = []
    lv = latency_verdict or {"status": "NOT_MEASURED", "reason": "no live turns"}
    rows.append({"gate": "median_le_1000ms_and_p95_le_1800ms",
                 "status": lv.get("status", "NOT_MEASURED"),
                 "detail": {k: lv.get(k) for k in
                            ("turns", "median_ms", "p95_ms", "reason") if lv.get(k) is not None}})
    rows.append(interruption_verdict(interruption))
    rows.append(av_sync_verdict(av_offsets))
    rows.append(obs_checklist_verdict(obs_done or {}))
    if provider_env is not None:
        for name, st in provider_status(provider_env).items():
            rows.append({"gate": f"provider_{name}_keys",
                         "status": "PASS" if st["ready"] else "NOT_MEASURED",
                         "missing": st["missing"]})
    return rows
