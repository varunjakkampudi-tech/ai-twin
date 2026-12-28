"""Tamper-evident, append-only audit trail (audit 2026-12-28, P1).

One JSON-lines file per owner under ``<data_dir>/<sha256(owner)>/audit/``
(0700 dir, 0600 file, fsync on append). Each entry carries a sequence
number, the previous entry's MAC, and its own HMAC-SHA256 over the
canonical entry, keyed by a key derived from the backend encryption
key. Editing, deleting, reordering or forging an entry breaks
:meth:`AuditTrail.verify` unless the attacker also holds the key.

Entries never carry secrets, bodies, subjects or raw record ids: the
resource is a truncated SHA-256 fingerprint and ``details`` is a small
allowlisted dict of short strings supplied by the caller (status
transitions, counts). The trail is append-only from the API: there is
no update/delete route, and retention cleanup does not touch it.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import threading
from datetime import datetime, timezone
from pathlib import Path

_MAX_DETAIL_VALUE = 64


def _iso_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def fingerprint(value) -> str:
    """Short non-reversible fingerprint for ids/subjects in audit rows."""
    return hashlib.sha256(str(value).encode("utf-8")).hexdigest()[:16]


class AuditTrail:
    def __init__(self, data_dir: Path, encryption_key: bytes):
        self.data_dir = Path(data_dir)
        # Domain-separated derivation: the audit MAC key is not the
        # record-encryption key itself.
        self._mac_key = hashlib.sha256(
            b"ai-twin:audit-trail:v1:" + bytes(encryption_key)).digest()
        self._lock = threading.RLock()

    def _path(self, owner: str) -> Path:
        digest = hashlib.sha256(owner.encode("utf-8")).hexdigest()
        return self.data_dir / digest / "audit" / "audit.jsonl"

    def _mac(self, entry: dict) -> str:
        canonical = json.dumps(
            {k: v for k, v in entry.items() if k != "mac"},
            sort_keys=True, separators=(",", ":")).encode("utf-8")
        return hmac.new(self._mac_key, canonical, hashlib.sha256).hexdigest()

    def entries(self, owner: str) -> list:
        path = self._path(owner)
        if not path.is_file():
            return []
        rows = []
        for line in path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                rows.append(json.loads(line))
            except ValueError:
                rows.append({"corrupt": True})
        return rows

    def verify(self, owner: str) -> bool:
        """Recompute the whole chain; False on any tamper/corruption."""
        prev = ""
        for index, entry in enumerate(self.entries(owner), 1):
            if not isinstance(entry, dict) or entry.get("corrupt"):
                return False
            if entry.get("seq") != index or entry.get("prev") != prev:
                return False
            mac = entry.get("mac")
            if not isinstance(mac, str) or not hmac.compare_digest(
                    mac, self._mac(entry)):
                return False
            prev = mac
        return True

    def append(self, owner: str, *, actor_role: str, action: str,
               resource_kind: str = "", resource_id: str = "",
               details: dict | None = None) -> dict:
        safe_details = {}
        for key, value in (details or {}).items():
            if isinstance(key, str) and isinstance(
                    value, (str, int, float, bool)):
                safe_details[key[:32]] = str(value)[:_MAX_DETAIL_VALUE]
        with self._lock:
            existing = self.entries(owner)
            entry = {
                "seq": len(existing) + 1,
                "ts": _iso_now(),
                "actor_role": str(actor_role)[:32],
                "action": str(action)[:64],
                "resource_kind": str(resource_kind)[:32],
                "resource": fingerprint(resource_id) if resource_id else "",
                "details": safe_details,
                "prev": existing[-1].get("mac", "") if existing else "",
            }
            entry["mac"] = self._mac(entry)
            path = self._path(owner)
            path.parent.mkdir(parents=True, exist_ok=True)
            for directory in (self.data_dir, path.parent.parent,
                              path.parent):
                try:
                    os.chmod(directory, 0o700)
                except OSError:
                    pass
            flags = os.O_WRONLY | os.O_CREAT | os.O_APPEND
            if hasattr(os, "O_NOFOLLOW"):
                flags |= os.O_NOFOLLOW
            fd = os.open(path, flags, 0o600)
            try:
                os.write(fd, (json.dumps(entry, sort_keys=True)
                              + "\n").encode("utf-8"))
                os.fsync(fd)
            finally:
                os.close(fd)
            return entry

    # -- transactional checkpoint/rollback (used by app write tx) ------
    def checkpoint(self, owner: str):
        """Opaque snapshot of the trail length for rollback."""
        path = self._path(owner)
        return path.stat().st_size if path.is_file() else None

    def rollback(self, owner: str, checkpoint) -> None:
        """Truncate entries appended since ``checkpoint`` (failed write)."""
        with self._lock:
            path = self._path(owner)
            if checkpoint is None:
                if path.is_file():
                    path.unlink()
                return
            if path.is_file() and path.stat().st_size > checkpoint:
                with open(path, "r+b") as handle:
                    handle.truncate(checkpoint)
                    handle.flush()
                    os.fsync(handle.fileno())

