"""Tests for the pure floor heating control logic."""

import pytest

from custom_components.ulstruplund.floor_control import (
    Forecast,
    Reason,
    ValveCommand,
    decide,
)


@pytest.mark.parametrize(
    ("floor_temp", "command", "reason"),
    [
        (31.5, ValveCommand.OPEN, Reason.BELOW_SETPOINT),
        (30.0, ValveCommand.OPEN, Reason.BELOW_SETPOINT),
        (31.6, ValveCommand.KEEP, Reason.WITHIN_HYSTERESIS),
        (32.0, ValveCommand.KEEP, Reason.WITHIN_HYSTERESIS),
        (32.1, ValveCommand.CLOSE, Reason.ABOVE_SETPOINT),
        (None, ValveCommand.CLOSE, Reason.SENSOR_UNAVAILABLE),
    ],
)
def test_setpoint(floor_temp, command, reason):
    decision = decide(enabled=True, setpoint=32.0, floor_temp=floor_temp)
    assert (decision.command, decision.reason) == (command, reason)


def test_off_closes():
    decision = decide(enabled=False, setpoint=32.0, floor_temp=20.0)
    assert (decision.command, decision.reason) == (ValveCommand.CLOSE, Reason.OFF)


@pytest.mark.parametrize(
    ("inflow", "outflow", "command"),
    [
        (30.0, 30.6, ValveCommand.CLOSE),
        (30.0, 30.5, ValveCommand.OPEN),
        (35.0, 30.0, ValveCommand.OPEN),
        (None, 40.0, ValveCommand.OPEN),
        (30.0, None, ValveCommand.OPEN),
    ],
)
def test_reverse_flow(inflow, outflow, command):
    decision = decide(
        enabled=True,
        setpoint=32.0,
        floor_temp=20.0,
        inflow_temp=inflow,
        outflow_temp=outflow,
    )
    assert decision.command == command


@pytest.mark.parametrize(
    ("inflow", "command", "reason"),
    [
        (30.0, ValveCommand.CLOSE, Reason.INFLOW_TOO_COLD),
        (31.0, ValveCommand.CLOSE, Reason.INFLOW_TOO_COLD),
        (32.9, ValveCommand.CLOSE, Reason.INFLOW_TOO_COLD),
        (33.0, ValveCommand.OPEN, Reason.BELOW_SETPOINT),
        (None, ValveCommand.OPEN, Reason.BELOW_SETPOINT),
    ],
)
def test_inflow_too_cold(inflow, command, reason):
    decision = decide(
        enabled=True,
        setpoint=32.0,
        floor_temp=31.0,
        inflow_temp=inflow,
        outflow_temp=inflow,
    )
    assert (decision.command, decision.reason) == (command, reason)


def test_inflow_too_cold_with_forecast():
    decision = decide(
        enabled=True,
        setpoint=32.0,
        floor_temp=31.0,
        inflow_temp=30.0,
        forecast=Forecast(
            valve_open=True, max_if_closed=31.0, min_if_open=30.0, can_switch=False
        ),
    )
    assert decision.reason == Reason.INFLOW_TOO_COLD


@pytest.mark.parametrize(
    ("floor_temp", "command"),
    [
        (31.9, ValveCommand.KEEP),
        (31.8, ValveCommand.OPEN),
        (32.1, ValveCommand.KEEP),
        (32.2, ValveCommand.CLOSE),
    ],
)
def test_tolerances_are_exact(floor_temp, command):
    decision = decide(
        enabled=True,
        setpoint=32.0,
        floor_temp=floor_temp,
        cold_tolerance=0.2,
        hot_tolerance=0.1,
    )
    assert decision.command == command


def test_reverse_flow_margin_is_exact():
    decision = decide(
        enabled=True,
        setpoint=32.0,
        floor_temp=20.0,
        inflow_temp=30.1,
        outflow_temp=30.4,
        reverse_flow_margin=0.3,
    )
    assert decision.command == ValveCommand.OPEN


def test_wait_for_sensor():
    decision = decide(enabled=True, setpoint=32.0, floor_temp=None, wait_for_sensor=True)
    assert (decision.command, decision.reason) == (
        ValveCommand.KEEP,
        Reason.SENSOR_UNAVAILABLE_WAITING,
    )
    # Not waiting with a valid temperature, or when turned off
    decision = decide(enabled=False, setpoint=32.0, floor_temp=None, wait_for_sensor=True)
    assert decision.reason == Reason.OFF
