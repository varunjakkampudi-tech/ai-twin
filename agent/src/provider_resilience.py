"""Provider failure classification + reconnect retry (audit P0/P1).

Live providers (LLM/TTS/STT/avatar) fail in distinct ways and the
response differs per kind:

- ``quota``     402/429, insufficient credits/rate limit: retrying
                the same provider burns time/credits; fail over to
                the next provider (LLM FallbackAdapter) or fail fast.
- ``timeout``   attempt deadline / 408/504: fail over or reconnect.
- ``rejected``  400/401/403/404/422 (bad key/model/request): retrying
                the same provider cannot help; fail over / fail fast.
- ``transient`` connection reset, websocket close, 5xx: reconnect
                with backoff (fresh attempt), then fail over.

Classification is duck-typed (status_code/status/code attributes,
exception class name, message keywords) so it works across vendor
SDKs without importing them. Messages are only matched, never logged
here (they may contain request details).
"""
from __future__ import annotations

import asyncio
import logging
import secrets

log = logging.getLogger("ai-twin-agent")

QUOTA = "quota"
TIMEOUT = "timeout"
REJECTED = "rejected"
TRANSIENT = "transient"
UNKNOWN = "unknown"

_QUOTA_WORDS = ("insufficient_quota", "insufficient credits",
                "quota", "rate limit", "rate_limit", "too many requests",
                "credits exhausted", "payment required")
_TIMEOUT_WORDS = ("timeout", "timed out", "deadline exceeded")
_REJECTED_WORDS = ("invalid api key", "incorrect api key",
                   "unauthorized", "forbidden", "invalid request",
                   "model not found", "does not exist")
_TRANSIENT_WORDS = ("connection reset", "connection closed",
                    "connection aborted", "broken pipe", "eof",
                    "websocket", "temporarily unavailable",
                    "service unavailable", "bad gateway",
                    "internal server error", "overloaded")


def _status_code(exc) -> int | None:
    for attr in ("status_code", "status", "http_status", "code"):
        value = getattr(exc, attr, None)
        if isinstance(value, bool):
            continue
        if isinstance(value, int) and 100 <= value <= 599:
            return value
        if isinstance(value, str) and value.isdigit():
            code = int(value)
            if 100 <= code <= 599:
                return code
    response = getattr(exc, "response", None)
    value = getattr(response, "status_code", None)
    return value if isinstance(value, int) else None


def classify_provider_error(exc) -> str:
    """One of quota|timeout|rejected|transient|unknown."""
    if isinstance(exc, (TimeoutError, asyncio.TimeoutError)):
        return TIMEOUT
    if isinstance(exc, (ConnectionError, BrokenPipeError, EOFError)):
        return TRANSIENT
    status = _status_code(exc)
    if status in (402, 429):
        return QUOTA
    if status in (408, 504):
        return TIMEOUT
    if status in (400, 401, 403, 404, 409, 422):
        return REJECTED
    if status is not None and status >= 500:
        return TRANSIENT
    name = type(exc).__name__.lower()
    if "ratelimit" in name or "quota" in name:
        return QUOTA
    if "timeout" in name:
        return TIMEOUT
    if "auth" in name or "permission" in name or "badrequest" in name \
            or "notfound" in name:
        return REJECTED
    if "connection" in name or "websocket" in name:
        return TRANSIENT
    message = str(exc).lower()
    if any(word in message for word in _QUOTA_WORDS):
        return QUOTA
    if any(word in message for word in _TIMEOUT_WORDS):
        return TIMEOUT
    if any(word in message for word in _REJECTED_WORDS):
        return REJECTED
    if any(word in message for word in _TRANSIENT_WORDS):
        return TRANSIENT
    return UNKNOWN


def retry_same_provider(kind: str) -> bool:
    """Reconnect/retry only helps transient + timeout failures."""
    return kind in (TRANSIENT, TIMEOUT)


def failover_worthwhile(kind: str) -> bool:
    """A different provider may succeed for every classified kind;
    unknown errors fail fast instead of burning a second provider."""
    return kind in (QUOTA, TIMEOUT, REJECTED, TRANSIENT)


async def retry_with_reconnect(operation, *, label="provider",
                               max_attempts=3, base_delay_s=0.25,
                               sleeper=None):
    """Await ``operation()`` with reconnect backoff on transient /
    timeout failures. Each attempt calls the factory fresh (a new
    connection, never a half-open one). Quota/rejection/unknown fail
    fast on the first attempt so no credits are burned retrying a
    provider that cannot succeed; the caller fails over or stops.
    """
    sleep = sleeper or asyncio.sleep
    attempts = max(1, int(max_attempts))
    for attempt in range(1, attempts + 1):
        try:
            return await operation()
        except asyncio.CancelledError:
            raise  # cancellation is never a provider failure to retry
        except Exception as exc:
            kind = classify_provider_error(exc)
            if attempt >= attempts or not retry_same_provider(kind):
                log.warning("%s failed (%s, attempt %d/%d); not "
                            "retrying same provider",
                            label, kind, attempt, attempts)
                raise
            # Jitter from the system RNG: no pseudo-random generator
            # anywhere near provider reconnect timing (SAST S311).
            delay = (min(5.0, base_delay_s * (2 ** (attempt - 1)))
                     * (0.5 + secrets.SystemRandom().random()))
            log.warning("%s failed (%s, attempt %d/%d); reconnecting "
                        "in %.2fs", label, kind, attempt, attempts, delay)
            await sleep(delay)
