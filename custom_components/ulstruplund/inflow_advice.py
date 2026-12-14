"""Advice on the inflow temperature, which is set by hand at the heat source.

Kept free of Home Assistant imports so it can be unit tested directly.
"""

from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from enum import StrEnum


class Advice(StrEnum):
    OK = "ok"
    RAISE = "raise"
    LOWER = "lower"


@dataclass(frozen=True)
class Sample:
    when: datetime
    # None while no valve is open: hardly any water flows then, and the inflow
    # sensor reads warmer than what reaches the floors
    inflow: float | None
    required: float


@dataclass
class InflowAdvisor:
    """Compares the inflow temperature with the one the floor loops require.

    Advises to raise it when it was below the requirement on average over the
    last RAISE_WINDOW, and to lower it when it was more than LOWER_MARGIN above
    on average over the last LOWER_WINDOW (and RAISE_WINDOW, so the advice
    doesn't return right after lowering it). Either advice stays until the
    inflow has been adjusted (average over RAISE_WINDOW), so it doesn't come
    and go with small fluctuations. The suggested inflow temperature is
    TARGET_MARGIN above the requirement.

    Only the inflow while a valve is open counts; without at least MIN_OPEN of
    a window with a valve open, the advice is kept as it is.
    """

    advice: Advice = Advice.OK
    samples: deque[Sample] = field(default_factory=deque)

    RAISE_WINDOW = timedelta(hours=1)
    LOWER_WINDOW = timedelta(hours=12)
    LOWER_MARGIN = 3.0
    TARGET_MARGIN = 1.0
    # Advice is withdrawn when the inflow is above the requirement by at least
    # RAISED, or less than LOWERED (averaged over RAISE_WINDOW)
    RAISED = 0.5
    LOWERED = 2.0
    # Fraction of a window that must have samples
    COVERAGE = 0.9
    # Fraction of a window that must have samples with a valve open
    MIN_OPEN = 0.1
    INTERVAL = timedelta(minutes=1)

    def add(self, sample: Sample) -> None:
        self.samples.append(sample)
        while self.samples and self.samples[0].when <= sample.when - self.LOWER_WINDOW:
            self.samples.popleft()

    def _window(self, now: datetime, window: timedelta) -> list[Sample] | None:
        samples = [s for s in self.samples if s.when > now - window]
        if len(samples) < self.COVERAGE * (window / self.INTERVAL):
            return None
        return samples

    def _inflow(self, now: datetime, window: timedelta) -> float | None:
        """Average inflow temperature with a valve open over a window."""
        if (samples := self._window(now, window)) is None:
            return None
        inflows = [s.inflow for s in samples if s.inflow is not None]
        if len(inflows) < self.MIN_OPEN * (window / self.INTERVAL):
            return None
        return sum(inflows) / len(inflows)

    def margin(self, now: datetime, window: timedelta) -> float | None:
        """Average inflow (with a valve open) minus required temperature."""
        if (inflow := self._inflow(now, window)) is None:
            return None
        samples = self._window(now, window) or []
        return inflow - sum(s.required for s in samples) / len(samples)

    def inflow(self, now: datetime) -> float | None:
        """Average inflow temperature with a valve open over RAISE_WINDOW."""
        return self._inflow(now, self.RAISE_WINDOW)

    def update(self, now: datetime) -> Advice:
        short = self.margin(now, self.RAISE_WINDOW)
        if short is None:
            return self.advice
        if short < 0:
            self.advice = Advice.RAISE
        elif self.advice == Advice.RAISE:
            if short >= self.RAISED:
                self.advice = Advice.OK
        elif self.advice == Advice.LOWER:
            if short < self.LOWERED:
                self.advice = Advice.OK
        elif (
            short > self.LOWER_MARGIN
            and (long := self.margin(now, self.LOWER_WINDOW)) is not None
            and long > self.LOWER_MARGIN
        ):
            self.advice = Advice.LOWER
        return self.advice
