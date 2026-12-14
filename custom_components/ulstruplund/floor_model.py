"""Floor heating model used to forecast the floor temperature.

Kept free of Home Assistant imports so it can be unit tested directly.

The floor is heated by the water in proportion to how much warmer the inflow
is than the floor, while the valve is open. That heat input is delayed by
dead_time and smoothed by a first-order lag. The floor loses heat to the room
in proportion to how much warmer it is than the room:

    dT/dt = heating_coefficient * x(t) - cooling_coefficient * (T - T_room)
    x = lag(u(t - dead_time)),  u = valve * max(T_inflow - T, 0)
"""

from bisect import bisect_right
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from itertools import pairwise
import math

STEP = timedelta(minutes=1)


@dataclass(frozen=True)
class FloorModel:
    dead_time: timedelta
    lag: timedelta
    # °C/h per °C the inflow is warmer than the floor, with the valve open
    heating_coefficient: float
    # °C/h per °C the floor is warmer than the room
    cooling_coefficient: float

    @property
    def horizon(self) -> timedelta:
        """How far ahead a valve change still affects the temperature noticeably."""
        return self.dead_time + 3 * self.lag

    @property
    def memory(self) -> timedelta:
        """How far back the valve history matters."""
        return self.dead_time + 6 * self.lag


class History[T]:
    """A value changing over time, e.g. valve open/closed or a temperature."""

    def __init__(self, changes: list[tuple[datetime, T]] | None = None) -> None:
        self._times: list[datetime] = []
        self._states: list[T] = []
        for when, value in changes or []:
            self.add(when, value)

    def add(self, when: datetime, value: T) -> None:
        if self._states and self._states[-1] == value:
            return
        if self._times and when < self._times[-1]:
            when = self._times[-1]
        self._times.append(when)
        self._states.append(value)

    def state_at(self, when: datetime) -> T | None:
        """Value at a time; before the first entry, assume the first value."""
        if not self._states:
            return None
        i = bisect_right(self._times, when)
        return self._states[max(i - 1, 0)]

    @property
    def first_change(self) -> datetime | None:
        return self._times[0] if self._times else None

    def values_between(self, start: datetime, end: datetime) -> list[T]:
        """Values in effect at some point in [start, end]."""
        i = max(bisect_right(self._times, start) - 1, 0)
        j = bisect_right(self._times, end)
        return self._states[i:j]

    @property
    def last_change(self) -> datetime | None:
        return self._times[-1] if self._times else None

    def prune(self, before: datetime) -> None:
        """Forget changes before a time, keeping the state at that time."""
        i = bisect_right(self._times, before) - 1
        if i > 0:
            del self._times[:i]
            del self._states[:i]

    def as_list(self) -> list[tuple[datetime, T]]:
        return list(zip(self._times, self._states))


type ValveHistory = History[bool]


def time_weighted_mean(
    history: History[float | None], start: datetime, end: datetime
) -> float | None:
    """Mean over [start, end], each value weighted by how long it was current.

    Unknown (None) values are left out; None if no value is known.
    """
    if end <= start:
        return history.state_at(end)
    total = seconds = 0.0
    t = start
    changes = history.as_list()
    for k, (_, value) in enumerate(changes):
        if k + 1 < len(changes) and changes[k + 1][0] <= start:
            continue
        until = min(changes[k + 1][0], end) if k + 1 < len(changes) else end
        if value is not None and until > t:
            total += value * (until - t).total_seconds()
            seconds += (until - t).total_seconds()
        t = max(t, until)
        if t >= end:
            break
    return total / seconds if seconds else None


@dataclass
class Measurements:
    """Measured history of the floor and the inputs to the model."""

    valves: History[bool] = field(default_factory=History)
    floor: History[float | None] = field(default_factory=History)
    inflow: History[float | None] = field(default_factory=History)
    room: History[float | None] = field(default_factory=History)

    def heat_input(self, when: datetime) -> float:
        """u: how much warmer the inflow was than the floor, if the valve was open."""
        if not self.valves.state_at(when):
            return 0.0
        inflow, floor = self.inflow.state_at(when), self.floor.state_at(when)
        if inflow is None or floor is None:
            return 0.0
        return max(inflow - floor, 0.0)

    def inflow_while_open(self, start: datetime, end: datetime) -> float | None:
        """Mean inflow temperature over the parts of [start, end] the valve was open.

        With the valves closed, hardly any water flows and the inflow sensor
        reads warmer than what reaches the floor when they are open.
        """
        times = sorted(
            {start, end}
            | {t for t, _ in self.valves.as_list() if start < t < end}
            | {t for t, _ in self.inflow.as_list() if start < t < end}
        )
        total = seconds = 0.0
        for t, until in pairwise(times):
            inflow = self.inflow.state_at(t)
            if self.valves.state_at(t) and inflow is not None:
                total += inflow * (until - t).total_seconds()
                seconds += (until - t).total_seconds()
        return total / seconds if seconds else None

    def effective_inflow(self, now: datetime, window: timedelta) -> float | None:
        """Inflow temperature the floor gets with the valve open.

        Averaged over the open periods in the last window, or else in all of
        the history; the plain mean over the window if the valve wasn't open.
        """
        if (inflow := self.inflow_while_open(now - window, now)) is not None:
            return inflow
        if (first := self.valves.first_change) is not None and (
            inflow := self.inflow_while_open(min(first, now - window), now)
        ) is not None:
            return inflow
        return time_weighted_mean(self.inflow, now - window, now)

    def prune(self, before: datetime) -> None:
        for history in (self.valves, self.floor, self.inflow, self.room):
            history.prune(before)


def _alpha(model: FloorModel) -> float:
    return 1 - math.exp(-STEP / model.lag) if model.lag > timedelta(0) else 1.0


def _settled_lag(model: FloorModel, measured: Measurements, start: datetime) -> float:
    """Lag state just before the heat input at start - dead_time reaches the floor."""
    alpha = _alpha(model)
    t = start - model.dead_time - 6 * model.lag
    x = measured.heat_input(t)
    while t < start - model.dead_time:
        x += alpha * (measured.heat_input(t) - x)
        t += STEP
    return x


def lagged_heat(
    model: FloorModel, measured: Measurements, start: datetime, end: datetime
) -> list[float]:
    """Delayed and smoothed measured heat input x for each STEP in [start, end)."""
    alpha = _alpha(model)
    x = _settled_lag(model, measured, start)
    out = []
    t = start - model.dead_time
    while t < end - model.dead_time:
        x += alpha * (measured.heat_input(t) - x)
        out.append(x)
        t += STEP
    return out


def forecast(
    model: FloorModel,
    measured: Measurements,
    now: datetime,
    floor_temp: float,
    inflow_temp: float,
    room_temp: float,
    assume_open: bool,
) -> tuple[float, float]:
    """Return (min, max) of the floor temperature from now until model.horizon.

    Assumes the valve is open/closed from now on, with the inflow and room
    temperatures staying as given, and accounts for the heat already on its
    way due to earlier valve states.
    """
    alpha = _alpha(model)
    step_h = STEP / timedelta(hours=1)
    dead_steps = model.dead_time // STEP
    x = _settled_lag(model, measured, now)
    # Predicted floor temperature at now + i * STEP
    predicted = [floor_temp]
    temp = low = high = floor_temp
    for i in range(model.horizon // STEP):
        if i < dead_steps:
            u = measured.heat_input(now + (i - dead_steps) * STEP)
        elif assume_open:
            u = max(inflow_temp - predicted[i - dead_steps], 0.0)
        else:
            u = 0.0
        x += alpha * (u - x)
        temp += (
            model.heating_coefficient * x
            - model.cooling_coefficient * (temp - room_temp)
        ) * step_h
        predicted.append(temp)
        low = min(low, temp)
        high = max(high, temp)
    return low, high


@dataclass
class RateEstimator:
    """Online estimate of a model's heating and cooling coefficients.

    Every sample compares the floor temperature change over a window with the
    heat that reached the floor in it according to the model (measured heat
    input delayed and lagged) and the heat lost to the room:

        delta_temp = heating_coefficient * heat - cooling_coefficient * loss

    with heat the sum of x, and loss the sum of floor minus room temperature,
    over the window (°C·h). The coefficients are updated with a Kalman filter.
    They drift slowly (e.g. with the weather), modelled as a random walk.
    Estimates are kept within 0.5-2 times the configured coefficients.
    """

    initial: FloorModel
    heating_coefficient: float = field(init=False)
    cooling_coefficient: float = field(init=False)
    # Covariance of (heating_coefficient, cooling_coefficient)
    p: list[list[float]] = field(init=False)

    # Window and interval between samples
    WINDOW = timedelta(hours=2)
    INTERVAL = timedelta(minutes=30)
    # Initial uncertainty and drift per sample, relative to the configured
    # coefficients, and sample noise (°C)
    INITIAL_STD = 0.2
    DRIFT_STD = 0.01
    NOISE_STD = 0.1
    # Saved estimates with another version are discarded. Version 2: before
    # the valves were closed on cold inflow, heat outages with open valves
    # pulled the heating rate estimates down to their minimum. Version 3:
    # coefficients of the inflow-temperature model instead of rates.
    VERSION = 3

    def __post_init__(self) -> None:
        self.reset()

    @property
    def _scale(self) -> tuple[float, float]:
        return self.initial.heating_coefficient, self.initial.cooling_coefficient

    def reset(self) -> None:
        self.heating_coefficient, self.cooling_coefficient = self._scale
        g, c = self._scale
        self.p = [[(self.INITIAL_STD * g) ** 2, 0.0], [0.0, (self.INITIAL_STD * c) ** 2]]

    @property
    def model(self) -> FloorModel:
        return replace(
            self.initial,
            heating_coefficient=self.heating_coefficient,
            cooling_coefficient=self.cooling_coefficient,
        )

    def sample(self, measured: Measurements, now: datetime) -> bool:
        """Update from the window ending now; return whether there was enough data."""
        start = now - self.WINDOW
        first_valve = measured.valves.first_change
        if first_valve is None or first_valve > start - self.initial.memory:
            return False
        temps = (measured.floor, measured.inflow, measured.room)
        for history in temps:
            first = history.first_change
            if first is None or first > start:
                return False
            if any(t is None for t in history.values_between(start, now)):
                return False
        step_h = STEP / timedelta(hours=1)
        heat = sum(lagged_heat(self.initial, measured, start, now)) * step_h
        loss = 0.0
        t = start
        while t < now:
            loss += (measured.floor.state_at(t) - measured.room.state_at(t)) * step_h  # type: ignore[operator]
            t += STEP
        delta = measured.floor.state_at(now) - measured.floor.state_at(start)  # type: ignore[operator]
        self.update(delta, heat, loss)
        return True

    def update(self, delta_temp: float, heat: float, loss: float) -> None:
        """Kalman filter update with delta_temp = G * heat - C * loss."""
        p = self.p
        g0, c0 = self._scale
        p = [
            [p[0][0] + (self.DRIFT_STD * g0) ** 2, p[0][1]],
            [p[1][0], p[1][1] + (self.DRIFT_STD * c0) ** 2],
        ]
        h = (heat, -loss)
        ph = (p[0][0] * h[0] + p[0][1] * h[1], p[1][0] * h[0] + p[1][1] * h[1])
        s = h[0] * ph[0] + h[1] * ph[1] + self.NOISE_STD**2
        k = (ph[0] / s, ph[1] / s)
        error = delta_temp - (
            self.heating_coefficient * heat - self.cooling_coefficient * loss
        )
        self.heating_coefficient = _clamp(self.heating_coefficient + k[0] * error, g0)
        self.cooling_coefficient = _clamp(self.cooling_coefficient + k[1] * error, c0)
        self.p = [
            [p[0][0] - k[0] * ph[0], p[0][1] - k[0] * ph[1]],
            [p[1][0] - k[1] * ph[0], p[1][1] - k[1] * ph[1]],
        ]

    def as_dict(self) -> dict:
        return {
            "version": self.VERSION,
            "initial": list(self._scale),
            "coefficients": [self.heating_coefficient, self.cooling_coefficient],
            "p": self.p,
        }

    def restore(self, data: dict) -> None:
        """Restore saved state, unless the configured coefficients have changed since."""
        if data.get("version") != self.VERSION:
            return
        if data.get("initial") != list(self._scale):
            return
        self.heating_coefficient, self.cooling_coefficient = data["coefficients"]
        self.p = data["p"]


def _clamp(value: float, initial: float) -> float:
    return min(max(value, initial / 2), initial * 2)


def required_inflow(
    model: FloorModel, setpoint: float, room_temp: float, duty: float
) -> float:
    """Inflow temperature at which the valve must be open duty of the time.

    In steady state, the heat from the water balances the heat lost to the
    room: duty * heating_coefficient * (inflow - setpoint) =
    cooling_coefficient * (setpoint - room).
    """
    loss = model.cooling_coefficient * (setpoint - room_temp)
    return setpoint + loss / (duty * model.heating_coefficient)
