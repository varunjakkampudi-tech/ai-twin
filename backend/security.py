"""RBAC, security headers and agent-credential primitives (audit 2026-12-28).

Roles (highest first): ``owner`` > ``admin`` > ``operator`` > ``member``.
The legacy ``tokens`` map (token -> owner_id) yields ``owner`` principals;
``principals`` config yields explicit roles. The agent is NOT an RBAC
role: it is a separate service credential (its own bearer token, or an
HMAC signature) scoped to one owner, and it is the only credential that
may confirm disclosure playback or acknowledge a consent revocation.
Owner/admin/operator/member credentials are always rejected for those.
"""
from __future__ import annotations

import hashlib
import hmac
import time
from dataclasses import dataclass

ROLES = ("owner", "admin", "operator", "member")
ROLE_RANK = {"member": 1, "operator": 2, "admin": 3, "owner": 4}
AGENT_ROLE = "agent"

# Applied to every HTTP response (see app.make_handler). HSTS is ignored
# by browsers over plain HTTP, so it is safe to always send; it takes
# effect once TLS is terminated in front, as the README requires.
SECURITY_HEADERS = {
    "Cache-Control": "no-store",
    "Content-Security-Policy": "default-src 'none'",
    "Cross-Origin-Opener-Policy": "same-origin",
    "Cross-Origin-Resource-Policy": "same-origin",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=(), "
                          "payment=(), usb=()",
    "Referrer-Policy": "no-referrer",
    "Strict-Transport-Security": "max-age=31536000; includeSubDomains",
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "X-Permitted-Cross-Domain-Policies": "none",
}

AGENT_SIGNATURE_HEADER = "x-agent-signature"
AGENT_TIMESTAMP_HEADER = "x-agent-timestamp"
# Signed agent requests are only accepted inside this window (replay bound).
AGENT_SIGNATURE_WINDOW_SECONDS = 300


@dataclass(frozen=True)
class Principal:
    """An authenticated caller: an owner scope plus a role.

    ``role == "agent"`` marks the separate agent service credential;
    it never satisfies an RBAC ``require_role`` check.
    """
    owner: str
    role: str = "owner"

    @property
    def is_agent(self) -> bool:
        return self.role == AGENT_ROLE

    def has_role(self, minimum: str) -> bool:
        if self.is_agent or minimum not in ROLE_RANK:
            return False
        return ROLE_RANK.get(self.role, 0) >= ROLE_RANK[minimum]


def required_role(method: str, parts: list) -> str | None:
    """Minimum RBAC role for a route, or None if not an RBAC route.

    Agent-allowed routes are decided separately in app._route; this is
    the human-role floor. Unknown routes return None (404 handling).
    """
    if parts[:1] != ["v1"] or len(parts) < 2:
        return None
    resource = parts[1]
    if resource in ("metrics", "audit", "export") and len(parts) == 2:
        return "admin"  # P1: metrics (and audit/export) are admin-only
    if resource == "retention" and parts[2:] == ["cleanup"]:
        return "admin"
    if resource == "openapi.json" and len(parts) == 2:
        return "member"
    if resource == "sessions":
        if len(parts) == 2:
            return "operator" if method == "POST" else "member"
        if len(parts) == 3:
            return "admin" if method == "DELETE" else "member"
        if len(parts) == 4 and parts[3] == "transition":
            return "operator"
        if len(parts) == 4 and parts[3] == "events":
            return "operator" if method == "POST" else "member"
        return None
    if resource == "consents":
        if method == "POST" and len(parts) == 2:
            return "operator"
        if method == "DELETE" and len(parts) == 3:
            return "operator"
        return "member"
    if resource in ("notes", "knowledge"):
        if method == "DELETE" and len(parts) == 3:
            return "operator"
        return "member"
    if resource in ("memory", "brief", "prebrief", "meeting-link"):
        return "member"
    return None


def agent_can(method: str, parts: list) -> bool:
    """Routes the agent service credential may use at all.

    Posting session events (disclosure confirmation, revocation ack,
    lifecycle notes), posting meeting notes, and reading the session /
    its events (to observe a consent-revocation event). Everything
    else — consents, sessions creation, metrics, export, deletes — is
    denied even though the agent is scoped to the same owner.
    """
    if parts[:1] != ["v1"] or len(parts) < 2:
        return False
    if parts[1] == "sessions" and len(parts) == 3 and method == "GET":
        return True
    if parts[1] == "sessions" and len(parts) == 4 \
            and parts[3] == "events" and method in ("GET", "POST"):
        return True
    if parts[1] == "notes" and len(parts) == 2 and method == "POST":
        return True
    return False


def sign_agent_request(secret: str, *, method: str, path: str,
                       timestamp: int, body: bytes) -> str:
    """HMAC-SHA256 signature for an agent request (hex, ``sha256=`` form).

    Canonical string: ``METHOD\\nPATH\\nTIMESTAMP\\nSHA256_HEX(body)``.
    The agent stream should use this exact construction; the backend
    verifies it in :func:`verify_agent_signature`.
    """
    body_digest = hashlib.sha256(body or b"").hexdigest()
    canonical = f"{method.upper()}\n{path}\n{int(timestamp)}\n{body_digest}"
    mac = hmac.new(str(secret).encode("utf-8"),
                   canonical.encode("utf-8"), hashlib.sha256)
    return "sha256=" + mac.hexdigest()


def verify_agent_signature(secrets: dict, headers: dict, *, method: str,
                           path: str, body: bytes,
                           now: float | None = None) -> str | None:
    """Return the owner whose agent secret signed this request, else None.

    ``secrets`` maps owner_id -> signing secret. Every configured secret
    is checked with ``compare_digest`` and there is no early exit, so
    timing does not reveal which owner matched. A stale/future
    timestamp (outside the replay window) never verifies.
    """
    def _get(name):
        value = headers.get(name) or headers.get(name.title()) or ""
        return value.decode("latin-1") if isinstance(value, bytes) else value

    signature = _get(AGENT_SIGNATURE_HEADER).strip()
    raw_ts = _get(AGENT_TIMESTAMP_HEADER).strip()
    if not signature or not raw_ts or not secrets:
        return None
    try:
        timestamp = int(raw_ts)
    except ValueError:
        return None
    current = time.time() if now is None else now
    if abs(current - timestamp) > AGENT_SIGNATURE_WINDOW_SECONDS:
        return None
    presented = signature.encode("utf-8", "surrogatepass")
    owner = None
    for candidate_owner, secret in secrets.items():
        expected = sign_agent_request(
            secret, method=method, path=path, timestamp=timestamp,
            body=body).encode("utf-8")
        if hmac.compare_digest(presented, expected):
            owner = candidate_owner  # no early exit (see docstring)
    return owner
