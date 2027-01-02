"""Estimate how much is left in the boiler's pellet magazine.

The feeder screw runs for the feed pulse every cycle, so the pellets fed are
taken to be in proportion to the feed pulse integrated over time, in pulse
seconds times hours. Nothing tells how much that is in kilograms, nor how
much the magazine holds: the magazine is taken to be filled to the same
level every time, and what it holds is learned from a magazine run empty, as
what was fed from the refill until then.
"""

from __future__ import annotations

from collections import deque
from datetime import datetime, timedelta
from statistics import median
from typing import Any

from homeassistant.util import dt as dt_util

# Shown while the magazine's lid is open, as when refilling.
REFILL_STATE = "FEJL: Sikkerhed"
# The feed pulse last read is taken to hold for this long; over longer gaps,
# the average rate is taken.
HOLD_PULSE = timedelta(minutes=10)
# The rate the magazine empties at is the average over this long.
RATE_WINDOW = timedelta(hours=24)
# The rate is not known until it has been followed for this long.
MIN_RATE_WINDOW = timedelta(hours=3)
# Warn when the magazine is expected to run empty within this long.
WARN_BEFORE = timedelta(hours=24)
# What the magazine holds is the median of this many times it ran empty.
CAPACITIES = 3


class PelletLevel:
    """Follows the pellets fed since the magazine was last refilled."""

    def __init__(self) -> None:
        # Pellets fed in all, and when it was last added to.
        self.total = 0.0
        self._time: datetime | None = None
        self._pulse: float | None = None
        self._pulse_time: datetime | None = None
        # The total at times over the last day, for the rate.
        self._history: deque[tuple[datetime, float]] = deque()
        self.refilled: datetime | None = None
        # The total when refilled.
        self._refill_total = 0.0
        self.capacities: list[float] = []
        # Whether it ran empty since the refill: it is learned from once.
        self._ran_empty = False
        self.warn = False

    @property
    def used(self) -> float | None:
        """Pellets fed since the refill."""
        if self.refilled is None:
            return None
        return self.total - self._refill_total

    @property
    def capacity(self) -> float | None:
        """What the magazine holds."""
        return median(self.capacities) if self.capacities else None

    @property
    def rate(self) -> float | None:
        """The average rate pellets were fed at, per hour."""
        if not self._history or self._time is None:
            return None
        start, total = self._history[0]
        hours = (self._time - start).total_seconds() / 3600
        if hours < MIN_RATE_WINDOW.total_seconds() / 3600:
            return None
        return (self.total - total) / hours

    @property
    def level(self) -> float | None:
        """The fraction left, from 0 to 1."""
        if (used := self.used) is None or (capacity := self.capacity) is None:
            return None
        return min(max(1 - used / capacity, 0.0), 1.0)

    @property
    def empty_at(self) -> datetime | None:
        """When the magazine is expected to run empty."""
        if (
            (used := self.used) is None
            or (capacity := self.capacity) is None
            or not (rate := self.rate)
            or self._time is None
        ):
            return None
        hours = max(capacity - used, 0.0) / rate
        return self._time + timedelta(hours=hours)

    def update(
        self, now: datetime, state: str | None, feed_pulse: float | None, empty: bool
    ) -> bool:
        """Add the latest values read, and whether the refill sensor says the
        magazine has run empty. Returns whether warn changed."""
        self._add(now)
        if feed_pulse is not None:
            self._pulse = feed_pulse
            self._pulse_time = now
        was = self.warn
        if state == REFILL_STATE:
            self.refill(now)
        elif empty:
            if not self._ran_empty and (used := self.used) is not None and used > 0:
                self.capacities = [*self.capacities, used][-CAPACITIES:]
            self._ran_empty = True
        if not self.warn and (empty_at := self.empty_at) is not None:
            self.warn = empty_at - now <= WARN_BEFORE
        return self.warn != was

    def refill(self, now: datetime) -> None:
        """The magazine was refilled. It stays open for minutes, so this is
        called again and again: the refill is taken to be the last time."""
        self._add(now)
        self.refilled = now
        self._refill_total = self.total
        self._ran_empty = False
        self.warn = False

    def _add(self, now: datetime) -> None:
        """Add what was fed since the last time."""
        if self._time is not None and now > self._time:
            hours = (now - self._time).total_seconds() / 3600
            if (
                self._pulse is not None
                and self._pulse_time is not None
                and now - self._pulse_time <= HOLD_PULSE
            ):
                self.total += self._pulse * hours
            elif (rate := self.rate) is not None:
                self.total += rate * hours
        if self._time is None or now > self._time:
            self._time = now
        if not self._history or now - self._history[-1][0] >= timedelta(hours=1):
            self._history.append((now, self.total))
        while len(self._history) > 1 and now - self._history[1][0] >= RATE_WINDOW:
            self._history.popleft()

    def as_dict(self) -> dict[str, Any]:
        """The state to store across restarts."""
        return {
            "total": self.total,
            "time": _iso(self._time),
            "history": [[_iso(t), total] for t, total in self._history],
            "refilled": _iso(self.refilled),
            "refill_total": self._refill_total,
            "capacities": self.capacities,
            "ran_empty": self._ran_empty,
            "warn": self.warn,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> PelletLevel:
        """Restore the state stored by as_dict."""
        level = cls()
        level.total = float(data.get("total", 0.0))
        level._time = _parse(data.get("time"))
        level._history = deque(
            (t, float(total))
            for s, total in data.get("history", [])
            if (t := _parse(s)) is not None
        )
        level.refilled = _parse(data.get("refilled"))
        level._refill_total = float(data.get("refill_total", 0.0))
        level.capacities = [float(c) for c in data.get("capacities", [])]
        level._ran_empty = bool(data.get("ran_empty", False))
        level.warn = bool(data.get("warn", False))
        return level


def _iso(time: datetime | None) -> str | None:
    return time.isoformat() if time is not None else None


def _parse(value: str | None) -> datetime | None:
    return dt_util.parse_datetime(value) if value else None
