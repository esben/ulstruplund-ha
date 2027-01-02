"""Room heating logic: radiator valve positions from the room temperature.

Kept free of Home Assistant imports so it can be unit tested directly.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum

# A reported valve position this close to the last written one is not an
# override (%)
OVERRIDE_TOLERANCE = 2
# Reports this soon after a write may still show the position from before it
ACK_WINDOW = timedelta(minutes=2)
# After a TRV comes back (e.g. a battery change, which also makes it
# recalibrate), its reports are not taken as an override for this long
COME_BACK_GRACE = timedelta(minutes=10)
# The PI controller integrates over at most this long, e.g. after a pause
MAX_STEP = timedelta(minutes=5)


class Reason(StrEnum):
    """What the radiator loop is doing (exposed as an attribute)."""

    OFF = "off"
    ROOM_SENSOR_UNAVAILABLE_WAITING = "room_sensor_unavailable_waiting"
    ROOM_SENSOR_UNAVAILABLE = "room_sensor_unavailable"
    HEAT_SOURCE_LOW = "heat_source_low"
    CONTROLLING = "controlling"


@dataclass(frozen=True)
class DraughtSettings:
    """When and how much the radiators stay open against draught."""

    # No draught minimum at or above this outdoor temperature (°C)
    off_temp: float = 15.0
    # The configured draught minimum applies at this outdoor temperature (°C)
    ref_temp: float = 0.0
    # ... and this wind speed (m/s)
    ref_wind: float = 5.0
    # Highest draught minimum (%)
    cap: float = 30.0


def draught_factor(outdoor_temp: float, wind_speed: float, settings: DraughtSettings) -> float:
    """How much of the configured draught minimum applies, 1 at the reference.

    Grows linearly as it gets colder than off_temp, and with the wind speed.
    """

    def draught(temp: float, wind: float) -> float:
        return max(0.0, settings.off_temp - temp) * (1 + max(0.0, wind) / settings.ref_wind)

    return draught(outdoor_temp, wind_speed) / draught(settings.ref_temp, settings.ref_wind)


def draught_minimum(draught_min: float, factor: float, settings: DraughtSettings) -> float:
    """Minimum valve position (%) for a radiator's configured draught minimum."""
    return min(draught_min * factor, settings.cap)


class PiController:
    """PI controller giving a heat demand of 0-maximum % from the room temperature.

    The integral is not increased while the demand is at the maximum, and not
    decreased while it is at 0 %, so the loop does not keep owing heat or cold
    after it has been saturated.
    """

    def __init__(
        self, kp: float, integral_time: timedelta, maximum: float = 100.0
    ) -> None:
        self.kp = kp
        self.integral_time = integral_time
        self.maximum = maximum
        self.integral = 0.0
        self.demand = 0.0

    def update(self, error: float, dt: timedelta) -> float:
        """Advance by dt with error = target - room; return the demand (%)."""
        dt = min(max(dt, timedelta(0)), MAX_STEP)
        proportional = self.kp * error
        integral = self.integral + self.kp * error * (dt / self.integral_time)
        output = proportional + integral
        if not ((output > self.maximum and error > 0) or (output < 0 and error < 0)):
            self.integral = min(max(integral, 0.0), self.maximum)
        self.demand = min(max(proportional + self.integral, 0.0), self.maximum)
        return self.demand

    def as_dict(self) -> dict:
        return {"integral": self.integral}

    def restore(self, data: dict) -> None:
        if (integral := data.get("integral")) is not None:
            self.integral = min(max(float(integral), 0.0), self.maximum)


@dataclass
class TrvTracker:
    """What has been written to a TRV, and whether it is overridden by hand.

    A position set with the knob or in the UI is a wish for that radiator: it
    is kept until override_until, and the controller does not write the TRV's
    position until then.
    """

    last_written: int | None = None
    last_write: datetime | None = None
    last_reported: int | None = None
    override_until: datetime | None = None
    ignore_until: datetime | None = None

    def reported(self, position: int, now: datetime, override_duration: timedelta) -> bool:
        """Handle a position reported by the TRV; return whether it is an override."""
        previous, self.last_reported = self.last_reported, position
        if self.ignore_until is not None and now < self.ignore_until:
            return False
        if self.last_write is not None and now - self.last_write < ACK_WINDOW:
            return False
        if self.overridden(now):
            # Turning the knob again restarts the override
            if previous is not None and position != previous:
                self.override_until = now + override_duration
                return True
            return False
        if (
            self.last_written is not None
            and abs(position - self.last_written) > OVERRIDE_TOLERANCE
        ):
            self.override_until = now + override_duration
            return True
        return False

    def overridden(self, now: datetime) -> bool:
        return self.override_until is not None and now < self.override_until

    def next_write(
        self,
        target: int,
        minimum: int,
        now: datetime,
        deadband: int,
        min_interval: timedelta,
    ) -> int | None:
        """Position to write now, or None to leave the TRV as it is.

        Small changes are left out and writes are spaced out to save the
        TRV's battery, except when going to or from the minimum, and when the
        TRV is below its minimum.
        """
        if self.overridden(now):
            return None
        if self.override_until is not None:
            # The override has ended: take over again
            self.override_until = None
            self.last_written = None
        if self.last_written is None:
            return target
        if target == self.last_written:
            return None
        if self.last_written < minimum:
            return target
        if (target <= minimum) != (self.last_written <= minimum):
            return target
        if abs(target - self.last_written) < deadband:
            return None
        if self.last_write is not None and now - self.last_write < min_interval:
            return None
        return target

    def written(self, position: int, now: datetime) -> None:
        self.last_written = position
        self.last_write = now

    def came_back(self, now: datetime) -> None:
        """The TRV was unavailable or out of manual mode: write it again."""
        self.last_written = None
        self.last_write = None
        self.ignore_until = now + COME_BACK_GRACE

    def as_dict(self) -> dict:
        return {
            "override_until": self.override_until.isoformat()
            if self.override_until
            else None
        }


class FloorReason(StrEnum):
    """What the floor loop did last (exposed as an attribute)."""

    WAITING = "waiting"
    RAISE = "raise"
    LOWER = "lower"
    KEEP = "keep"
    AT_MAX = "at_max"
    AT_COMFORT_MIN = "at_comfort_min"
    COMFORT_MIN_RAISED = "comfort_min_raised"
    HEAT_SOURCE_LOW = "heat_source_low"


@dataclass(frozen=True)
class FloorSettings:
    """How the floor setpoint follows the radiators."""

    # Floor setpoint change per step (°C)
    step: float = 0.2
    # Raise the floor when the radiators' average excess over their minimum
    # is above this (%)
    raise_above: float = 15.0
    # Lower the floor when the room is this much above target (°C) ...
    lower_margin: float = 0.3
    # ... and the radiators' average excess is below this (%), i.e. they are
    # at their minimum
    at_minimum_below: float = 1.0


def floor_decision(
    *,
    setpoint: float,
    comfort_min: float,
    maximum: float,
    excess: float,
    room_temp: float,
    target: float,
    settings: FloorSettings,
) -> tuple[float, FloorReason]:
    """Next floor setpoint from the averages over the last interval.

    The floor is the preferred heat source: when the radiators keep working
    above their minimum, the floor is raised; when they are at their minimum
    and the room is still too warm, the floor is lowered, but never below the
    comfort minimum.
    """
    if excess > settings.raise_above:
        if setpoint >= maximum:
            return maximum, FloorReason.AT_MAX
        return round(min(setpoint + settings.step, maximum), 2), FloorReason.RAISE
    if excess < settings.at_minimum_below and room_temp > target + settings.lower_margin:
        if setpoint <= comfort_min:
            return comfort_min, FloorReason.AT_COMFORT_MIN
        return round(max(setpoint - settings.step, comfort_min), 2), FloorReason.LOWER
    return setpoint, FloorReason.KEEP
