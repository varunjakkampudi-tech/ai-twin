"""Cost caps: hard session and monthly minute limits, enforced in code.

Fail-closed rules (audit P0):
- A corrupted, unreadable or schema-invalid ledger raises
  ``LedgerCorruptError`` and refuses every session. It is NEVER treated as
  zero usage (that would silently reset the monthly cap).
- Sessions RESERVE ``min(remaining_monthly, max_session_minutes)`` minutes
  atomically (thread + process lock) before any paid provider starts, so
  concurrent sessions cannot each spend the same remaining minutes.
- Actual minutes are settled against the reservation at session end;
  unused reserved minutes return to the pool.
- Reservations expire after the reserved minutes plus a grace window so a
  crashed process cannot block the month forever. Usage is CHECKPOINTED
  into the reservation during the session (audit #2 item 7); on expiry /
  startup reconcile, a checkpointed reservation counts its checkpointed
  minutes as usage instead of being silently discarded, so a crash can
  never refund minutes that were actually spent. An expired reservation
  with no checkpoint (never really started) frees its minutes.
- Ledger writes are atomic (temp file + fsync + replace).

The guard never bills anything; it only refuses/ends sessions.
"""
from __future__ import annotations

import copy
import math
import re
import threading
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

from ._store import StoreCorruptError, atomic_write_json, file_lock, read_json

_MONTH_RE = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")
RESERVATION_GRACE_MINUTES = 30


class CostCapExceeded(RuntimeError):
    pass


class LedgerCorruptError(CostCapExceeded):
    """Ledger cannot be trusted; refuse to start (fail closed)."""


@dataclass(frozen=True)
class Reservation:
    reservation_id: str
    minutes: float          # minutes this session may use at most
    month: str
    expires_at: str         # ISO-8601 UTC


def _finite_nonnegative(value, what) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise LedgerCorruptError(f"Ledger {what} is not a number: {value!r}")
    value = float(value)
    if not math.isfinite(value) or value < 0:
        raise LedgerCorruptError(f"Ledger {what} is invalid: {value!r}")
    return value


class CostGuard:
    def __init__(self, max_session_minutes=60, max_monthly_minutes=200, ledger_path=None):
        for name, value in (("max_session_minutes", max_session_minutes),
                            ("max_monthly_minutes", max_monthly_minutes)):
            if isinstance(value, bool) or not isinstance(value, (int, float)) \
                    or not math.isfinite(value) or value <= 0:
                raise ValueError(f"{name} must be a positive finite number")
        # Effective session cap is min(session, monthly): a session can
        # never be allowed more than the whole month.
        self.max_session_minutes = float(min(max_session_minutes, max_monthly_minutes))
        self.max_monthly_minutes = float(max_monthly_minutes)
        self.ledger_path = Path(ledger_path) if ledger_path else None
        self._lock = threading.Lock()
        self._session_minutes = 0.0
        self._reservation = None
        # In-memory ledger for ledger_path=None (tests / dry-run only).
        self._memory = {"version": 2, "months": {}, "reservations": {}}

    @staticmethod
    def _month_key(when=None):
        when = when or datetime.now(timezone.utc)
        return when.strftime("%Y-%m")

    def _validate(self, data) -> dict:
        """Normalise v1 (flat month->minutes) or v2 ledger; else corrupt."""
        if data is None:
            return {"version": 2, "months": {}, "reservations": {}}
        if not isinstance(data, dict):
            raise LedgerCorruptError(f"Ledger is not an object: {type(data).__name__}")
        if data.get("version") == 2:
            months, reservations = data.get("months"), data.get("reservations")
            if not isinstance(months, dict) or not isinstance(reservations, dict):
                raise LedgerCorruptError("Ledger v2 needs object 'months' and 'reservations'")
        elif "version" in data:
            raise LedgerCorruptError(f"Unknown ledger version: {data.get('version')!r}")
        else:  # v1 flat {"2026-12": 30.0}
            months, reservations = data, {}
        clean_months = {}
        for key, value in months.items():
            if not _MONTH_RE.match(str(key)):
                raise LedgerCorruptError(f"Ledger month key invalid: {key!r}")
            clean_months[key] = _finite_nonnegative(value, f"month {key}")
        clean_res = {}
        for rid, rec in reservations.items():
            if not isinstance(rec, dict):
                raise LedgerCorruptError(f"Reservation {rid!r} is not an object")
            month = rec.get("month")
            if not isinstance(month, str) or not _MONTH_RE.match(month):
                raise LedgerCorruptError(f"Reservation {rid!r} month invalid: {month!r}")
            minutes = _finite_nonnegative(rec.get("minutes"), f"reservation {rid}")
            if minutes <= 0:
                raise LedgerCorruptError(f"Reservation {rid!r} minutes must be positive")
            expires = rec.get("expires_at")
            if not isinstance(expires, str):
                raise LedgerCorruptError(f"Reservation {rid!r} expires_at missing")
            try:
                parsed = datetime.fromisoformat(expires)
            except ValueError:
                raise LedgerCorruptError(f"Reservation {rid!r} expires_at invalid")
            if parsed.tzinfo is None:
                raise LedgerCorruptError(f"Reservation {rid!r} expires_at needs timezone")
            checkpoint = _finite_nonnegative(
                rec.get("checkpoint_minutes", 0), f"reservation {rid} checkpoint")
            checkpoint_at = rec.get("checkpoint_at", "")
            if checkpoint_at:
                if not isinstance(checkpoint_at, str):
                    raise LedgerCorruptError(
                        f"Reservation {rid!r} checkpoint_at invalid")
                try:
                    parsed_cp = datetime.fromisoformat(checkpoint_at)
                except ValueError:
                    raise LedgerCorruptError(
                        f"Reservation {rid!r} checkpoint_at invalid")
                if parsed_cp.tzinfo is None:
                    raise LedgerCorruptError(
                        f"Reservation {rid!r} checkpoint_at needs timezone")
            clean_res[str(rid)] = {"month": month, "minutes": minutes,
                                   "expires_at": expires,
                                   "checkpoint_minutes": checkpoint,
                                   "checkpoint_at": checkpoint_at or ""}
        return {"version": 2, "months": clean_months, "reservations": clean_res}

    def _load_locked(self) -> dict:
        if self.ledger_path is None:
            return self._validate(copy.deepcopy(self._memory))
        try:
            return self._validate(read_json(self.ledger_path))
        except StoreCorruptError as exc:
            raise LedgerCorruptError(str(exc)) from exc

    def _save_locked(self, data) -> None:
        if self.ledger_path is None:
            self._memory = data
        else:
            atomic_write_json(self.ledger_path, data)

    def _locked(self):
        if self.ledger_path is None:
            return self._lock
        return file_lock(self.ledger_path)

    @staticmethod
    def _reconcile_expired(data, now, exclude_id=None) -> list:
        """Expire reservations; checkpointed usage counts, never vanishes.

        Returns [{"reservation_id", "month", "minutes_counted"}] for
        expired reservations whose checkpoint was charged to the month.
        ``exclude_id`` protects the caller's own reservation (settle()
        charges actual minutes itself; counting its checkpoint too
        would double-charge).
        """
        counted = []
        for rid, rec in list(data["reservations"].items()):
            if rid == exclude_id:
                continue
            if datetime.fromisoformat(rec["expires_at"]) <= now:
                checkpoint = float(rec.get("checkpoint_minutes") or 0)
                if checkpoint > 0:
                    month = rec["month"]
                    data["months"][month] = round(
                        data["months"].get(month, 0.0) + checkpoint, 3)
                    counted.append({"reservation_id": rid, "month": month,
                                    "minutes_counted": checkpoint})
                del data["reservations"][rid]
        return counted

    @classmethod
    def _prune_expired(cls, data, now, exclude_id=None) -> bool:
        return bool(cls._reconcile_expired(data, now, exclude_id))

    def _remaining_locked(self, data, month, exclude_reservation=None) -> float:
        used = data["months"].get(month, 0.0)
        reserved = sum(rec["minutes"] for rid, rec in data["reservations"].items()
                       if rec["month"] == month and rid != exclude_reservation)
        return max(0.0, self.max_monthly_minutes - used - reserved)

    def monthly_used(self, when=None) -> float:
        with self._locked():
            data = self._load_locked()
            return data["months"].get(self._month_key(when), 0.0)

    def remaining_monthly(self, when=None) -> float:
        """Minutes not used and not reserved by any live session."""
        now = when or datetime.now(timezone.utc)
        with self._locked():
            data = self._load_locked()
            self._prune_expired(data, now)
            return self._remaining_locked(data, self._month_key(now))

    def allowed_session_minutes(self, when=None) -> float:
        """min(remaining monthly, session cap) - the most a new session gets."""
        return min(self.remaining_monthly(when), self.max_session_minutes)

    def check_can_start(self, when=None) -> float:
        """Raise if no minutes remain (or ledger corrupt); return allowance."""
        allowed = self.allowed_session_minutes(when)
        if allowed <= 0:
            raise CostCapExceeded(
                f"Monthly cap of {self.max_monthly_minutes:g} minutes reached "
                "(used + reserved); refusing to start a paid session.")
        return allowed

    def reserve_session(self, when=None) -> Reservation:
        """Atomically reserve min(remaining, session cap) for this session."""
        now = when or datetime.now(timezone.utc)
        month = self._month_key(now)
        with self._locked():
            data = self._load_locked()
            self._prune_expired(data, now)
            if self._reservation is not None:
                raise CostCapExceeded("This guard already holds a reservation")
            allowed = min(self._remaining_locked(data, month),
                          self.max_session_minutes)
            if allowed <= 0:
                raise CostCapExceeded(
                    f"Monthly cap of {self.max_monthly_minutes:g} minutes reached "
                    "(used + reserved); refusing to start a paid session.")
            expires = now + timedelta(minutes=allowed + RESERVATION_GRACE_MINUTES)
            reservation = Reservation(uuid.uuid4().hex, round(allowed, 3), month,
                                      expires.isoformat(timespec="seconds"))
            data["reservations"][reservation.reservation_id] = {
                "month": month, "minutes": reservation.minutes,
                "expires_at": reservation.expires_at,
                "checkpoint_minutes": 0.0, "checkpoint_at": ""}
            self._save_locked(data)
            self._reservation = reservation
            return reservation

    def checkpoint(self, elapsed_minutes, when=None) -> float:
        """Persist elapsed usage into this reservation (crash safety).

        Monotonic: a smaller later value never lowers the checkpoint.
        Raises CostCapExceeded when there is no live reservation record
        to checkpoint into (already settled/reconciled) - fail closed
        rather than pretending usage is recorded.
        """
        elapsed = self._validate_minutes(elapsed_minutes)
        now = when or datetime.now(timezone.utc)
        if self._reservation is None:
            raise CostCapExceeded("No reservation to checkpoint")
        with self._locked():
            data = self._load_locked()
            rec = data["reservations"].get(self._reservation.reservation_id)
            if rec is None:
                raise CostCapExceeded(
                    "Reservation record missing; cannot checkpoint usage")
            value = round(max(float(rec.get("checkpoint_minutes") or 0),
                              elapsed), 3)
            rec["checkpoint_minutes"] = value
            rec["checkpoint_at"] = now.isoformat(timespec="seconds")
            self._save_locked(data)
            return value

    def reconcile_expired(self, when=None) -> list:
        """Startup reconcile: charge expired checkpointed reservations.

        Call on process start (and it also runs inside reserve/remaining)
        so a crashed session's spent minutes are counted, not discarded.
        Returns the list of charged reservations.
        """
        now = when or datetime.now(timezone.utc)
        own = self._reservation.reservation_id if self._reservation else None
        with self._locked():
            data = self._load_locked()
            counted = self._reconcile_expired(data, now, exclude_id=own)
            self._save_locked(data)
            return counted

    def settle(self, actual_minutes, when=None) -> float:
        """Charge actual minutes, release this guard's reservation.

        Actual usage is recorded truthfully even if it overran the
        reservation; the overrun raises CostCapExceeded after recording.
        """
        actual = self._validate_minutes(actual_minutes)
        now = when or datetime.now(timezone.utc)
        with self._locked():
            data = self._load_locked()
            own = self._reservation.reservation_id if self._reservation else None
            self._reconcile_expired(data, now, exclude_id=own)
            reservation, self._reservation = self._reservation, None
            month = reservation.month if reservation else self._month_key(now)
            if reservation:
                data["reservations"].pop(reservation.reservation_id, None)
            data["months"][month] = round(data["months"].get(month, 0.0) + actual, 3)
            self._save_locked(data)
            self._session_minutes = actual
            limit = reservation.minutes if reservation else self.max_session_minutes
            if actual > limit:
                raise CostCapExceeded(
                    f"Session used {actual:g} minutes, over its {limit:g}-minute "
                    "allowance; usage recorded, end the session now.")
            if data["months"][month] >= self.max_monthly_minutes:
                raise CostCapExceeded(
                    f"Monthly cap of {self.max_monthly_minutes:g} minutes reached; "
                    "end the session now.")
            return actual

    def release_reservation(self, when=None) -> None:
        """Cancel this guard's reservation without charging (never started)."""
        now = when or datetime.now(timezone.utc)
        with self._locked():
            data = self._load_locked()
            own = self._reservation.reservation_id if self._reservation else None
            self._reconcile_expired(data, now, exclude_id=own)
            if self._reservation:
                rec = data["reservations"].pop(
                    self._reservation.reservation_id, None)
                # A checkpoint proves minutes were spent; releasing must
                # not refund them even on the never-started path.
                checkpoint = float((rec or {}).get("checkpoint_minutes") or 0)
                if checkpoint > 0:
                    month = self._reservation.month
                    data["months"][month] = round(
                        data["months"].get(month, 0.0) + checkpoint, 3)
                self._reservation = None
            self._save_locked(data)

    @staticmethod
    def _validate_minutes(minutes) -> float:
        if isinstance(minutes, bool) or not isinstance(minutes, (int, float)) \
                or not math.isfinite(minutes) or minutes < 0:
            raise ValueError("minutes must be a finite non-negative number")
        return float(minutes)

    @property
    def session_limit_minutes(self) -> float:
        return self._reservation.minutes if self._reservation else self.max_session_minutes

    def check_session(self, elapsed_minutes) -> None:
        """Raise once elapsed reaches the reserved/session allowance."""
        elapsed = self._validate_minutes(elapsed_minutes)
        if elapsed >= self.session_limit_minutes:
            raise CostCapExceeded(
                f"Session allowance of {self.session_limit_minutes:g} minutes "
                "reached; end the session now.")

    def record_minutes(self, minutes: float, when=None) -> float:
        """Record usage incrementally; raise when a cap is crossed."""
        minutes = self._validate_minutes(minutes)
        now = when or datetime.now(timezone.utc)
        month = self._month_key(now)
        with self._locked():
            data = self._load_locked()
            self._prune_expired(data, now)
            data["months"][month] = round(data["months"].get(month, 0.0) + minutes, 3)
            self._save_locked(data)
            self._session_minutes += minutes
            if self._session_minutes >= self.session_limit_minutes:
                raise CostCapExceeded(
                    f"Session cap of {self.session_limit_minutes:g} minutes "
                    "reached; end the session now.")
            if data["months"][month] >= self.max_monthly_minutes:
                raise CostCapExceeded(
                    f"Monthly cap of {self.max_monthly_minutes:g} minutes "
                    "reached; end the session now.")
            return self._session_minutes

    @property
    def session_minutes(self) -> float:
        return self._session_minutes

    @property
    def reservation(self):
        return self._reservation
