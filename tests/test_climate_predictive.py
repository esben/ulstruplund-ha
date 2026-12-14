"""Tests for the floor thermostat with predictive control."""

from datetime import timedelta

from freezegun.api import FrozenDateTimeFactory
import pytest

from homeassistant.core import HomeAssistant, State
from homeassistant.helpers.restore_state import async_get as async_get_restore_state
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import (
    async_fire_time_changed,
    async_mock_service,
    mock_restore_cache_with_extra_data,
)

from custom_components.ulstruplund.const import DOMAIN

ENTITY = "climate.office_floor_loop_2"
FLOOR = "sensor.floor_2"
VALVE = "valve.loop_2"
INFLOW = "sensor.inflow"
OUTFLOW = "sensor.outflow"
ROOM = "sensor.room"
ADVICE = "sensor.floor_inflow_advice"

CONFIG = {
    DOMAIN: {
        "floor_heating": [
            {
                "id": "loop_2",
                "name": "Office floor loop 2",
                "floor_temp": FLOOR,
                "valve": VALVE,
                "inflow_temp": INFLOW,
                "outflow_temp": OUTFLOW,
                "room_temp": ROOM,
                "setpoint": 32.0,
                "cold_tolerance": 0.1,
                "hot_tolerance": 0.1,
                "control": "predictive",
                "dead_time": "00:45:00",
                "lag": "00:30:00",
                "heating_coefficient": 0.09,
                "cooling_coefficient": 0.035,
            }
        ]
    }
}


async def setup(hass: HomeAssistant, freezer: FrozenDateTimeFactory, *, floor: str,
                valve: str, valve_since: timedelta = timedelta(hours=6),
                room: str = "21.0"):
    """Set up with the valve in a state for valve_since."""
    freezer.move_to(dt_util.utcnow() - valve_since)
    hass.states.async_set(VALVE, valve)
    hass.states.async_set(INFLOW, "38.0")
    hass.states.async_set(OUTFLOW, "33.0")
    hass.states.async_set(ROOM, room)
    freezer.move_to(dt_util.utcnow() + valve_since)
    hass.states.async_set(FLOOR, floor)
    open_calls = async_mock_service(hass, "valve", "open_valve")
    close_calls = async_mock_service(hass, "valve", "close_valve")
    assert await async_setup_component(hass, DOMAIN, CONFIG)
    await hass.async_block_till_done()
    return open_calls, close_calls


async def tick(hass: HomeAssistant, freezer: FrozenDateTimeFactory, minutes: int = 1):
    for _ in range(minutes):
        freezer.tick(timedelta(minutes=1))
        async_fire_time_changed(hass)
        await hass.async_block_till_done()


async def test_opens_before_floor_gets_cold(hass, freezer):
    # Hysteresis would wait until 31.9, but the floor will cool for another
    # hour after opening, so open already at 32.1
    open_calls, close_calls = await setup(hass, freezer, floor="32.1", valve="closed")
    assert len(open_calls) == 1
    state = hass.states.get(ENTITY)
    assert state.attributes["control_reason"] == "forecast_below_setpoint"
    assert state.attributes["forecast_min_if_open"] < 31.9


async def test_closes_before_floor_gets_warm(hass, freezer):
    open_calls, close_calls = await setup(hass, freezer, floor="32.0", valve="open")
    assert len(close_calls) == 1
    assert hass.states.get(ENTITY).attributes["forecast_max_if_closed"] >= 32.1


async def test_keeps_valve_when_forecast_within_tolerance(hass, freezer):
    open_calls, close_calls = await setup(hass, freezer, floor="31.9", valve="open")
    assert not open_calls and not close_calls
    state = hass.states.get(ENTITY)
    assert state.attributes["control_reason"] == "forecast_within_tolerance"


async def test_min_switch_interval(hass, freezer):
    open_calls, close_calls = await setup(
        hass, freezer, floor="31.9", valve="open", valve_since=timedelta(minutes=5)
    )
    # Valve opened 5 min ago; the floor jumping up makes closing desirable
    hass.states.async_set(FLOOR, "32.3")
    await hass.async_block_till_done()
    assert not close_calls
    assert hass.states.get(ENTITY).attributes["control_reason"] == "min_switch_interval"

    await tick(hass, freezer, 24)
    assert not close_calls
    await tick(hass, freezer, 2)
    assert close_calls


async def test_safety_ignores_min_switch_interval(hass, freezer):
    open_calls, close_calls = await setup(
        hass, freezer, floor="31.9", valve="open", valve_since=timedelta(minutes=5)
    )
    hass.states.async_set(FLOOR, "unavailable")
    await hass.async_block_till_done()
    await tick(hass, freezer, 6)
    # Still within the 30 min since the valve opened
    assert close_calls


async def test_valve_history_restored(hass, freezer):
    # Valve was opened 20 min ago, before the restart: the heat is still on
    # its way, so closing is not allowed yet, and the forecast includes it
    opened = dt_util.utcnow() - timedelta(minutes=20)
    mock_restore_cache_with_extra_data(
        hass,
        [
            (
                State(ENTITY, "heat", {"temperature": 32.0}),
                {
                    "valve_history": [
                        ((opened - timedelta(hours=5)).isoformat(), False),
                        (opened.isoformat(), True),
                    ]
                },
            )
        ],
    )
    open_calls, close_calls = await setup(
        hass, freezer, floor="32.3", valve="open", valve_since=timedelta(minutes=1)
    )
    assert not close_calls
    assert hass.states.get(ENTITY).attributes["control_reason"] == "min_switch_interval"
    await tick(hass, freezer, 8)
    assert not close_calls
    await tick(hass, freezer, 2)
    assert close_calls


@pytest.mark.parametrize("key", ["lag", "heating_coefficient", "room_temp"])
async def test_predictive_requires_model(hass, key):
    config = {DOMAIN: {"floor_heating": [dict(CONFIG[DOMAIN]["floor_heating"][0])]}}
    del config[DOMAIN]["floor_heating"][0][key]
    assert not await async_setup_component(hass, DOMAIN, config)


async def test_forecast_follows_inflow(hass, freezer):
    await setup(hass, freezer, floor="31.9", valve="open")
    forecast = hass.states.get(ENTITY).attributes["forecast_max_if_closed"]
    # The heat on its way depends on the inflow temperature (30 minute mean)
    hass.states.async_set(INFLOW, "42.0")
    await tick(hass, freezer, 30)
    assert hass.states.get(ENTITY).attributes["forecast_max_if_closed"] > forecast + 0.05


async def test_no_forecast_without_room_temp(hass, freezer):
    await setup(hass, freezer, floor="32.0", valve="closed", room="unavailable")
    # Falls back to hysteresis control
    state = hass.states.get(ENTITY)
    assert "forecast_min_if_open" not in state.attributes
    assert state.attributes["control_reason"] == "within_hysteresis"


async def test_coefficients_estimated(hass, freezer, hass_storage):
    open_calls, close_calls = await setup(hass, freezer, floor="31.9", valve="closed")
    state = hass.states.get(ENTITY)
    assert state.attributes["estimated_heating_coefficient"] == 0.09
    assert state.attributes["estimated_cooling_coefficient"] == 0.035

    # Valve stays closed (mocked) while the floor cools faster than modelled:
    # 0.6 °C/h instead of about 0.035 * (31.9 - 21) = 0.38
    temp = 31.9
    for _ in range(4 * 6):
        await tick(hass, freezer, 10)
        temp -= 0.1
        hass.states.async_set(FLOOR, f"{temp:.1f}")
        await hass.async_block_till_done()
    assert hass.states.get(ENTITY).attributes["estimated_cooling_coefficient"] > 0.042

    # The state saved for restarts is JSON serializable and has it all
    await async_get_restore_state(hass).async_dump_states()
    saved = next(
        entry["extra_data"]
        for entry in hass_storage["core.restore_state"]["data"]
        if entry["state"]["entity_id"] == ENTITY
    )
    assert saved["estimator"]["coefficients"][1] > 0.042
    assert saved["valve_history"][-1][1] is False
    assert saved["floor_temp_history"][-1][1] == pytest.approx(29.5)
    assert saved["inflow_history"][-1][1] == 38.0
    assert saved["room_temp_history"][-1][1] == 21.0


async def test_estimator_restored(hass, freezer):
    mock_restore_cache_with_extra_data(
        hass,
        [
            (
                State(ENTITY, "heat", {"temperature": 32.0}),
                {
                    "valve_history": [],
                    "floor_temp_history": [],
                    "estimator": {
                        "version": 3,
                        "initial": [0.09, 0.035],
                        "coefficients": [0.1, 0.04],
                        "p": [[1e-5, 0.0], [0.0, 1e-5]],
                    },
                },
            )
        ],
    )
    await setup(hass, freezer, floor="32.0", valve="closed")
    state = hass.states.get(ENTITY)
    assert state.attributes["estimated_heating_coefficient"] == 0.1
    assert state.attributes["estimated_cooling_coefficient"] == 0.04


async def test_not_adaptive(hass, freezer):
    conf = dict(CONFIG[DOMAIN]["floor_heating"][0], adaptive=False)
    hass.states.async_set(VALVE, "closed")
    hass.states.async_set(FLOOR, "32.0")
    assert await async_setup_component(hass, DOMAIN, {DOMAIN: {"floor_heating": [conf]}})
    await hass.async_block_till_done()
    assert "estimated_heating_coefficient" not in hass.states.get(ENTITY).attributes


async def test_required_inflow_and_advice(hass, freezer):
    # The valve is mocked, so it stays open
    await setup(hass, freezer, floor="31.9", valve="open")
    # 32 + 0.035 * (32 - 21) / (0.8 * 0.09)
    assert hass.states.get(ENTITY).attributes["required_inflow_temperature"] == 37.3
    await tick(hass, freezer, 60)
    state = hass.states.get(ADVICE)
    assert state.state == "ok"
    assert state.attributes["required_inflow_temperature"] == 37.3
    assert state.attributes["suggested_inflow_temperature"] == 38.3
    assert state.attributes["inflow_temperature"] == 38.0
    assert state.attributes["limiting_thermostat"] == ENTITY

    # With the valve closed, the inflow sensor reads warmer, but that water
    # doesn't reach the floor
    hass.states.async_set(VALVE, "closed")
    hass.states.async_set(INFLOW, "45.0")
    await tick(hass, freezer, 30)
    assert hass.states.get(ADVICE).attributes["inflow_temperature"] == 38.0

    hass.states.async_set(VALVE, "open")
    hass.states.async_set(INFLOW, "36.5")
    await tick(hass, freezer, 60)
    state = hass.states.get(ADVICE)
    assert state.state == "raise"
    assert state.attributes["inflow_temperature"] == 36.5
    # The estimator has adjusted the requirement meanwhile, as the floor
    # didn't warm with the valve open
    attrs = state.attributes
    assert attrs["change"] == round(
        (attrs["suggested_inflow_temperature"] - 36.5) * 2
    ) / 2
    assert attrs["change"] >= 2.0

    # Thermostat off: no requirement
    await hass.services.async_call(
        "climate", "set_hvac_mode", {"entity_id": ENTITY, "hvac_mode": "off"},
        blocking=True,
    )
    await tick(hass, freezer, 1)
    assert hass.states.get(ENTITY).attributes["required_inflow_temperature"] is None
    assert hass.states.get(ADVICE).attributes["required_inflow_temperature"] is None
