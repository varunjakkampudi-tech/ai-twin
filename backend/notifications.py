"""Notification policy: what deserves a human's attention, and safe text.

In-app notifications are stored encrypted by the backend store. Email /
webhook delivery is opt-in via tenant config and fail-closed: no
configured verified sender or signed webhook secret means no send.
Notification text never contains secrets, pricing commitments, or
participant PII beyond a session id.
"""
from __future__ import annotations
import hashlib, hmac, json

TYPES = {
 "session_completed": ("Meeting completed", "Notes and requirements are ready to review."),
 "consent_revoked": ("Consent revoked", "The twin was stopped. Review the session before any follow-up."),
 "takeover_requested": ("Human takeover requested", "The twin is paused and waiting for you."),
 "emergency_stop": ("Emergency stop", "The twin was stopped immediately."),
 "cost_threshold": ("Usage threshold reached", "Review usage before the next meeting."),
 "follow_up_ready": ("Follow-up ready", "A draft follow-up is ready for your approval. Nothing was sent."),
 "provider_degraded": ("Provider degraded", "A voice or avatar provider is unhealthy; the twin will fail closed."),
}
def build(kind: str, session_id: str = "") -> dict:
    if kind not in TYPES: raise ValueError("unknown notification type")
    title, body = TYPES[kind]
    return {"type": kind, "title": title, "body": body, "session_id": session_id or None, "read": False}
def webhook_signature(secret: str, payload: dict) -> str:
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
    return "sha256=" + hmac.new(secret.encode(), raw, hashlib.sha256).hexdigest()
