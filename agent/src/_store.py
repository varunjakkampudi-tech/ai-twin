"""Atomic, cross-process-locked JSON store helpers (fail closed).

Used by the cost ledger and the consent store. A corrupted or unreadable
store is an error, never silently treated as empty: resetting a cost ledger
or a consent record on parse failure would defeat the cap / the consent.
"""
from __future__ import annotations

import contextlib
import json
import os
import tempfile
import threading
from pathlib import Path

try:  # POSIX file locking; the agent runs on Linux in production.
    import fcntl
except ImportError:  # pragma: no cover - non-POSIX fallback
    fcntl = None

_thread_locks: dict = {}
_thread_locks_guard = threading.Lock()


def _thread_lock(path: Path) -> threading.Lock:
    key = str(path.resolve()) if path.parent.exists() else str(path)
    with _thread_locks_guard:
        return _thread_locks.setdefault(key, threading.Lock())


@contextlib.contextmanager
def file_lock(path):
    """Exclusive lock across threads AND processes for ``path``'s store."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(path.parent, 0o700)
    except OSError:
        pass
    lock = _thread_lock(path)
    lock.acquire()
    handle = None
    try:
        if fcntl is not None:
            lock_path = path.with_suffix(path.suffix + ".lock")
            fd = os.open(lock_path, os.O_RDWR | os.O_CREAT, 0o600)
            handle = os.fdopen(fd, "a+")
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        yield
    finally:
        if handle is not None:
            try:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
            finally:
                handle.close()
        lock.release()


class StoreCorruptError(RuntimeError):
    """Store exists but cannot be trusted. Callers must fail closed."""


def read_json(path):
    """Return parsed JSON, ``None`` if the file does not exist.

    Raises StoreCorruptError for empty, unreadable or unparseable content.
    """
    path = Path(path)
    if not path.exists():
        return None
    try:
        raw = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise StoreCorruptError(f"Cannot read store {path}: {exc}") from exc
    if not raw.strip():
        raise StoreCorruptError(f"Store {path} is empty; refusing to treat it as reset")
    try:
        return json.loads(raw)
    except ValueError as exc:
        raise StoreCorruptError(f"Store {path} is corrupted JSON: {exc}") from exc


def atomic_write_json(path, data) -> None:
    """Write JSON via temp file + fsync + os.replace (no torn ledgers)."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(path.parent, 0o700)
    except OSError:
        pass
    fd, tmp_name = tempfile.mkstemp(dir=str(path.parent), prefix=path.name + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(data, handle, indent=2, ensure_ascii=False, sort_keys=True)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp_name, 0o600)
        os.replace(tmp_name, path)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise
