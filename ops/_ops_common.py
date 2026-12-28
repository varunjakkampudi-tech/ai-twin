"""Shared helpers for AI Twin ops scripts (ops/ only, stdlib only).

Rules for every ops script:
- No provider/live calls, no spending. The only optional network call is
  an operator-configured alert webhook and the local backend /health
  probe in health_check.py.
- Secrets are read from the environment (systemd EnvironmentFile) and
  are never printed, logged, or written to state/alert files.
- Fail closed: corrupt state is an error, never silently treated as
  empty/zero.
"""
from __future__ import annotations

import fcntl
import json
import os
import sys
import urllib.request
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat(timespec="seconds")


def env(name: str, default: str = "") -> str:
    return (os.environ.get(name) or "").strip() or default


def env_int(name: str, default: int) -> int:
    raw = env(name)
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError:
        raise ValueError(f"{name} must be an integer, got {raw!r}") from None


def env_float(name: str, default: float) -> float:
    raw = env(name)
    if not raw:
        return default
    try:
        return float(raw)
    except ValueError:
        raise ValueError(f"{name} must be a number, got {raw!r}") from None


def state_dir() -> Path:
    configured = env("OPS_STATE_DIR")
    if configured:
        return Path(configured)
    xdg = env("XDG_STATE_HOME")
    base = Path(xdg) if xdg else Path.home() / ".local" / "state"
    return base / "ai-twin" / "ops"


def backup_dir() -> Path:
    configured = env("OPS_BACKUP_DIR")
    if configured:
        return Path(configured)
    return state_dir().parent / "backups"


def sessions_dir() -> Path:
    configured = env("OPS_SESSIONS_DIR") or env("SESSIONS_DIR")
    if configured:
        path = Path(configured)
        return path if path.is_absolute() else REPO_ROOT / "agent" / path
    return REPO_ROOT / "agent" / "sessions"


def backend_data_dir() -> Path:
    configured = env("OPS_BACKEND_DATA_DIR") or env("BACKEND_DATA_DIR")
    if configured:
        path = Path(configured)
        return path if path.is_absolute() else REPO_ROOT / path
    return REPO_ROOT / "backend-data"


def ensure_private_dir(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(path, 0o700)
    except OSError:
        pass
    return path


def atomic_write(path: Path, data: bytes, mode: int = 0o600) -> None:
    ensure_private_dir(path.parent)
    tmp = path.with_name(path.name + f".tmp{os.getpid()}")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise


@contextmanager
def file_lock(name: str):
    """Non-blocking exclusive lock; raises RuntimeError if already held."""
    directory = ensure_private_dir(state_dir())
    handle = open(directory / f"{name}.lock", "a+")
    try:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise RuntimeError(f"another {name} run is already in progress") from None
        yield
    finally:
        handle.close()


def emit(result: dict, as_json: bool, human_lines: list[str]) -> None:
    if as_json:
        print(json.dumps(result, indent=2, sort_keys=True))
    else:
        for line in human_lines:
            print(line)


def send_alert(kind: str, severity: str, message: str, details: dict,
               dry_run: bool = False) -> dict:
    """Record an alert locally; POST to OPS_ALERT_WEBHOOK_URL if set.

    The payload never contains secrets or record contents. A webhook
    failure is reported in the return value, never raised, so alerting
    cannot mask the original result.
    """
    payload = {
        "service": "ai-twin",
        "kind": kind,
        "severity": severity,
        "message": message,
        "details": details,
        "at": iso(utcnow()),
    }
    outcome = {"recorded": False, "webhook": "not-configured"}
    if dry_run:
        outcome["webhook"] = "skipped-dry-run"
        return outcome
    try:
        log_path = ensure_private_dir(state_dir()) / "alerts.jsonl"
        with open(log_path, "a", encoding="utf-8") as handle:
            handle.write(json.dumps(payload, sort_keys=True) + "\n")
        try:
            os.chmod(log_path, 0o600)
        except OSError:
            pass
        outcome["recorded"] = True
    except OSError as exc:
        outcome["record_error"] = str(exc)
    webhook = env("OPS_ALERT_WEBHOOK_URL")
    if webhook:
        if not webhook.startswith("https://") and not webhook.startswith(
                ("http://127.0.0.1", "http://localhost")):
            outcome["webhook"] = "refused: webhook must be https (or localhost)"
            return outcome
        try:
            request = urllib.request.Request(
                webhook,
                data=json.dumps(payload).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(request, timeout=10) as response:
                outcome["webhook"] = f"sent:{response.status}"
        except Exception as exc:  # alerting must not mask the result
            outcome["webhook"] = f"failed:{type(exc).__name__}"
    return outcome


def fail(message: str) -> int:
    print(f"error: {message}", file=sys.stderr)
    return 2
