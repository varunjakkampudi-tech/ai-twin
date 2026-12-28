"""Provider scaffold: registry + fail-closed health (audit loop).

No provider is called here. A provider is 'configured' only when its
env keys are present (names only, values never returned); health is
unknown until a live smoke runs — never faked as ok.
"""
from __future__ import annotations

import os

PROVIDERS = {
    "deepgram": ("DEEPGRAM_API_KEY",),
    "cartesia": ("CARTESIA_API_KEY",),
    "simli": ("SIMLI_API_KEY",),
    "livekit": ("LIVEKIT_URL", "LIVEKIT_API_KEY", "LIVEKIT_API_SECRET"),
    "groq": ("GROQ_API_KEY",),
    "openrouter": ("OPENROUTER_API_KEY",),
    "resend": ("RESEND_API_KEY", "RESEND_FROM_EMAIL"),
    "razorpay": ("RAZORPAY_KEY_ID", "RAZORPAY_KEY_SECRET"),
}


def provider_status(env=None) -> dict:
    env = os.environ if env is None else env
    out = {}
    for name, keys in PROVIDERS.items():
        configured = all((env.get(k) or "").strip() for k in keys)
        out[name] = {"configured": configured,
                     "health": "unknown" if configured else "not_configured",
                     "required_env": list(keys)}
    return out
