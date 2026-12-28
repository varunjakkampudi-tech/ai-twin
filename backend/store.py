"""Encrypted per-owner record store (extracted from backend.app).

Incremental monolith split (audit-final 2026-12-28): EncryptedStore and
its record-kind/id constants live here; backend.app re-exports them so
existing imports (``from backend.app import EncryptedStore``) keep working.
Time helpers are shared from here for the same reason -- one definition,
no drift between the store and the HTTP layer.
"""
from __future__ import annotations

import base64
import hashlib
import json
import logging
import os
import re
import threading
import uuid
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path

log = logging.getLogger("ai-twin-backend")
_ID_RE = re.compile(r"^[0-9a-f]{32}$")
_KINDS = ("sessions", "events", "notes", "knowledge", "consents", "notifications")
# Shared with backend.app; retention must preserve sessions in these states.
LIVE_SESSION_STATUSES = frozenset({"created", "consented", "active", "paused"})
# Extra encrypted record kinds: issued-token store (hashes only, never
# plaintext), per-tenant config, append-only cost ledger, participant
# consent grants. Not part of export/retention (_KINDS) by design:
# token hashes and tenant config must not ride along in an export.
_STORE_KINDS = _KINDS + ("issued_tokens", "tenant_config",
                         "cost_ledger", "participant_consents")


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat(timespec="seconds")


def _parse_datetime(value) -> datetime | None:
    """Parse an ISO-8601 datetime; return aware UTC or None if invalid."""
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    if text.endswith(("Z", "z")):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:  # naive input is read as UTC, never local
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


class EncryptedStore:
    """One AES-256-GCM encrypted file per record, scoped per owner."""

    def __init__(self, data_dir: Path, key: bytes):
        self.data_dir = Path(data_dir)
        self._key = key
        # RLock: a whole request (read-modify-write) runs under it, so
        # transitions are atomic compare-and-swap, not check-then-act
        # races between threads. Single-process only (documented).
        self._lock = threading.RLock()
        self._tx_depth = 0
        self._tx_undo: dict = {}  # path -> prior bytes | None (absent)

    @contextmanager
    def locked(self):
        """Hold the store lock for a consistent multi-record snapshot."""
        with self._lock:
            yield

    @contextmanager
    def transaction(self):
        """All-or-nothing multi-record write.

        The first write/delete of each record inside the transaction
        snapshots its prior bytes; on any exception the outermost
        transaction restores every touched record (or removes newly
        created ones) before re-raising. Nested transactions join the
        outer one. Single-record writes outside a transaction remain
        atomic via write-then-rename.
        """
        with self._lock:
            outermost = self._tx_depth == 0
            if outermost:
                self._tx_undo = {}
            self._tx_depth += 1
            try:
                yield self
            except BaseException:
                self._tx_depth -= 1
                if outermost:
                    self._rollback()
                raise
            else:
                self._tx_depth -= 1
                if outermost:
                    self._tx_undo = {}

    def _rollback(self):
        for path, prior in reversed(list(self._tx_undo.items())):
            try:
                if prior is None:
                    path.unlink(missing_ok=True)
                else:
                    tmp = path.with_name(
                        f".rollback.{uuid.uuid4().hex}.tmp")
                    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT
                                 | os.O_EXCL, 0o600)
                    try:
                        os.write(fd, prior)
                        os.fsync(fd)
                    finally:
                        os.close(fd)
                    os.replace(tmp, path)
            except OSError:
                pass  # best effort; original exception still propagates
        self._tx_undo = {}

    def _snapshot_for_undo(self, path: Path):
        if self._tx_depth > 0 and path not in self._tx_undo:
            self._tx_undo[path] = (path.read_bytes()
                                   if path.is_file() else None)

    def _owner_dir(self, owner: str) -> Path:
        digest = hashlib.sha256(owner.encode("utf-8")).hexdigest()
        return self.data_dir / digest

    def _path(self, owner: str, kind: str, record_id: str) -> Path:
        if kind not in _STORE_KINDS or not _ID_RE.match(record_id):
            raise ValueError("invalid record reference")
        return self._owner_dir(owner) / kind / f"{record_id}.json.enc"

    def _aad(self, owner: str, kind: str, record_id: str) -> bytes:
        return f"{owner}:{kind}:{record_id}".encode("utf-8")

    def put(self, owner: str, kind: str, record: dict) -> dict:
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
        # Disclosure invariant at the write boundary (P0): no writer,
        # present or future, can persist an active session without
        # disclosure, or un-give a disclosure already recorded.
        if kind == "sessions":
            if record.get("status") == "active" \
                    and not record.get("disclosure_given"):
                raise ValueError(
                    "session cannot be active without disclosure_given")
            existing_id = record.get("id")
            if existing_id and not record.get("disclosure_given"):
                existing = self.get(owner, kind, existing_id)
                if existing and existing.get("disclosure_given"):
                    raise ValueError(
                        "disclosure_given cannot be unset once given")
        record_id = record.get("id") or uuid.uuid4().hex
        record = {**record, "id": record_id,
                  "created_at": record.get("created_at") or _iso(_utcnow())}
        nonce = os.urandom(12)
        ciphertext = AESGCM(self._key).encrypt(
            nonce, json.dumps(record).encode("utf-8"),
            self._aad(owner, kind, record_id))
        envelope = {
            "alg": "AES-256-GCM", "version": 1, "kind": kind,
            "id": record_id, "created_at": record["created_at"],
            "nonce": base64.b64encode(nonce).decode(),
            "ciphertext": base64.b64encode(ciphertext).decode(),
        }
        path = self._path(owner, kind, record_id)
        with self._lock:
            self._snapshot_for_undo(path)
            path.parent.mkdir(parents=True, exist_ok=True)
            for directory in (self.data_dir, self._owner_dir(owner), path.parent):
                try:
                    os.chmod(directory, 0o700)
                except OSError:
                    pass
            tmp = path.with_name(f".{record_id}.{uuid.uuid4().hex}.tmp")
            flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
            if hasattr(os, "O_NOFOLLOW"):
                flags |= os.O_NOFOLLOW
            fd = os.open(tmp, flags, 0o600)
            try:
                os.write(fd, json.dumps(envelope, indent=2).encode("utf-8"))
                os.fsync(fd)
            finally:
                os.close(fd)
            try:
                os.replace(tmp, path)
            except BaseException:
                try:
                    tmp.unlink()
                except OSError:
                    pass
                raise
            # fsync the directory so the rename itself is durable.
            try:
                dir_fd = os.open(path.parent, os.O_RDONLY)
                try:
                    os.fsync(dir_fd)
                finally:
                    os.close(dir_fd)
            except OSError:
                pass
        return record

    def get(self, owner: str, kind: str, record_id: str) -> dict | None:
        if not _ID_RE.match(record_id or ""):
            return None
        path = self._path(owner, kind, record_id)
        if not path.is_file():
            return None
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
        try:
            envelope = json.loads(path.read_text(encoding="utf-8"))
            if envelope.get("alg") != "AES-256-GCM" or envelope.get("version") != 1:
                return None
            plaintext = AESGCM(self._key).decrypt(
                base64.b64decode(envelope["nonce"]),
                base64.b64decode(envelope["ciphertext"]),
                self._aad(owner, kind, record_id))
            return json.loads(plaintext.decode("utf-8"))
        except Exception:
            # Tampered / wrong key / transplanted record: treat as absent
            # rather than leaking an oracle or crashing the request.
            return None

    def iter_newest_first(self, owner: str, kind: str):
        """Yield decrypted records newest-first, decrypting lazily.

        Envelope created_at is plaintext, so ordering needs no
        decryption; callers that stop at the first match (active
        consent lookup) avoid decrypting the whole collection.
        """
        directory = self._owner_dir(owner) / kind
        if not directory.is_dir():
            return
        dated = []
        for path in directory.glob("*.json.enc"):
            try:
                envelope = json.loads(path.read_text(encoding="utf-8"))
                dated.append((str(envelope.get("created_at", "")),
                              path.name.split(".")[0]))
            except Exception as exc:
                log.warning("skipping unreadable record envelope: %s",
                            type(exc).__name__)
                continue
        for _created, record_id in sorted(dated, reverse=True):
            record = self.get(owner, kind, record_id)
            if record is not None:
                yield record

    def list(self, owner: str, kind: str) -> list:
        directory = self._owner_dir(owner) / kind
        if not directory.is_dir():
            return []
        dated = []
        for path in sorted(directory.glob("*.json.enc")):
            record = self.get(owner, kind, path.name.split(".")[0])
            if record is not None:
                # created_at is second-resolution; file mtime breaks
                # ties so same-second events keep insertion order.
                try:
                    mtime = path.stat().st_mtime_ns
                except OSError:
                    mtime = 0
                dated.append((record.get("created_at", ""), mtime, record))
        dated.sort(key=lambda item: (item[0], item[1]))
        return [record for _created, _mtime, record in dated]

    def delete(self, owner: str, kind: str, record_id: str) -> bool:
        if not _ID_RE.match(record_id or ""):
            return False
        path = self._path(owner, kind, record_id)
        with self._lock:
            if path.is_file():
                self._snapshot_for_undo(path)
                path.unlink()
                return True
        return False

    def cleanup_expired(self, owner: str, retention_days: int,
                        now: datetime | None = None) -> dict:
        """Delete this owner's records older than the retention window."""
        if retention_days <= 0:
            raise ValueError("retention_days must be positive")
        cutoff = (now or _utcnow()) - timedelta(days=retention_days)
        deleted = {kind: 0 for kind in _KINDS + ("participant_consents",)}
        for kind in _KINDS + ("participant_consents",):
            directory = self._owner_dir(owner) / kind
            if not directory.is_dir():
                continue
            for path in sorted(directory.glob("*.json.enc")):
                try:
                    envelope = json.loads(path.read_text(encoding="utf-8"))
                    created = datetime.fromisoformat(envelope["created_at"])
                except Exception as exc:
                    # Never delete what we cannot date.
                    log.warning("retention: undatable record kept: %s",
                                type(exc).__name__)
                    continue
                if created >= cutoff:
                    continue
                # Never retention-delete a live session or an active,
                # unexpired consent out from under a meeting.
                record=self.get(owner,kind,path.name.split(".")[0])
                if kind=="sessions" and record and (record.get("status") or "created") in LIVE_SESSION_STATUSES:
                    continue
                if kind in ("consents","participant_consents") and record and record.get("status")=="active":
                    exp=_parse_datetime(record.get("expires_at")) if record.get("expires_at") else None
                    if exp is None or exp>_utcnow():
                        continue
                if self.delete(owner, kind, path.name.split(".")[0]):
                    deleted[kind] += 1
        return {"deleted": deleted, "total": sum(deleted.values()),
                "cutoff": _iso(cutoff)}
