"""Tests for estimating the pellets left in the boiler's magazine."""

from datetime import UTC, datetime, timedelta

import pytest

from custom_components.ulstruplund.pellet_level import PelletLevel

START = datetime(2027, 1, 2, 9, 0, tzinfo=UTC)
RUNNING = "Træpiller Drift"
REFILL = "FEJL: Sikkerhed"


def run(level, minutes, pulse: float | None = 1.0, state=RUNNING, empty=False, start=0, step=1):
    """Feed readings every step minutes; returns the minutes warn changed."""
    changes = []
    for minute in range(start, start + minutes, step):
        if level.update(START + timedelta(minutes=minute), state, pulse, empty):
            changes.append(minute)
    return changes


def filled(capacity: float) -> PelletLevel:
    """A level that learned the capacity, refilled at START."""
    level = PelletLevel()
    level.capacities = [capacity]
    run(level, 1, state=REFILL)
    return level


def test_learns_capacity_when_run_empty():
    level = PelletLevel()
    run(level, 7, state=REFILL, pulse=0.0)
    assert level.refilled == START + timedelta(minutes=6)
    # 10 hours at a 1 s pulse, then it runs empty.
    run(level, 600, start=7)
    assert level.capacity is None
    run(level, 30, empty=True, start=607)
    assert level.capacity == pytest.approx(10.0, abs=0.02)
    assert level.level == 0.0


def test_learned_once_per_time_empty():
    level = PelletLevel()
    run(level, 1, state=REFILL)
    run(level, 600, start=1)
    run(level, 60, empty=True, start=601)
    # Still empty, and fed meanwhile: not learned again.
    assert len(level.capacities) == 1


def test_capacity_is_median_of_last_times():
    level = PelletLevel()
    start = 0
    for hours in (10, 20, 12, 11):
        run(level, 1, state=REFILL, pulse=0.0, start=start)
        run(level, hours * 60, start=start + 1)
        run(level, 1, empty=True, pulse=0.0, start=start + 1 + hours * 60)
        start += hours * 60 + 2
    # The first is forgotten.
    assert [round(c) for c in level.capacities] == [20, 12, 11]
    assert level.capacity == pytest.approx(12.0, abs=0.02)


def test_not_learned_without_refill():
    level = PelletLevel()
    run(level, 600)
    run(level, 1, empty=True, start=600)
    assert level.capacities == []
    assert level.level is None


def test_forecast_and_warning():
    level = filled(48.0)
    assert level.level == 1.0
    # The rate is not known at first.
    run(level, 60, start=1)
    assert level.empty_at is None
    changes = run(level, 30 * 60, start=61)
    # 48 hours at 1 s pulse: empty 48 hours after the refill, and warned
    # a day before.
    assert changes == [24 * 60]
    assert level.warn
    assert abs(level.empty_at - START - timedelta(hours=48)) < timedelta(minutes=5)
    assert level.level == pytest.approx(1 - 31 / 48, abs=0.01)


def test_rate_follows_last_day():
    level = filled(1000.0)
    run(level, 48 * 60, pulse=2.0, start=1)
    run(level, 24 * 60, pulse=0.5, start=1 + 48 * 60)
    assert level.rate == pytest.approx(0.5, abs=0.05)


def test_warning_stays_until_refill():
    level = filled(48.0)
    run(level, 25 * 60, start=1)
    assert level.warn
    # Little demand for a while: it would last longer, but still warns.
    run(level, 24 * 60, pulse=0.1, start=1 + 25 * 60)
    assert level.warn
    changes = run(level, 1, state=REFILL, start=1 + 49 * 60)
    assert changes == [1 + 49 * 60]
    assert not level.warn
    assert level.used == 0.0


def test_pulse_held_over_short_gaps():
    level = filled(1000.0)
    run(level, 1, pulse=1.0, start=1)
    # Nothing read for 10 minutes: the last pulse holds.
    run(level, 1, pulse=None, start=11)
    assert level.used == pytest.approx(11 / 60)


def test_rate_over_long_gaps():
    level = filled(1000.0)
    run(level, 6 * 60, pulse=1.0, start=1)
    used = level.used
    # Nothing read for 2 hours, as when it cannot be read in daylight: fed
    # at the average rate meanwhile.
    run(level, 1, pulse=0.0, start=6 * 60 + 1 + 120)
    assert level.used - used == pytest.approx(2.0, abs=0.05)


def test_stored_and_restored():
    level = filled(48.0)
    run(level, 25 * 60, start=1)
    restored = PelletLevel.from_dict(level.as_dict())
    assert restored.refilled == level.refilled
    assert restored.used == pytest.approx(level.used)
    assert restored.capacity == level.capacity
    assert restored.rate == pytest.approx(level.rate)
    assert restored.warn
    assert restored.empty_at == level.empty_at


def test_fed_while_restarting():
    level = filled(1000.0)
    run(level, 6 * 60, pulse=1.0, start=1)
    used = level.used
    # Home Assistant is down for an hour, the last 10 minutes of it not
    # stored (a crash): the boiler was fed at the average rate meanwhile.
    stored = level.as_dict()
    restored = PelletLevel.from_dict(stored)
    run(restored, 1, pulse=1.0, start=6 * 60 + 1 + 60)
    assert restored.used - used == pytest.approx(1.0, abs=0.05)


def test_learned_once_across_restart():
    level = PelletLevel()
    run(level, 1, state=REFILL)
    run(level, 600, start=1)
    run(level, 1, empty=True, start=601)
    restored = PelletLevel.from_dict(level.as_dict())
    # Still stopped after the restart.
    run(restored, 5, empty=True, start=610)
    assert len(restored.capacities) == 1
