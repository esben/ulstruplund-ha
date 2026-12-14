"""Tests for the inflow temperature advice."""

from datetime import UTC, datetime, timedelta

import pytest

from custom_components.ulstruplund.floor_model import FloorModel, required_inflow
from custom_components.ulstruplund.inflow_advice import Advice, InflowAdvisor, Sample

NOW = datetime(2026, 12, 12, 12, 0, tzinfo=UTC)


def test_required_inflow():
    model = FloorModel(timedelta(minutes=30), timedelta(minutes=50), 0.11, 0.044)
    # 0.044 * 11.5 = 0.506 °C/h lost; 0.8 * 0.11 * (inflow - 32.5) must match it
    assert required_inflow(model, 32.5, 21.0, 0.8) == pytest.approx(38.25, abs=0.01)
    # Valve always open: the lowest inflow that can hold the setpoint
    assert required_inflow(model, 32.5, 21.0, 1.0) == pytest.approx(37.1, abs=0.01)


def run(advisor: InflowAdvisor, start: datetime, minutes: int, inflow: float | None,
        required: float = 38.0) -> datetime:
    t = start
    for _ in range(minutes):
        advisor.add(Sample(t, inflow, required))
        advisor.update(t)
        t += timedelta(minutes=1)
    return t


def test_raise():
    advisor = InflowAdvisor()
    t = run(advisor, NOW, 120, 39.0)
    assert advisor.advice == Advice.OK
    t = run(advisor, t, 25, 37.0)
    assert advisor.advice == Advice.OK  # hour average still above
    t = run(advisor, t, 10, 37.0)
    assert advisor.advice == Advice.RAISE
    # Average of the last hour: 25 minutes at 39 and 35 at 37
    assert advisor.inflow(t) == pytest.approx((25 * 39 + 35 * 37) / 60, abs=0.05)
    # Only slightly above the requirement: keep the advice
    t = run(advisor, t, 60, 38.3)
    assert advisor.advice == Advice.RAISE
    run(advisor, t, 60, 39.0)
    assert advisor.advice == Advice.OK


def test_lower():
    advisor = InflowAdvisor()
    # 90% of 12 hours of data is needed
    t = run(advisor, NOW, 10 * 60, 42.0)
    assert advisor.advice == Advice.OK
    t = run(advisor, t, 60, 42.0)
    assert advisor.advice == Advice.LOWER
    # Lowered, but not enough
    t = run(advisor, t, 60, 40.5)
    assert advisor.advice == Advice.LOWER
    t = run(advisor, t, 60, 39.0)
    assert advisor.advice == Advice.OK
    # The 12 hour average is still high, but it was lowered
    run(advisor, t, 120, 39.0)
    assert advisor.advice == Advice.OK


def test_no_advice_without_data():
    advisor = InflowAdvisor(advice=Advice.RAISE)
    # Restored advice stays until there is an hour of data
    run(advisor, NOW, 50, 42.0)
    assert advisor.advice == Advice.RAISE
    assert advisor.inflow(NOW + timedelta(minutes=50)) is None


def test_only_inflow_with_valve_open_counts():
    advisor = InflowAdvisor()
    t = run(advisor, NOW, 60, 39.0)
    assert advisor.advice == Advice.OK
    # Closed valves for 40 minutes (the sensor would read warm), then open at
    # 37 °C: below the requirement
    t = run(advisor, t, 40, None)
    t = run(advisor, t, 20, 37.0)
    assert advisor.inflow(t) == 37.0
    assert advisor.advice == Advice.RAISE


def test_no_advice_without_open_valve():
    advisor = InflowAdvisor(advice=Advice.RAISE)
    run(advisor, NOW, 60, 39.0)
    assert advisor.advice == Advice.OK
    # Valves closed for an hour, except for 5 minutes at a low inflow: too
    # little to go by
    t = run(advisor, NOW + timedelta(minutes=60), 55, None)
    t = run(advisor, t, 5, 30.0)
    assert advisor.inflow(t) is None
    assert advisor.advice == Advice.OK
