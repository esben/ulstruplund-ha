"""Tests for the room heating logic."""

from datetime import UTC, datetime, timedelta

import pytest

from custom_components.ulstruplund.room_control import (
    COME_BACK_GRACE,
    DraughtSettings,
    FloorReason,
    FloorSettings,
    PiController,
    TrvTracker,
    draught_factor,
    draught_minimum,
    floor_decision,
)

T0 = datetime(2026, 12, 29, 12, 0, tzinfo=UTC)
MIN = timedelta(minutes=1)
OVERRIDE = timedelta(hours=2)
SETTINGS = DraughtSettings()


def test_draught_factor_is_one_at_reference():
    assert draught_factor(0.0, 5.0, SETTINGS) == pytest.approx(1.0)


def test_draught_factor_doubles_colder_or_windier():
    assert draught_factor(-15.0, 5.0, SETTINGS) == pytest.approx(2.0)
    assert draught_factor(0.0, 15.0, SETTINGS) == pytest.approx(2.0)


def test_draught_factor_example():
    # 29 December: 5.3 °C and 4.7 m/s
    assert draught_factor(5.3, 4.7, SETTINGS) == pytest.approx(0.627, abs=0.001)


def test_no_draught_when_mild():
    assert draught_factor(15.0, 10.0, SETTINGS) == 0.0
    assert draught_factor(20.0, 10.0, SETTINGS) == 0.0


def test_draught_minimum_is_capped():
    assert draught_minimum(8, 0.627, SETTINGS) == pytest.approx(5.0, abs=0.02)
    assert draught_minimum(20, 2.0, SETTINGS) == 30.0
    assert draught_minimum(0, 2.0, SETTINGS) == 0.0


def test_pi_proportional_and_integral():
    pi = PiController(kp=20, integral_time=timedelta(hours=1))
    assert pi.update(1.0, timedelta(0)) == pytest.approx(20.0)
    # The integral adds kp per hour per °C
    for _ in range(60):
        pi.update(1.0, MIN)
    assert pi.integral == pytest.approx(20.0)
    assert pi.demand == pytest.approx(40.0)


def test_pi_demand_is_clamped():
    pi = PiController(kp=20, integral_time=timedelta(hours=1))
    assert pi.update(10.0, MIN) == 100.0
    assert pi.update(-1.0, MIN) == 0.0


def test_pi_anti_windup():
    pi = PiController(kp=20, integral_time=timedelta(hours=1))
    # Far below target for hours: saturated, so the integral stops growing
    for _ in range(600):
        pi.update(6.0, MIN)
    assert pi.integral < 1.0
    # Above target with the integral at 0: it does not go negative
    for _ in range(600):
        pi.update(-1.0, MIN)
    assert pi.integral == 0.0
    assert pi.update(0.5, timedelta(0)) == pytest.approx(10.0)


def test_pi_step_is_limited():
    pi = PiController(kp=20, integral_time=timedelta(hours=1))
    pi.update(1.0, timedelta(hours=5))
    assert pi.integral == pytest.approx(20 * 5 / 60)


def test_pi_restore():
    pi = PiController(kp=20, integral_time=timedelta(hours=1))
    pi.restore({"integral": 12.5})
    assert pi.integral == 12.5
    pi.restore({"integral": 500})
    assert pi.integral == 100.0


def write(tracker: TrvTracker, target: int, now: datetime, minimum: int = 0) -> int | None:
    position = tracker.next_write(target, minimum, now, 5, timedelta(minutes=5))
    if position is not None:
        tracker.written(position, now)
    return position


def test_first_write_is_immediate():
    tracker = TrvTracker()
    assert write(tracker, 12, T0) == 12
    assert write(tracker, 12, T0 + MIN) is None


def test_small_changes_are_left_out():
    tracker = TrvTracker()
    write(tracker, 12, T0)
    assert write(tracker, 15, T0 + 10 * MIN) is None
    assert write(tracker, 17, T0 + 10 * MIN) == 17


def test_writes_are_spaced_out():
    tracker = TrvTracker()
    write(tracker, 12, T0)
    assert write(tracker, 30, T0 + 4 * MIN) is None
    assert write(tracker, 30, T0 + 5 * MIN) == 30


def test_going_to_and_from_minimum_is_immediate():
    tracker = TrvTracker()
    write(tracker, 12, T0, minimum=8)
    assert write(tracker, 8, T0 + MIN, minimum=8) == 8
    assert write(tracker, 10, T0 + 2 * MIN, minimum=8) == 10


def test_below_minimum_is_corrected_immediately():
    tracker = TrvTracker()
    write(tracker, 5, T0, minimum=5)
    # Colder: the minimum rises by less than the deadband
    assert write(tracker, 8, T0 + MIN, minimum=8) == 8


def test_override_by_hand():
    tracker = TrvTracker()
    write(tracker, 10, T0)
    # Our own write acknowledged
    assert not tracker.reported(10, T0 + 0.1 * MIN, OVERRIDE)
    # Within the tolerance: not an override
    assert not tracker.reported(12, T0 + 10 * MIN, OVERRIDE)
    assert tracker.reported(30, T0 + 11 * MIN, OVERRIDE)
    assert tracker.overridden(T0 + 11 * MIN)
    assert write(tracker, 50, T0 + 20 * MIN) is None
    # Turned again: the override restarts
    assert tracker.reported(40, T0 + 60 * MIN, OVERRIDE)
    assert write(tracker, 50, T0 + 60 * MIN + OVERRIDE - MIN) is None
    # Ended: the controller writes again, even the old position
    assert write(tracker, 10, T0 + 60 * MIN + OVERRIDE) == 10


def test_report_soon_after_write_is_not_override():
    tracker = TrvTracker()
    write(tracker, 10, T0)
    # A late report of the position from before the write
    assert not tracker.reported(40, T0 + MIN, OVERRIDE)


def test_report_before_first_write_is_not_override():
    tracker = TrvTracker()
    assert not tracker.reported(40, T0, OVERRIDE)


def test_came_back():
    tracker = TrvTracker()
    write(tracker, 10, T0)
    tracker.came_back(T0 + 60 * MIN)
    # Written again, and calibration reports are not an override
    assert write(tracker, 10, T0 + 60 * MIN) == 10
    assert not tracker.reported(97, T0 + 65 * MIN, OVERRIDE)
    assert tracker.reported(97, T0 + 60 * MIN + COME_BACK_GRACE, OVERRIDE)


FLOOR = FloorSettings()


def decide_floor(setpoint=32.4, excess=5.0, room=22.5, comfort_min=32.0, maximum=33.0):
    return floor_decision(
        setpoint=setpoint,
        comfort_min=comfort_min,
        maximum=maximum,
        excess=excess,
        room_temp=room,
        target=22.5,
        settings=FLOOR,
    )


def test_floor_raised_when_radiators_work():
    assert decide_floor(excess=20.0) == (32.6, FloorReason.RAISE)


def test_floor_raise_stops_at_max():
    assert decide_floor(setpoint=32.9, excess=20.0) == (33.0, FloorReason.RAISE)
    assert decide_floor(setpoint=33.0, excess=20.0) == (33.0, FloorReason.AT_MAX)


def test_floor_lowered_when_room_warm_and_radiators_at_minimum():
    assert decide_floor(excess=0.5, room=22.9) == (32.2, FloorReason.LOWER)


def test_floor_lower_stops_at_comfort_min():
    assert decide_floor(setpoint=32.1, excess=0.0, room=23.0) == (32.0, FloorReason.LOWER)
    assert decide_floor(setpoint=32.0, excess=0.0, room=23.0) == (
        32.0,
        FloorReason.AT_COMFORT_MIN,
    )


def test_floor_kept_in_between():
    # Radiators working a little
    assert decide_floor(excess=10.0, room=23.0) == (32.4, FloorReason.KEEP)
    # At their minimum, room only slightly warm
    assert decide_floor(excess=0.0, room=22.7) == (32.4, FloorReason.KEEP)


def test_pi_maximum():
    pi = PiController(kp=20, integral_time=timedelta(hours=1), maximum=20)
    # Far below target: capped at the maximum, and the integral does not wind
    # up above it
    for _ in range(120):
        pi.update(3.0, timedelta(minutes=1))
    assert pi.demand == 20
    assert pi.integral <= 20
    # Back above target: the demand comes down at once
    assert pi.update(-0.5, timedelta(minutes=1)) < 20
