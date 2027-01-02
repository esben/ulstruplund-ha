"""Tell from the boiler's values when its pellet magazine has run empty.

As the magazine runs empty, less and less fuel reaches the burner. The boiler
makes up for it by feeding ever longer pulses at full output, but the flue gas
oxygen rises, as less burns. Once the boiler has cooled below its minimum
temperature, it stops and shows "Min temp, Stop".

In normal running (16 December 2026 to 1 January 2027), the hourly means of
the feed pulse stayed below 0.7 s and the oxygen below 12 %, with single
readings up to about 1.4 s and 15-minute medians below 1.0 s. When the magazine ran empty on 2 January 2027,
both were past 1.5 s and 13 % at about 04:05, the boiler temperature started
to fall at about 05:30, and the boiler stopped a few hours later.

Running at full output on pellets looks the opposite way: the oxygen falls
as the output rises (about 8 % at 70-79 % output, about 5 % extrapolated to
100 %), and the pulse rises only slowly (at most 0.93 s at 70-79 % output,
about 1.1 s extrapolated to 100 %). Only normal running counts, as the start
after a refill, with the fire not yet going, may also look like burning out.
"""

from __future__ import annotations

from collections import deque
from datetime import datetime, timedelta
from statistics import median

# Readings are judged by their median over this window, so single misreads
# and short spikes do not count.
WINDOW = timedelta(minutes=15)
MIN_READINGS = 5
EMPTY_FEED_PULSE = 1.5
EMPTY_OXYGEN = 13.0
# Back to normal: seen running, and never stopped, over the window, with
# normal pulses. The oxygen varies too much in normal running to tell
# (15-minute medians up to 14.6 %).
# Pause is running too, holding back when there is little demand.
RUNNING_STATES = ("Træpiller Drift", "Træpiller Pause")
NORMAL_FEED_PULSE = 1.0
STOPPED_STATES = ("Min temp, Stop",)


class PelletMonitor:
    """Decides from the boiler's values whether its magazine needs a refill.

    Once on, it stays on until the boiler is seen running normally again, as
    an emptying boiler also goes through stretches where the pulse cannot be
    read.
    """

    def __init__(self) -> None:
        self._times: deque[datetime] = deque()
        self._states: deque[str | None] = deque()
        self._pulses: deque[float | None] = deque()
        self._oxygen: deque[float | None] = deque()
        self.empty = False
        self.since: datetime | None = None
        self.reason: str | None = None

    def update(
        self,
        now: datetime,
        state: str | None,
        feed_pulse: float | None,
        oxygen: float | None,
    ) -> bool:
        """Add the latest values read; returns whether empty changed."""
        self._times.append(now)
        self._states.append(state)
        self._pulses.append(feed_pulse)
        self._oxygen.append(oxygen)
        while now - self._times[0] > WINDOW:
            for readings in (self._times, self._states, self._pulses, self._oxygen):
                readings.popleft()
        pulse = _median(self._pulses)
        o2 = _median(self._oxygen)

        was = self.empty
        if state in STOPPED_STATES:
            self._set(now, "stopped")
        elif (
            self._running() >= MIN_READINGS
            and pulse is not None
            and o2 is not None
            and pulse >= EMPTY_FEED_PULSE
            and o2 >= EMPTY_OXYGEN
        ):
            self._set(now, "burning_out")
        elif (
            self.empty
            and self._running() >= MIN_READINGS
            and not any(s in STOPPED_STATES for s in self._states)
            and pulse is not None
            and pulse < NORMAL_FEED_PULSE
        ):
            self.empty = False
            self.since = self.reason = None
        return self.empty != was

    def _running(self) -> int:
        """The number of readings in the window where it was running."""
        return sum(state in RUNNING_STATES for state in self._states)

    def _set(self, now: datetime, reason: str) -> None:
        if not self.empty:
            self.empty = True
            self.since = now
        self.reason = reason


def _median(readings: deque[float | None]) -> float | None:
    """The median of the values read, if there are enough of them."""
    values = [v for v in readings if v is not None]
    if len(values) < MIN_READINGS:
        return None
    return median(values)
