"""OpenAPI 3.1 spec for the backend bridge (audit 2026-12-28, P1).

Served authenticated at ``GET /v1/openapi.json`` and checked in as
``backend/openapi.json`` (a test asserts the file equals
:func:`build_openapi_spec`). ``x-required-role`` documents the RBAC
floor per operation (owner > admin > operator > member); the separate
agent credential is documented where it is required/allowed.
"""
from __future__ import annotations

import copy


def _op(summary, role, *, agent=None, responses=None, request=None):
    op = {"summary": summary, "x-required-role": role,
          "responses": responses or {"200": {"description": "OK"},
                                     "401": {"description": "Unauthorized"},
                                     "403": {"description": "Forbidden "
                                              "(role or credential)"}}}
    if agent:
        op["x-agent-credential"] = agent
    if request:
        op["requestBody"] = {"required": True, "content": {
            "application/json": {"schema": request}}}
    return op


_OBJ = {"type": "object"}
_ID = {"name": "id", "in": "path", "required": True,
       "schema": {"type": "string", "pattern": "^[0-9a-f]{32}$"}}

_SPEC = {
    "openapi": "3.1.0",
    "info": {
        "title": "AI Twin backend bridge",
        "version": "1.0.0",
        "description": "Authenticated, owner-scoped bridge. Disclosure "
                       "invariant: a session can never be active without "
                       "disclosure_given, and only the separate agent "
                       "credential can confirm disclosure playback. "
                       "Consent revocation terminates linked live "
                       "sessions and emits a consent_revoked event the "
                       "agent must acknowledge.",
    },
    "servers": [{"url": "/"}],
    "security": [{"bearerAuth": []}],
    "components": {"securitySchemes": {
        "bearerAuth": {"type": "http", "scheme": "bearer",
                       "description": "Owner/admin/operator/member token"},
        "agentBearerAuth": {"type": "http", "scheme": "bearer",
                            "description": "Separate agent service token "
                                           "(BACKEND_AGENT_TOKEN)"},
        "agentHmac": {"type": "apiKey", "in": "header",
                      "name": "X-Agent-Signature",
                      "description": "sha256=<HMAC> over "
                                     "METHOD\\nPATH\\nTIMESTAMP\\n"
                                     "SHA256(body); X-Agent-Timestamp "
                                     "within 300s"},
    }},
    "paths": {
        "/health": {"get": _op("Service health (unauthenticated)", "none",
                               responses={"200": {"description": "OK"}})},
        "/v1/openapi.json": {"get": _op("This OpenAPI spec", "member")},
        "/v1/sessions": {
            "post": _op("Create session (requires active meeting+notes "
                        "consent; disclosure starts unconfirmed)",
                        "operator", request=_OBJ,
                        responses={"201": {"description": "Created"},
                                   "403": {"description": "No active "
                                            "consent / role"}}),
            "get": _op("List sessions", "member"),
        },
        "/v1/sessions/{id}": {
            "parameters": [_ID],
            "get": _op("Get session", "member", agent="allowed"),
            "delete": _op("Delete session, cascading events/notes",
                          "admin"),
        },
        "/v1/sessions/{id}/transition": {
            "parameters": [_ID],
            "post": _op("Lifecycle transition; 'active' requires "
                        "disclosure_given (409 otherwise). Optional "
                        "expected_version for compare-and-swap.",
                        "operator", request=_OBJ),
        },
        "/v1/sessions/{id}/events": {
            "parameters": [_ID],
            "get": _op("List session events (incl. consent_revoked)",
                       "member", agent="allowed"),
            "post": _op("Post event. disclosure_playback_confirmed and "
                        "consent_revocation_ack/control_ack require the "
                        "agent credential and the exact pending "
                        "command_id; idempotency_key replays return "
                        "the original event.",
                        "operator", agent="required-for-disclosure/ack",
                        request=_OBJ,
                        responses={"201": {"description": "Recorded"},
                                   "403": {"description": "Wrong "
                                            "credential/role"}}),
        },
        "/v1/sessions/{id}/control": {
            "parameters": [_ID],
            "post": _op("Takeover/resume/emergency_stop (operator-only). "
                        "Returns a unique command_id; the agent must ack "
                        "with control_ack carrying that exact id. "
                        "takeover_ack_required is independent of "
                        "revocation_ack_required.",
                        "operator", request=_OBJ),
        },
        "/v1/sessions/{id}/consent-status": {
            "parameters": [_ID],
            "get": _op("Authoritative session consent state "
                       "(active/expired/revoked), read-only",
                       "member", agent="allowed"),
        },
        "/v1/sessions/{id}/consent-check": {
            "parameters": [_ID],
            "post": _op("Authoritative consent check with enforcement: "
                        "expired/revoked consent terminates a live "
                        "session and emits an ack-bound command event",
                        "operator", agent="allowed", request=_OBJ),
        },
        "/v1/sessions/{id}/participant-consent": {
            "parameters": [_ID],
            "post": _op("Participant grants consent for this session "
                        "(session-bound participant credential or "
                        "operator+ recording a verified grant)",
                        "operator", request=_OBJ,
                        responses={"201": {"description": "Granted"}}),
        },
        "/v1/sessions/{id}/participant-consent/revoke": {
            "parameters": [_ID],
            "post": _op("Participant revokes consent; terminates the "
                        "session, returns an HMAC-verifiable receipt",
                        "operator", request=_OBJ),
        },
        "/v1/consents": {
            "post": _op("Record consent grant", "operator", request=_OBJ,
                        responses={"201": {"description": "Created"}}),
            "get": _op("List consents", "member"),
        },
        "/v1/consents/{id}": {
            "parameters": [_ID],
            "get": _op("Get consent", "member"),
            "delete": _op("Revoke consent; terminates linked live "
                          "sessions (unless another active grant covers "
                          "the subject) and emits consent_revoked "
                          "events requiring agent ack", "operator"),
        },
        "/v1/consents/{id}/revoke": {
            "parameters": [_ID],
            "post": _op("Revoke consent (POST form of DELETE)",
                        "operator", request=_OBJ),
        },
        "/v1/consents/{id}/revocation": {
            "parameters": [_ID],
            "get": _op("Verifiable revocation receipt", "member"),
        },
        "/v1/consents/{id}/revocation/verify": {
            "parameters": [_ID],
            "post": _op("Verify a revocation receipt proof", "member",
                        request=_OBJ),
        },
        "/v1/operator-tokens": {
            "post": _op("Issue a scoped, expiring operator token "
                        "(plaintext once; hash-only store)",
                        "admin", request=_OBJ,
                        responses={"201": {"description": "Issued"}}),
            "get": _op("List issued operator tokens (no secrets)",
                       "admin"),
        },
        "/v1/operator-tokens/{id}": {
            "parameters": [_ID],
            "delete": _op("Revoke an issued operator token", "admin"),
        },
        "/v1/agent-tokens": {
            "post": _op("Issue a session/tenant-scoped, expiring agent "
                        "token (session_id required)",
                        "admin", request=_OBJ,
                        responses={"201": {"description": "Issued"}}),
            "get": _op("List issued agent tokens (no secrets)", "admin"),
        },
        "/v1/agent-tokens/{id}": {
            "parameters": [_ID],
            "delete": _op("Revoke an issued agent token", "admin"),
        },
        "/v1/tenant/config": {
            "get": _op("Per-tenant config", "member"),
            "put": _op("Update per-tenant config", "admin",
                       request=_OBJ),
            "post": _op("Update per-tenant config (CORS-friendly)",
                        "admin", request=_OBJ),
        },
        "/v1/cost-ledger": {
            "post": _op("Append a per-tenant cost ledger entry "
                        "(integer paise)", "operator", request=_OBJ,
                        responses={"201": {"description": "Recorded"}}),
            "get": _op("List cost ledger entries", "admin"),
        },
        "/v1/cost-ledger/summary": {
            "get": _op("Cost ledger totals by category + budget",
                       "admin"),
        },
        "/v1/notes": {
            "post": _op("Create note", "member", agent="allowed",
                        request=_OBJ,
                        responses={"201": {"description": "Created"}}),
            "get": _op("List notes", "member"),
        },
        "/v1/notes/{id}": {
            "parameters": [_ID],
            "get": _op("Get note", "member"),
            "delete": _op("Delete note", "operator"),
        },
        "/v1/knowledge": {
            "post": _op("Create knowledge entry", "member", request=_OBJ,
                        responses={"201": {"description": "Created"}}),
            "get": _op("List knowledge entries", "member"),
        },
        "/v1/knowledge/{id}": {
            "parameters": [_ID],
            "get": _op("Get knowledge entry", "member"),
            "delete": _op("Delete knowledge entry", "operator"),
        },
        "/v1/notifications": {"get": _op("List in-app notifications + unread count", "member")},
        "/v1/notifications/read-all": {"post": _op("Mark all notifications read", "member", request=_OBJ)},
        "/v1/notifications/{id}/read": {"parameters": [_ID], "post": _op("Mark one notification read", "member", request=_OBJ)},
        "/v1/notifications/{id}": {"parameters": [_ID], "delete": _op("Delete notification", "member")},
        "/v1/export": {"get": _op("Export all owner records", "admin")},
        "/v1/metrics": {"get": _op("Request metrics (admin-only)",
                                   "admin")},
        "/v1/audit": {"get": _op("Tamper-evident audit trail + chain "
                                 "verification (admin-only)", "admin")},
        "/v1/memory/search": {"post": _op("Search notes memory", "member",
                                          request=_OBJ)},
        "/v1/brief": {"post": _op("Client brief from transcript",
                                  "member", request=_OBJ)},
        "/v1/prebrief": {"post": _op("Calendar pre-brief", "member",
                                     request=_OBJ)},
        "/v1/meeting-link": {"post": _op("Parse meeting link", "member",
                                         request=_OBJ)},
        "/v1/retention/cleanup": {
            "post": _op("Delete records past retention", "admin",
                        request=_OBJ)},
    },
}


def build_openapi_spec() -> dict:
    """A fresh deep copy of the spec (callers may mutate safely)."""
    return copy.deepcopy(_SPEC)
