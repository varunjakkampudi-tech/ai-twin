"""Backend sync client (audit #3): stdlib-only, fail-open, no secrets.

Optional integration: when BACKEND_URL, BACKEND_API_TOKEN and
BACKEND_SESSION_ID are all configured (see src/config.py), the agent
reports session events and meeting notes to the backend:

  POST {BACKEND_URL}/v1/sessions/{BACKEND_SESSION_ID}/events
       {"type": <event>, "payload": {...}}
  POST {BACKEND_URL}/v1/notes
       {"title": ..., "body": ..., "session_id": ...}

This matches backend/app.py exactly, including the
"disclosure_playback_confirmed" event type that flips the backend
session to disclosure-given/active. BACKEND_URL is the backend
origin (https://host) or its /v1 base (https://host/v1); the /v1
prefix is added when missing. It is never a full session URL. The token travels only in the Authorization header and
is never logged; log lines carry the event name and failure class /
HTTP status only, never the URL, payload or token.

Every method returns True/False and never raises: a backend outage
must not break a live meeting, disclosure confirmation or session
cleanup. Timeout is 3 seconds per request.
"""
from __future__ import annotations

import json
import logging
import os
import urllib.error
import urllib.parse
import urllib.request

log = logging.getLogger("ai-twin-agent")

DEFAULT_TIMEOUT_S = 3.0
# Backend note body cap is 20,000 chars; chunk longer notes into
# ordered parts instead of one oversized POST the backend rejects
# (which silently lost long-meeting notes).
NOTE_CHUNK_CHARS = 19_000
_MAX_RESPONSE_BYTES = 65_536


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Never follow redirects: the Authorization header must not be
    forwarded to a redirected host. A 3xx is a sync failure."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _default_opener(request, timeout=None):
    opener = urllib.request.build_opener(_NoRedirect)
    return opener.open(request, timeout=timeout)


class BackendSyncClient:
    """POST session events/notes to the backend; never raises."""

    def __init__(self, base_url="", api_token="", session_id="",
                 timeout=DEFAULT_TIMEOUT_S, opener=None):
        self.base_url = (base_url or "").strip().rstrip("/")
        if self.base_url and not self.base_url.endswith("/v1"):
            self.base_url += "/v1"
        self._api_token = (api_token or "").strip()
        self.session_id = (session_id or "").strip()
        try:
            timeout = float(timeout)
        except (TypeError, ValueError):
            timeout = DEFAULT_TIMEOUT_S
        self.timeout = timeout if timeout > 0 else DEFAULT_TIMEOUT_S
        # opener(request, timeout=...) -> response; injectable for
        # offline tests. Defaults to urllib.request.urlopen.
        self._opener = opener or _default_opener

    # -- construction ---------------------------------------------------
    @classmethod
    def from_config(cls, config, opener=None) -> "BackendSyncClient":
        return cls(
            base_url=getattr(config, "backend_url", ""),
            api_token=getattr(config, "backend_api_token", ""),
            session_id=getattr(config, "backend_session_id", ""),
            opener=opener,
        )

    @classmethod
    def from_env(cls, env=None, opener=None) -> "BackendSyncClient":
        env = os.environ if env is None else env
        return cls(
            base_url=env.get("BACKEND_URL", ""),
            api_token=env.get("BACKEND_API_TOKEN", ""),
            session_id=env.get("BACKEND_SESSION_ID", ""),
            opener=opener,
        )

    @property
    def configured(self) -> bool:
        """All three settings present; partial config syncs nothing."""
        return bool(self.base_url and self._api_token and self.session_id)

    @property
    def partially_configured(self) -> bool:
        return bool(self.base_url or self._api_token or self.session_id) \
            and not self.configured

    def __repr__(self):  # never include the token
        return (f"BackendSyncClient(configured={self.configured}, "
                f"session_id={self.session_id!r})")

    # -- API --------------------------------------------------------------
    def post_event(self, event_type: str, payload=None) -> bool:
        body = {"type": str(event_type),
                "payload": dict(payload) if payload else {}}
        return self._post(
            f"sessions/{urllib.parse.quote(self.session_id, safe='')}"
            "/events", body, str(event_type))

    def post_note(self, note, title=None) -> bool:
        """POST /v1/notes; ``note`` may be text or a notes dict."""
        if isinstance(note, dict) and "body" in note:
            body_text = str(note.get("body") or "")
            title = title or note.get("title")
        elif isinstance(note, str):
            body_text = note
        else:
            body_text = json.dumps(note, indent=2, default=str,
                                   ensure_ascii=False)
        base_title = str(title or
                         f"Session notes {self.session_id}")[:180]
        chunks = [body_text[i:i + NOTE_CHUNK_CHARS]
                  for i in range(0, len(body_text), NOTE_CHUNK_CHARS)] \
            or [""]
        ok = True
        for index, chunk in enumerate(chunks, 1):
            part_title = base_title if len(chunks) == 1 else \
                f"{base_title} (part {index}/{len(chunks)})"
            body = {"title": part_title[:200], "body": chunk,
                    "session_id": self.session_id}
            ok = self._post("notes", body, "note") and ok
        return ok

    def disclosure_confirmed(self, payload=None) -> bool:
        # Exact backend event type: flips disclosure_given + active.
        return self.post_event("disclosure_playback_confirmed", payload)

    # -- transport --------------------------------------------------------
    def _post(self, resource: str, body: dict, label: str) -> bool:
        if not self.configured:
            return False
        try:
            data = json.dumps(body, default=str).encode("utf-8")
            url = f"{self.base_url}/{resource}"
            request = urllib.request.Request(
                url, data=data, method="POST",
                headers={
                    "Authorization": f"Bearer {self._api_token}",
                    "Content-Type": "application/json",
                    "Accept": "application/json",
                })
            response = self._opener(request, timeout=self.timeout)
            status = self._response_status(response)
        except urllib.error.HTTPError as exc:
            # Status only: the response body/URL may echo secrets.
            log.warning("Backend sync %s failed: HTTP %s",
                        label, exc.code)
            return False
        except Exception as exc:  # never raise into the meeting
            log.warning("Backend sync %s failed: %s",
                        label, type(exc).__name__)
            return False
        if status is not None and not 200 <= status < 300:
            log.warning("Backend sync %s failed: HTTP %s", label, status)
            return False
        return True

    @staticmethod
    def _response_status(response):
        """Best-effort status read + close; supports fake openers."""
        status = getattr(response, "status", None)
        if status is None:
            getcode = getattr(response, "getcode", None)
            if callable(getcode):
                try:
                    status = getcode()
                except Exception:
                    status = None
        try:
            read = getattr(response, "read", None)
            if callable(read):
                try:
                    read(_MAX_RESPONSE_BYTES)
                except TypeError:
                    read()
        except Exception:
            pass
        try:
            close = getattr(response, "close", None)
            if callable(close):
                close()
        except Exception:
            pass
        return status
