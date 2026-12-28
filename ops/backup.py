#!/usr/bin/env python3
"""Encrypted backup of AI Twin session notes + backend data, with rotation.

- Sources: agent sessions dir (encrypted notes, usage ledger, consent
  store) and backend data dir (already AES-256-GCM records). The whole
  archive is encrypted again with AES-256-GCM, so a backup file alone
  reveals nothing.
- Key: ``OPS_BACKUP_KEY`` (base64, 32 bytes) or ``OPS_BACKUP_KEY_FILE``
  (file containing that base64 value, mode 0600). No key = refuse to
  write; there is no plaintext fallback. Use a key DIFFERENT from the
  notes/backend key and store a copy off the VM, or the backup cannot
  be restored after VM loss.
- Excludes: ``.env*``, ``*.key``/``*.pem``, virtualenvs, ``__pycache__``,
  symlinks. Secrets never enter the archive.
- Rotation: after a successful backup, keep the newest ``--keep``
  archives (default OPS_BACKUP_KEEP or 14); older ones are pruned.
- ``verify`` decrypts and checks the SHA-256 manifest + tar listing.
  ``restore`` extracts to a target dir, refusing a non-empty target
  without ``--force`` and refusing any member that escapes the target.
- ``--dry-run`` lists what would be archived/pruned; writes nothing
  and needs no key.

Format: one JSON header line, then AES-256-GCM ciphertext of a
gzip tar. Pilot scale (notes/backend records are small); archives
over 512 MiB are refused rather than encrypted in memory.

Exit codes: 0 ok, 2 bad config / no key / verify or restore failure.
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import io
import json
import os
import sys
import sqlite3
import tarfile
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _ops_common import (atomic_write, backend_data_dir, backup_dir, emit,
                         ensure_private_dir, env, env_int, fail, file_lock,
                         iso, send_alert, sessions_dir, utcnow)

MAGIC = "ai-twin-backup"
MAX_ARCHIVE_BYTES = 512 * 1024 * 1024
EXCLUDED_DIRS = {".venv", "venv", "__pycache__", ".git", "node_modules"}
EXCLUDED_SUFFIXES = (".key", ".pem", ".pyc")


class BackupError(RuntimeError):
    pass


def load_key() -> bytes:
    raw = env("OPS_BACKUP_KEY")
    key_file = env("OPS_BACKUP_KEY_FILE")
    if not raw and key_file:
        try:
            raw = Path(key_file).read_text(encoding="utf-8").strip()
        except OSError as exc:
            raise BackupError(f"cannot read OPS_BACKUP_KEY_FILE: {exc}") from exc
    if not raw:
        raise BackupError(
            "OPS_BACKUP_KEY (base64 32-byte) or OPS_BACKUP_KEY_FILE is required; "
            "refusing to write an unencrypted backup")
    try:
        key = base64.b64decode(raw, validate=True)
    except Exception as exc:
        raise BackupError("backup key must be base64") from exc
    if len(key) != 32:
        raise BackupError(f"backup key must decode to 32 bytes, got {len(key)}")
    return key


def _aesgcm(key: bytes):
    try:
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    except ImportError as exc:
        raise BackupError(
            "cryptography package required (run with agent/.venv/bin/python); "
            "refusing to write plaintext instead") from exc
    return AESGCM(key)


def collect(sources: list[tuple[str, Path]]) -> list[tuple[str, Path]]:
    """(arcname, path) for every regular, non-secret file under sources."""
    found = []
    for label, root in sources:
        if not root.is_dir():
            continue
        for path in sorted(root.rglob("*")):
            if path.is_symlink() or not path.is_file():
                continue
            rel = path.relative_to(root)
            if any(part in EXCLUDED_DIRS for part in rel.parts):
                continue
            if path.name.startswith(".env") or path.suffix in EXCLUDED_SUFFIXES:
                continue
            found.append((f"{label}/{rel.as_posix()}", path))
    return found


def _sqlite_snapshot(path: Path) -> bytes:
    """Consistent snapshot via SQLite backup API (never copy a live
    WAL database file-by-file: that can archive a torn state)."""
    with tempfile.TemporaryDirectory() as td:
        dest = Path(td) / "snapshot.sqlite3"
        src = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
        try:
            dst = sqlite3.connect(str(dest))
            try:
                src.backup(dst)
                ok = dst.execute("PRAGMA integrity_check").fetchone()
                if not ok or ok[0] != "ok":
                    raise BackupError(f"SQLite integrity_check failed for {path.name}")
            finally:
                dst.close()
        finally:
            src.close()
        return dest.read_bytes()

def build_tar(files: list[tuple[str, Path]]) -> bytes:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as tar:
        for arcname, path in files:
            if path.suffix.lower() in (".sqlite3", ".sqlite", ".db"):
                data = _sqlite_snapshot(path)
                info = tarfile.TarInfo(arcname); info.size = len(data); info.mode = 0o600
                tar.addfile(info, io.BytesIO(data))
            elif path.name.endswith(("-wal", "-shm", "-journal")):
                continue  # covered by the snapshot; raw WAL is torn state
            else:
                tar.add(path, arcname=arcname, recursive=False)
    data = buffer.getvalue()
    if len(data) > MAX_ARCHIVE_BYTES:
        raise BackupError(
            f"archive is {len(data)} bytes, over the {MAX_ARCHIVE_BYTES} "
            "pilot limit; split sources or raise the limit deliberately")
    return data


def encrypt_archive(tar_bytes: bytes, key: bytes, file_count: int) -> bytes:
    header = {
        "magic": MAGIC, "version": 1, "alg": "AES-256-GCM",
        "created_at": iso(utcnow()), "files": file_count,
        "sha256": hashlib.sha256(tar_bytes).hexdigest(),
        "nonce": base64.b64encode(os.urandom(12)).decode(),
    }
    nonce = base64.b64decode(header["nonce"])
    ciphertext = _aesgcm(key).encrypt(
        nonce, tar_bytes, MAGIC.encode("utf-8"))
    return (json.dumps(header, sort_keys=True) + "\n").encode("utf-8") + ciphertext


def decrypt_archive(blob: bytes, key: bytes) -> tuple[dict, bytes]:
    try:
        header_line, ciphertext = blob.split(b"\n", 1)
        header = json.loads(header_line)
    except Exception as exc:
        raise BackupError("not an ai-twin backup file (bad header)") from exc
    if header.get("magic") != MAGIC or header.get("version") != 1:
        raise BackupError("not an ai-twin backup file (bad magic/version)")
    try:
        tar_bytes = _aesgcm(key).decrypt(
            base64.b64decode(header["nonce"]), ciphertext,
            MAGIC.encode("utf-8"))
    except BackupError:
        raise
    except Exception as exc:
        raise BackupError(
            "backup decryption failed (wrong key or tampered file)") from exc
    if hashlib.sha256(tar_bytes).hexdigest() != header.get("sha256"):
        raise BackupError("backup SHA-256 mismatch after decryption")
    return header, tar_bytes


def list_backups(directory: Path) -> list[Path]:
    if not directory.is_dir():
        return []
    return sorted(directory.glob("ai-twin-backup-*.enc"))


def prune(directory: Path, keep: int, dry_run: bool) -> list[str]:
    backups = list_backups(directory)
    excess = backups[:-keep] if keep > 0 and len(backups) > keep else []
    pruned = []
    for path in excess:
        if not dry_run:
            path.unlink()
        pruned.append(str(path))
    return pruned


def sources_from(args) -> list[tuple[str, Path]]:
    sources = []
    if args.sessions_dir:
        sources.append(("sessions", Path(args.sessions_dir)))
    if args.backend_data_dir:
        sources.append(("backend-data", Path(args.backend_data_dir)))
    return sources


def cmd_create(args) -> int:
    sources = sources_from(args)
    files = collect(sources)
    directory = Path(args.backup_dir)
    stamp = utcnow().strftime("%Y%m%dT%H%M%SZ")
    target = directory / f"ai-twin-backup-{stamp}.enc"
    total_bytes = sum(path.stat().st_size for _, path in files)
    result = {
        "job": "backup", "dry_run": bool(args.dry_run),
        "sources": {label: str(path) for label, path in sources},
        "files": len(files), "source_bytes": total_bytes,
        "backup_dir": str(directory), "target": str(target),
        "keep": args.keep, "pruned": [],
    }
    if not files:
        return fail("nothing to back up: no files under the source dirs "
                    "(check OPS_SESSIONS_DIR / OPS_BACKEND_DATA_DIR)")
    if args.dry_run:
        # Show rotation as it would look with the new archive present.
        existing = list_backups(directory)
        would_prune = (existing + [target])[:-args.keep] if args.keep > 0 else []
        result["pruned"] = [str(p) for p in would_prune if p != target]
        result["file_list"] = [arcname for arcname, _ in files]
        emit(result, args.json,
             [f"Would archive {len(files)} file(s), {total_bytes} bytes -> {target}",
              f"Would prune {len(result['pruned'])} old backup(s) (keep {args.keep})",
              "[dry run] nothing written"])
        return 0
    try:
        key = load_key()
        with file_lock("backup"):
            blob = encrypt_archive(build_tar(files), key, len(files))
            ensure_private_dir(directory)
            atomic_write(target, blob)
            result["archive_bytes"] = len(blob)
            result["pruned"] = prune(directory, args.keep, dry_run=False)
    except (BackupError, RuntimeError, OSError) as exc:
        send_alert("backup", "critical", f"Backup failed: {exc}", {})
        return fail(str(exc))
    emit(result, args.json,
         [f"Backup written: {target} ({len(files)} files, "
          f"{result['archive_bytes']} bytes encrypted)",
          f"Rotation: pruned {len(result['pruned'])} old backup(s), keep {args.keep}"])
    return 0


def _read_backup(args) -> tuple[dict, bytes]:
    path = Path(args.file) if args.file else (
        list_backups(Path(args.backup_dir))[-1]
        if list_backups(Path(args.backup_dir)) else None)
    if path is None:
        raise BackupError(f"no backups found in {args.backup_dir}")
    return decrypt_archive(path.read_bytes(), load_key()) + (path,)  # type: ignore


def cmd_verify(args) -> int:
    try:
        header, tar_bytes, path = _read_backup(args)
        with tarfile.open(fileobj=io.BytesIO(tar_bytes), mode="r:gz") as tar:
            members = [m.name for m in tar.getmembers() if m.isfile()]
    except (BackupError, OSError, tarfile.TarError) as exc:
        return fail(str(exc))
    result = {"job": "backup-verify", "file": str(path),
              "created_at": header.get("created_at"),
              "header_files": header.get("files"), "tar_files": len(members),
              "sha256": header.get("sha256"), "ok": True}
    emit(result, args.json,
         [f"Backup OK: {path} (created {header.get('created_at')}, "
          f"{len(members)} files, sha256 verified)"])
    return 0


def cmd_restore(args) -> int:
    if not args.target:
        return fail("restore needs --target DIR")
    target = Path(args.target)
    if target.exists() and any(target.iterdir()) and not args.force:
        return fail(f"restore target {target} is not empty; pass --force to overwrite")
    try:
        header, tar_bytes, path = _read_backup(args)
        restored = []
        with tarfile.open(fileobj=io.BytesIO(tar_bytes), mode="r:gz") as tar:
            for member in tar.getmembers():
                if not member.isfile():
                    continue
                dest = (target / member.name).resolve()
                if not str(dest).startswith(str(target.resolve()) + os.sep):
                    raise BackupError(f"refusing member outside target: {member.name}")
                if args.dry_run:
                    restored.append(member.name)
                    continue
                ensure_private_dir(dest.parent)
                source = tar.extractfile(member)
                atomic_write(dest, source.read() if source else b"")
                restored.append(member.name)
    except (BackupError, OSError, tarfile.TarError) as exc:
        return fail(str(exc))
    result = {"job": "backup-restore", "file": str(path),
              "target": str(target), "dry_run": bool(args.dry_run),
              "restored": restored}
    emit(result, args.json,
         [f"{'Would restore' if args.dry_run else 'Restored'} "
          f"{len(restored)} file(s) from {path} -> {target}"])
    return 0


def cmd_list(args) -> int:
    backups = list_backups(Path(args.backup_dir))
    result = {"job": "backup-list", "backup_dir": args.backup_dir,
              "backups": [{"file": str(p), "bytes": p.stat().st_size}
                          for p in backups]}
    emit(result, args.json,
         [f"{p} ({p.stat().st_size} bytes)" for p in backups]
         or [f"No backups in {args.backup_dir}"])
    return 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", nargs="?", default="create",
                        choices=("create", "verify", "restore", "list"))
    parser.add_argument("--sessions-dir", default=None)
    parser.add_argument("--backend-data-dir", default=None,
                        help="pass '' to exclude backend data")
    parser.add_argument("--backup-dir", default=None)
    parser.add_argument("--keep", type=int, default=None,
                        help="archives to keep (default OPS_BACKUP_KEEP or 14)")
    parser.add_argument("--file", default=None,
                        help="verify/restore this file (default: newest)")
    parser.add_argument("--target", default=None, help="restore target dir")
    parser.add_argument("--force", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    try:
        if args.keep is None:
            args.keep = env_int("OPS_BACKUP_KEEP", 14)
    except ValueError as exc:
        return fail(str(exc))
    if args.keep < 1:
        return fail("--keep must be at least 1")
    args.sessions_dir = (str(sessions_dir()) if args.sessions_dir is None
                         else args.sessions_dir)
    args.backend_data_dir = (str(backend_data_dir())
                             if args.backend_data_dir is None
                             else args.backend_data_dir)
    args.backup_dir = args.backup_dir or str(backup_dir())
    return {"create": cmd_create, "verify": cmd_verify,
            "restore": cmd_restore, "list": cmd_list}[args.command](args)


if __name__ == "__main__":
    raise SystemExit(main())
