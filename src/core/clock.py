"""Seam 1: Abstract Clock interface (F10).

All business modules MUST obtain current UTC time through an injected `Clock`
instance instead of calling `datetime.now()` directly, enabling deterministic
unit tests and zero-rewrite historical event-driven backtesting.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from datetime import date, datetime, timedelta, timezone


class Clock(ABC):
    """Abstract UTC clock contract."""

    @abstractmethod
    def now_utc(self) -> datetime:
        """Return timezone-aware UTC datetime."""

    def today_utc(self) -> date:
        """Return current UTC calendar date."""
        return self.now_utc().date()


class SystemClock(Clock):
    """Production wall-clock returning timezone-aware UTC timestamps."""

    def now_utc(self) -> datetime:
        return datetime.now(timezone.utc)


class SimulatedClock(Clock):
    """Deterministic controllable clock for unit tests and historical backtests."""

    def __init__(self, initial_utc: datetime):
        if initial_utc.tzinfo is None:
            initial_utc = initial_utc.replace(tzinfo=timezone.utc)
        self._current_utc = initial_utc.astimezone(timezone.utc)

    def now_utc(self) -> datetime:
        return self._current_utc

    def set_utc(self, new_utc: datetime) -> None:
        if new_utc.tzinfo is None:
            new_utc = new_utc.replace(tzinfo=timezone.utc)
        self._current_utc = new_utc.astimezone(timezone.utc)

    def advance(self, delta: timedelta | None = None, **kwargs: float) -> datetime:
        step = delta if delta is not None else timedelta(**kwargs)
        self._current_utc = self._current_utc + step
        return self._current_utc
