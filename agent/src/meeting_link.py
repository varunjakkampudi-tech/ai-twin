"""Meeting-link intake: paste a Meet/Zoom/Teams link -> platform + join plan.

Deterministic, offline, no credits. Never joins anything itself; produces the
plan a human operator (OBS rig) or a future native bot must follow, with
disclosure + consent gates first.
"""
from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from urllib.parse import (parse_qs, parse_qsl, urlencode, urlparse,
                          urlunparse)

DISPLAY_NAME = "AI Representative - disclosed AI"


@dataclass
class JoinPlan:
    platform: str
    meeting_id: str
    url: str
    valid: bool
    display_name: str = DISPLAY_NAME
    route: str = "obs_rig"  # obs_rig now; native_bot later (payment/consent gate)
    steps: list[str] = field(default_factory=list)
    consent_gates: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return asdict(self)


# Host allowlist + path shape per platform. Matching the hostname
# (never a substring of the URL) stops lookalike links such as
# https://evil.example/meet.google.com/abc-defg-hij or
# https://meet.google.com.evil.example/... being treated as a real
# meeting the operator is told to join (overnight audit).
_HOST_RULES = [
    ("google_meet", {"meet.google.com"},
     re.compile(r"^/([a-z]{3}-[a-z]{4}-[a-z]{3})/?$", re.I)),
    ("zoom", None,  # zoom.us or any *.zoom.us subdomain
     re.compile(r"^/(?:j|wc/join)/(\d{9,11})/?$")),
    ("teams", {"teams.microsoft.com"},
     re.compile(r"^/(?:l/meetup-join|meet)/([^/]+)/?$")),
    ("teams", {"teams.live.com"}, re.compile(r"^/meet/(\d+)/?$")),
]

_SENSITIVE_PARAMS = {"pwd", "passcode", "password", "token", "auth"}


def _redact_url(url: str) -> str:
    """Strip passcode/token query values from a returned join URL."""
    parsed = urlparse(url)
    if not parsed.query:
        return url
    pairs = [(k, "redacted" if k.lower() in _SENSITIVE_PARAMS else v)
             for k, v in parse_qsl(parsed.query, keep_blank_values=True)]
    return urlunparse(parsed._replace(query=urlencode(pairs)))


def parse_meeting_link(text: str) -> JoinPlan:
    raw = (text or "").strip()
    url_match = re.search(r"https?://[^\s<>\"']+", raw)
    url = url_match.group(0).rstrip(").,") if url_match else raw
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    if parsed.scheme == "https" and not parsed.username \
            and not parsed.password:
        for platform, hosts, path_rx in _HOST_RULES:
            host_ok = (host == "zoom.us" or host.endswith(".zoom.us")) \
                if hosts is None else host in hosts
            if not host_ok:
                continue
            m = path_rx.match(parsed.path or "")
            if m:
                return _plan(platform, m.group(1), url)
    return JoinPlan(
        platform="unknown", meeting_id="", url=_redact_url(url),
        valid=False,
        steps=[], consent_gates=_gates(),
        warnings=["Link not recognised as Google Meet, Zoom or Microsoft Teams. "
                  "Check the link; do not join unknown meeting links."],
    )


def _gates() -> list[str]:
    return [
        "Host/organiser consent to AI representative joining, recorded before join",
        "Display name shows disclosed AI; spoken disclosure in first 30 seconds",
        "Recording/notes consent from participants; stop capture on refusal",
        "No pricing, deadline or contract commitments - escalate to owner",
        "Human takeover available for the whole meeting",
    ]


def _plan(platform: str, meeting_id: str, url: str) -> JoinPlan:
    parsed = urlparse(url)
    qs = parse_qs(parsed.query)
    warnings: list[str] = []
    if platform == "zoom" and "pwd" not in qs:
        warnings.append("Zoom link has no passcode in URL; operator may need passcode from invite.")
    label = {"google_meet": "Google Meet", "zoom": "Zoom", "teams": "Microsoft Teams"}[platform]
    steps = [
        f"Open {label} link in operator Chrome profile (headphones on)",
        f"Join as '{DISPLAY_NAME}' with OBS Virtual Camera + VB-CABLE mic selected",
        "Confirm avatar video + agent greeting audible to a second participant view",
        "Speak disclosure, confirm recording/notes consent, then start agenda",
        "Keep takeover control open; end session + stop capture at meeting end",
    ]
    if platform == "teams":
        warnings.append("Teams may hold external bots in lobby; organiser must admit.")
    if platform == "google_meet":
        warnings.append("Meet host must admit guest joins; keep host in meeting.")
    return JoinPlan(platform=platform, meeting_id=meeting_id,
                    url=_redact_url(url),
                    valid=True, steps=steps, consent_gates=_gates(), warnings=warnings)
