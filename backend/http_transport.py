"""HTTP framing, redacted logging, route templates and request transport."""
from __future__ import annotations

import contextlib
import gzip
import json
import re
import sys
import time
from http.server import BaseHTTPRequestHandler
from urllib.parse import urlparse
from typing import TYPE_CHECKING

try:
    from .security import SECURITY_HEADERS
    from .store import _iso, _utcnow
except ImportError:  # direct module execution
    from security import SECURITY_HEADERS
    from store import _iso, _utcnow

if TYPE_CHECKING:
    from .app import BackendApp

MAX_BODY_BYTES = 64 * 1024
SOCKET_TIMEOUT_SECONDS = 10

def route_template(raw_path: str) -> str:
    """Map a request path to a bounded, id-free route template.

    Used for metrics keys and log lines so record ids, query strings and
    attacker-chosen path segments can never leak into either (and cannot
    blow up metric cardinality).
    """
    path = urlparse(raw_path or "").path.rstrip("/") or "/"
    parts = [p for p in path.split("/") if p]
    if parts == ["health"]:
        return "/health"
    if len(parts) >= 2 and parts[0] == "v1":
        resource = parts[1]
        if resource == "sessions":
            if len(parts) == 2:
                return "/v1/sessions"
            if len(parts) == 3:
                return "/v1/sessions/{id}"
            if len(parts) == 4 and parts[3] in (
                    "events", "transition", "control", "consent-status",
                    "consent-check", "participant-consent"):
                return f"/v1/sessions/{{id}}/{parts[3]}"
            if len(parts) == 5 and parts[3] == "participant-consent" \
                    and parts[4] == "revoke":
                return "/v1/sessions/{id}/participant-consent/revoke"
        elif resource in ("notes", "knowledge", "consents"):
            if len(parts) == 2:
                return f"/v1/{resource}"
            if len(parts) == 3:
                return f"/v1/{resource}/{{id}}"
            if resource == "consents" and len(parts) == 4 \
                    and parts[3] in ("revoke", "revocation"):
                return f"/v1/consents/{{id}}/{parts[3]}"
            if resource == "consents" and len(parts) == 5 \
                    and parts[3:] == ["revocation", "verify"]:
                return "/v1/consents/{id}/revocation/verify"
        elif resource in ("operator-tokens", "agent-tokens"):
            if len(parts) == 2:
                return f"/v1/{resource}"
            if len(parts) == 3:
                return f"/v1/{resource}/{{id}}"
            if len(parts) == 4 and parts[3] == "revoke":
                return f"/v1/{resource}/{{id}}/revoke"
        elif resource == "tenant":
            if parts[2:] == ["config"]:
                return "/v1/tenant/config"
            if parts[2:] == ["cost-ledger"]:
                return "/v1/tenant/cost-ledger"
            if parts[2:] == ["cost-ledger", "summary"]:
                return "/v1/tenant/cost-ledger/summary"
        elif resource == "tenant-config" and len(parts) == 2:
            return "/v1/tenant-config"
        elif resource == "cost-ledger":
            if len(parts) == 2:
                return "/v1/cost-ledger"
            if parts[2:] == ["summary"]:
                return "/v1/cost-ledger/summary"
        elif resource == "notifications":
            if len(parts) == 2: return "/v1/notifications"
            if len(parts) == 4 and parts[3] == "read": return "/v1/notifications/{id}/read"
            if parts[2:] == ["read-all"]: return "/v1/notifications/read-all"
        elif resource in ("export", "metrics", "audit", "openapi.json",
                          "brief", "prebrief",
                          "meeting-link") and len(parts) == 2:
            return f"/v1/{resource}"
        elif resource == "memory" and parts[2:] == ["search"]:
            return "/v1/memory/search"
        elif resource == "retention" and parts[2:] == ["cleanup"]:
            return "/v1/retention/cleanup"
        elif resource == "saas":
            rest = [x if x in ("auth", "otp", "verify", "logout", "plans",
                    "workspaces", "invites", "accept", "privacy", "export",
                    "account", "billing", "webhook", "members", "config",
                    "dispatch", "usage", "checkout", "analytics", "admin",
                    "overview", "metrics", "errors", "lookup", "orders",
                    "invoice", "tickets", "logs", "support", "events",
                    "consent", "cookies", "announcements",
                    "flags", "users", "system", "alerts", "audit",
                    "suspend", "restore", "revoke-sessions", "reconciliation", "retention-purge", "refunds", "bookings", "feedback", "outbox", "retry") else "{id}" for x in parts[2:]]
            return "/v1/saas" + ("/" + "/".join(rest) if rest else "")
    return "unmatched"


def format_structured_log(event: str, *, method: str | None = None,
                          path: str | None = None,
                          status: int | None = None,
                          duration_ms: float | None = None) -> str:
    """One redacted JSON log line.

    Allowlist by construction: the only fields that can appear are the
    timestamp, event name, HTTP method, route *template* (never the raw
    path/query), status and duration. Headers, bodies and tokens have no
    parameter to arrive through, so they cannot be logged by accident.
    """
    record = {"ts": _iso(_utcnow()), "event": str(event)[:64]}
    if method:
        record["method"] = re.sub(r"[^A-Z]", "", str(method).upper())[:16]
    if path:
        record["route"] = route_template(path)
    if status is not None:
        record["status"] = int(status)
    if duration_ms is not None:
        record["duration_ms"] = round(float(duration_ms), 3)
    return json.dumps(record, separators=(",", ":"))


def log_structured(event: str, *, stream=None, **fields) -> None:
    """Write :func:`format_structured_log` output (stderr by default)."""
    target = sys.stderr if stream is None else stream
    # Logging must never break request handling; suppress is the
    # explicit, reviewed form of that rule here (there is no second
    # logger to report a logging failure to).
    with contextlib.suppress(Exception):
        target.write(format_structured_log(event, **fields) + "\n")


def validate_framing(headers) -> tuple:
    """Validate request framing BEFORE any body byte is read.

    Returns ``(length, error_status, error_message)``; exactly one of
    ``length`` / ``error_status`` is set. Chunked (or any other
    ``Transfer-Encoding``) is rejected 411 — this server only speaks
    ``Content-Length`` framing. Invalid or negative lengths are 400 and
    lengths over the body cap are 413, all without touching the body.
    """
    transfer_encoding = headers.get("Transfer-Encoding")
    if transfer_encoding is not None and transfer_encoding.strip():
        return None, 411, "chunked transfer encoding is not supported; " \
                          "send Content-Length"
    values = headers.get_all("Content-Length") \
        if hasattr(headers, "get_all") else None
    if values is None:
        single = headers.get("Content-Length")
        values = [] if single is None else [single]
    if len(values) > 1:
        return None, 400, "multiple Content-Length headers"
    if not values:
        return 0, None, None
    raw = str(values[0]).strip()
    if not re.fullmatch(r"[0-9]+", raw):  # negative, float, junk, "+5"
        return None, 400, "invalid Content-Length"
    length = int(raw)
    if length > MAX_BODY_BYTES:
        return None, 413, "request body too large"
    return length, None, None


def make_handler(app: BackendApp):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        # Do not advertise Python/http.server versions in Server header.
        server_version = "ai-twin-backend"
        sys_version = ""
        # StreamRequestHandler applies this to the connection socket, so
        # a stalled/slow-loris client is dropped instead of holding a
        # thread forever.
        timeout = SOCKET_TIMEOUT_SECONDS

        def handle(self):
            try:
                super().handle()
            except (TimeoutError, ConnectionError, BrokenPipeError):
                self.close_connection = True  # stalled/gone client: quiet

        def _send_json(self, status: int, payload: dict | None,
                       close: bool = False, extra_headers: dict | None = None):
            data = b"" if payload is None \
                else json.dumps(payload, separators=(",", ":")).encode("utf-8")
            encoding = None
            if len(data) >= 1024 and "gzip" in (self.headers.get("Accept-Encoding") or ""):
                data = gzip.compress(data, compresslevel=6); encoding = "gzip"
            self.send_response(status)
            if payload is not None:
                self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            if encoding:
                self.send_header("Content-Encoding", encoding)
                self.send_header("Vary", "Accept-Encoding, Origin")
            for name, value in SECURITY_HEADERS.items():
                self.send_header(name, value)
            # CORS on every response (incl. errors) so an allowlisted
            # studio origin can read them; extra_headers (preflight
            # result) wins over the computed set.
            cors = app.cors_headers(self.headers.get("Origin"))
            if extra_headers:
                cors = {**cors, **extra_headers}
                if "Access-Control-Allow-Origin" not in extra_headers:
                    cors.pop("Access-Control-Allow-Origin", None)
                    cors.pop("Access-Control-Allow-Headers", None)
                    cors.pop("Access-Control-Allow-Methods", None)
                    cors.pop("Access-Control-Max-Age", None)
            for name, value in cors.items():
                self.send_header(name, value)
            if close:
                # Body was not (fully) read: the connection cannot be
                # reused, or leftover bytes would parse as a request.
                self.send_header("Connection", "close")
                self.close_connection = True
            self.end_headers()
            if data:
                self.wfile.write(data)

        def _reject_framing(self, method: str, status: int, message: str):
            app.record_metric(method, self.path, status)
            log_structured("http_request", method=method, path=route_template(self.path),
                           status=status)
            self._send_json(status, {"error": message}, close=True)

        def handle_expect_100(self):
            # Validate framing before inviting the body: an oversized or
            # chunked request is refused here, never read.
            _length, error_status, message = validate_framing(self.headers)
            if error_status is not None:
                self._reject_framing(self.command, error_status, message)
                return False
            return super().handle_expect_100()

        def _dispatch(self, method: str):
            started = time.monotonic()
            length, error_status, message = validate_framing(self.headers)
            if error_status is not None:
                self._reject_framing(method, error_status, message)
                return
            if method == "OPTIONS":
                headers = {k.lower(): v for k, v in self.headers.items()}
                preflight = app.cors_preflight(headers)
                if preflight is not None:
                    if length > 0:  # discard; keep connection reusable
                        self.rfile.read(length)
                    status, cors = preflight
                    app.record_metric(method, self.path, status)
                    log_structured(
                        "http_request", method=method, path=route_template(self.path),
                        status=status,
                        duration_ms=(time.monotonic() - started) * 1000)
                    if status == 204:
                        self._send_json(status, None, extra_headers=cors)
                    else:
                        self._send_json(
                            status,
                            {"error": "origin, method or headers not "
                                      "allowed by CORS policy"},
                            extra_headers=cors)
                    return
            body = self.rfile.read(length) if length > 0 else b""
            if len(body) < length:  # client went away mid-body
                self._reject_framing(method, 400, "incomplete request body")
                return
            headers = {k.lower(): v for k, v in self.headers.items()}
            headers.pop("x-remote-addr", None)
            headers["x-remote-addr"] = str(self.client_address[0]) if self.client_address else "anon"
            status, payload = app.handle(method, self.path, headers, body)
            log_structured("http_request", method=method, path=route_template(self.path),
                           status=status,
                           duration_ms=(time.monotonic() - started) * 1000)
            self._send_json(status, payload)

        def do_GET(self):
            self._dispatch("GET")

        def do_POST(self):
            self._dispatch("POST")

        def do_DELETE(self):
            self._dispatch("DELETE")

        def do_PUT(self):
            self._dispatch("PUT")

        def do_PATCH(self):
            self._dispatch("PATCH")

        def do_OPTIONS(self):
            self._dispatch("OPTIONS")

        def log_message(self, fmt, *args):
            pass  # structured log above replaces it; never log raw paths

    return Handler


