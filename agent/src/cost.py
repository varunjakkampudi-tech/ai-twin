"""Cost caps: hard session and monthly minute limits, enforced in code.

Monthly usage is persisted to a small JSON ledger so restarts cannot reset
the cap. The guard never bills anything; it only refuses/ends sessions.
"""
from __future__ import annotations

import json
import threading
from datetime import datetime, timezone
from pathlib import Path


class CostCapExceeded(RuntimeError):
    pass


class CostGuard:
    def __init__(self, max_session_minutes=60, max_monthly_minutes=200, ledger_path=None):
        if max_session_minutes <= 0 or max_monthly_minutes <= 0:
            raise ValueError("Minute caps must be positive")
        self.max_session_minutes = max_session_minutes
        self.max_monthly_minutes = max_monthly_minutes
        self.ledger_path = Path(ledger_path) if ledger_path else None
        self._lock = threading.Lock()
        self._session_minutes = 0.0

    @staticmethod
    def _month_key(when=None):
        when = when or datetime.now(timezone.utc)
        return when.strftime("%Y-%m")

    def monthly_used(self, when=None) -> float:
        if not self.ledger_path or not self.ledger_path.exists():
            return 0.0
        try:
            data = json.loads(self.ledger_path.read_text(encoding="utf-8"))
        except (ValueError, OSError):
            return 0.0
        return float(data.get(self._month_key(when), 0.0))

    def remaining_monthly(self, when=None) -> float:
        return max(0.0, self.max_monthly_minutes - self.monthly_used(when))

    def check_can_start(self, when=None) -> None:
        if self.remaining_monthly(when) <= 0:
            raise CostCapExceeded(
                f"Monthly cap of {self.max_monthly_minutes} minutes reached; "
                "refusing to start a paid session."
            )

    def record_minutes(self, minutes: float, when=None) -> float:
        """Record usage; raise when a cap is crossed (caller ends session)."""
        if minutes < 0:
            raise ValueError("minutes cannot be negative")
        with self._lock:
            self._session_minutes += minutes
            if self.ledger_path:
                self.ledger_path.parent.mkdir(parents=True, exist_ok=True)
                data = {}
                if self.ledger_path.exists():
                    try:
                        data = json.loads(self.ledger_path.read_text(encoding="utf-8"))
                    except ValueError:
                        data = {}
                key = self._month_key(when)
                data[key] = round(float(data.get(key, 0.0)) + minutes, 3)
                self.ledger_path.write_text(json.dumps(data, indent=2), encoding="utf-8")
            if self._session_minutes >= self.max_session_minutes:
                raise CostCapExceeded(
                    f"Session cap of {self.max_session_minutes} minutes reached; end the session now."
                )
            if self.monthly_used(when) >= self.max_monthly_minutes:
                raise CostCapExceeded(
                    f"Monthly cap of {self.max_monthly_minutes} minutes reached; end the session now."
                )
            return self._session_minutes

    @property
    def session_minutes(self) -> float:
        return self._session_minutes
