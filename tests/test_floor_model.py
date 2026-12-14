"""Tests for the floor model forecast and predictive control."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta
import math

import pytest

from custom_components.ulstruplund.floor_control import (
    Forecast,
    Reason,
    ValveCommand,
    decide,
)
from custom_components.ulstruplund.floor_model import (
    FloorModel,
    History,
    History as ValveHistory,
    Measurements,
    RateEstimator,
    forecast,
    time_weighted_mean,
)

NOW = datetime(2026, 11, 12, 12, 0, tzinfo=UTC)
MODEL = FloorModel(
    dead_time=timedelta(minutes=45),
    lag=timedelta(minutes=30),
    heating_coefficient=0.09,
    cooling_coefficient=0.035,
)
INFLOW = 38.0
ROOM = 21.0


def history(*changes: tuple[int, bool]) -> ValveHistory:
    """Valve history from (minutes ago, is_open) pairs."""
    return ValveHistory([(NOW - timedelta(minutes=m), o) for m, o in changes])


def test_valve_history():
    h = history((120, True), (60, False), (30, True))
    assert h.state_at(NOW - timedelta(minutes=200)) is True  # before first: first state
    assert h.state_at(NOW - timedelta(minutes=90)) is True
    assert h.state_at(NOW - timedelta(minutes=45)) is False
    assert h.state_at(NOW) is True
    assert h.last_change == NOW - timedelta(minutes=30)

    h.add(NOW, True)  # no change
    assert h.last_change == NOW - timedelta(minutes=30)

    h.prune(NOW - timedelta(minutes=45))
    assert h.as_list() == [(NOW - timedelta(minutes=60), False), (NOW - timedelta(minutes=30), True)]


def test_time_weighted_mean():
    m = timedelta(minutes=1)
    h: History[float | None] = History([(NOW - 10 * m, 30.0), (NOW - 4 * m, 36.0)])
    assert time_weighted_mean(h, NOW - 5 * m, NOW) == pytest.approx(34.8)
    # Before the first change, the first value is assumed
    assert time_weighted_mean(h, NOW - 20 * m, NOW - 5 * m) == 30.0
    # Unknown values are left out
    h.add(NOW - 2 * m, None)
    assert time_weighted_mean(h, NOW - 5 * m, NOW) == pytest.approx(34.0)
    assert time_weighted_mean(h, NOW - m, NOW) is None
    assert time_weighted_mean(History(), NOW - m, NOW) is None


def test_effective_inflow():
    m = timedelta(minutes=1)
    # Warmer with the valve closed, as hardly any water flows then
    measurements = Measurements(
        valves=history((90, False), (60, True), (40, False), (20, True), (10, False)),
        inflow=History([
            (NOW - 90 * m, 51.0), (NOW - 60 * m, 46.0), (NOW - 40 * m, 50.0),
            (NOW - 20 * m, 45.0), (NOW - 10 * m, 51.0),
        ]),
    )
    # Open 20-10 minutes ago, at 45 °C
    assert measurements.inflow_while_open(NOW - 30 * m, NOW) == 45.0
    assert measurements.effective_inflow(NOW, 30 * m) == 45.0
    # Open 60-40 minutes ago at 46 °C, and 20-10 at 45 °C
    assert measurements.inflow_while_open(NOW - 90 * m, NOW) == pytest.approx(
        (20 * 46 + 10 * 45) / 30
    )
    # Not open in the last 10 minutes: use all of the history
    assert measurements.inflow_while_open(NOW - 10 * m, NOW) is None
    assert measurements.effective_inflow(NOW, 10 * m) == pytest.approx(
        (20 * 46 + 10 * 45) / 30
    )
    # Never open: the plain mean
    closed = Measurements(
        valves=history((90, False)), inflow=History([(NOW - 90 * m, 51.0)])
    )
    assert closed.effective_inflow(NOW, 30 * m) == 51.0


def measured(valves: ValveHistory, floor: float = 32.0, inflow: float = INFLOW):
    """Measurements with constant floor, inflow and room temperatures."""
    since = NOW - timedelta(days=1)
    return Measurements(
        valves=valves,
        floor=History([(since, floor)]),
        inflow=History([(since, inflow)]),
        room=History([(since, ROOM)]),
    )


def run_forecast(valves, assume_open, floor=32.0, inflow=INFLOW, model=MODEL):
    return forecast(
        model, measured(valves, floor, inflow), NOW, floor, inflow, ROOM, assume_open
    )


def test_forecast_long_closed():
    # Closed for long and kept closed: cools towards the room temperature
    low, high = run_forecast(history((600, False)), assume_open=False)
    assert high == 32.0
    hours = MODEL.horizon / timedelta(hours=1)
    expected = ROOM + (32.0 - ROOM) * math.exp(-MODEL.cooling_coefficient * hours)
    assert low == pytest.approx(expected, abs=0.01)

    # Opening now: keeps cooling for the dead time (0.385 °C/h for 45 min) and
    # until the lagged heating exceeds the cooling
    low, high = run_forecast(history((600, False)), assume_open=True)
    assert 31.6 < low < 32.0 - 0.385 * 0.75


def test_forecast_long_open():
    # Open for long: heat already on its way makes it rise after closing, for
    # the dead time (0.54 - 0.385 °C/h for 45 min) and until the lagged heating
    # drops below the cooling
    low, high = run_forecast(history((600, True)), assume_open=False)
    assert 32.0 + 0.155 * 0.75 < high < 32.2


def test_forecast_depends_on_inflow():
    valves = history((600, True))
    hot = run_forecast(valves, assume_open=False, inflow=40.0)[1]
    normal = run_forecast(valves, assume_open=False)[1]
    assert hot > normal + 0.1
    # Inflow colder than the floor: no heat on its way, open or not
    low, high = run_forecast(valves, assume_open=True, inflow=30.0)
    assert high == 32.0
    assert low == pytest.approx(run_forecast(history((600, False)), False)[0])


def test_decide_with_forecast():
    def run(**kw):
        args = {"valve_open": False, "max_if_closed": 32.0, "min_if_open": 31.95} | kw
        return decide(
            enabled=True,
            setpoint=32.0,
            floor_temp=32.0,
            cold_tolerance=0.1,
            hot_tolerance=0.1,
            forecast=Forecast(**args),
        )

    assert run().command == ValveCommand.KEEP
    assert run(min_if_open=31.9).reason == Reason.FORECAST_BELOW_SETPOINT
    assert run(min_if_open=31.9, can_switch=False).reason == Reason.MIN_SWITCH_INTERVAL
    assert run(valve_open=True, max_if_closed=32.05).command == ValveCommand.KEEP
    assert run(valve_open=True, max_if_closed=32.1).reason == Reason.FORECAST_ABOVE_SETPOINT


def test_forecast_safety_ignores_min_switch_interval():
    decision = decide(
        enabled=True,
        setpoint=32.0,
        floor_temp=None,
        forecast=Forecast(
            valve_open=True, max_if_closed=32.0, min_if_open=32.0, can_switch=False
        ),
    )
    assert decision.reason == Reason.SENSOR_UNAVAILABLE


def simulate(
    model: FloorModel,
    plant: FloorModel,
    days: int = 2,
    estimator: RateEstimator | None = None,
    settle: int = 720,
    inflow: float = INFLOW,
):
    """Closed loop: plant with 0.1 °C sensor, predictive control every minute."""
    step_h = 1 / 60
    t = NOW
    m = Measurements(
        valves=ValveHistory([(t - timedelta(days=1), False)]),
        inflow=History([(t - timedelta(days=1), inflow)]),
        room=History([(t - timedelta(days=1), ROOM)]),
    )
    temp, x = 31.5, 0.0
    pipe = [0.0] * int(plant.dead_time / timedelta(minutes=1))
    alpha = 1 - math.exp(-1 / (plant.lag / timedelta(minutes=1)))
    temps, switches = [], 0
    for i in range(days * 1440):
        sensor = round(temp, 1)
        m.floor.add(t, sensor)
        if estimator is not None:
            if i % 30 == 0:
                estimator.sample(m, t)
            model = estimator.model
        is_open = bool(m.valves.state_at(t))
        last = m.valves.last_change or t
        decision = decide(
            enabled=True,
            setpoint=32.0,
            floor_temp=sensor,
            cold_tolerance=0.1,
            hot_tolerance=0.1,
            forecast=Forecast(
                valve_open=is_open,
                max_if_closed=forecast(model, m, t, sensor, inflow, ROOM, False)[1],
                min_if_open=forecast(model, m, t, sensor, inflow, ROOM, True)[0],
                can_switch=t - last >= timedelta(minutes=30),
            ),
        )
        if decision.command == ValveCommand.OPEN:
            m.valves.add(t, True)
            switches += 1
        elif decision.command == ValveCommand.CLOSE:
            m.valves.add(t, False)
            switches += 1
        m.prune(t - model.memory - RateEstimator.WINDOW)
        pipe.append(max(inflow - temp, 0.0) if m.valves.state_at(t) else 0.0)
        x += alpha * (pipe.pop(0) - x)
        temp += (
            plant.heating_coefficient * x - plant.cooling_coefficient * (temp - ROOM)
        ) * step_h
        if i >= settle:
            temps.append(temp)
        t += timedelta(minutes=1)
    return min(temps), max(temps), switches / days, sum(abs(x - 32) for x in temps) / len(temps)


def test_closed_loop_simulation():
    low, high, switches_per_day, _ = simulate(MODEL, MODEL)
    assert 31.8 < low and high < 32.25
    assert switches_per_day < 30


def test_closed_loop_simulation_with_hotter_inflow():
    # The model accounts for the inflow temperature: no need to re-estimate
    low, high, _, _ = simulate(MODEL, MODEL, inflow=42.0)
    assert 31.8 < low and high < 32.25


def test_closed_loop_simulation_with_wrong_model():
    plant = FloorModel(
        dead_time=timedelta(minutes=60),
        lag=timedelta(minutes=40),
        heating_coefficient=0.1,
        cooling_coefficient=0.028,
    )
    low, high, _, _ = simulate(MODEL, plant)
    assert 31.7 < low and high < 32.35


def test_estimator_learns_coefficients():
    plant = replace(MODEL, heating_coefficient=0.105, cooling_coefficient=0.042)
    estimator = RateEstimator(MODEL)
    simulate(MODEL, plant, days=3, estimator=estimator)
    assert estimator.heating_coefficient == pytest.approx(0.105, rel=0.1)
    assert estimator.cooling_coefficient == pytest.approx(0.042, rel=0.1)


def test_estimator_improves_control():
    # With these coefficients, the configured model keeps the floor too warm
    plant = replace(MODEL, heating_coefficient=0.13, cooling_coefficient=0.025)
    *_, fixed_error = simulate(MODEL, plant, days=4, settle=2 * 1440)
    *_, error = simulate(
        MODEL, plant, days=4, settle=2 * 1440, estimator=RateEstimator(MODEL)
    )
    assert error < 0.7 * fixed_error


def test_estimator_needs_history():
    estimator = RateEstimator(MODEL)
    since = NOW - timedelta(hours=5)
    m = measured(ValveHistory([(NOW - timedelta(hours=1), True)]))
    assert not estimator.sample(m, NOW)

    m = measured(ValveHistory([(NOW - timedelta(hours=8), True)]))
    m.floor = History([(since, 32.0), (NOW - timedelta(hours=1), None)])
    assert not estimator.sample(m, NOW)

    m.floor = History([(since, 32.0), (NOW - timedelta(hours=1), 32.1)])
    m.room = History([(NOW - timedelta(hours=1), ROOM)])
    assert not estimator.sample(m, NOW)

    m.room = History([(since, ROOM)])
    assert estimator.sample(m, NOW)


def test_estimator_bounds_and_restore():
    estimator = RateEstimator(MODEL)
    for _ in range(200):
        estimator.update(delta_temp=-2.0, heat=10.0, loss=20.0)
    assert estimator.heating_coefficient >= MODEL.heating_coefficient / 2
    assert estimator.cooling_coefficient <= MODEL.cooling_coefficient * 2

    restored = RateEstimator(MODEL)
    restored.restore(estimator.as_dict())
    assert restored.as_dict() == estimator.as_dict()

    # Saved by another version: start over from the configuration
    old = estimator.as_dict() | {"version": 2}
    restored = RateEstimator(MODEL)
    restored.restore(old)
    assert (restored.heating_coefficient, restored.cooling_coefficient) == (0.09, 0.035)

    # Changed configuration: start over from it
    other = RateEstimator(replace(MODEL, heating_coefficient=0.1, cooling_coefficient=0.04))
    other.restore(estimator.as_dict())
    assert (other.heating_coefficient, other.cooling_coefficient) == (0.1, 0.04)
