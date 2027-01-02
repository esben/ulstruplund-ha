"""Tests for the room heating climate entity and its number entities."""

from datetime import timedelta

from homeassistant.components.climate import (
    DOMAIN as CLIMATE_DOMAIN,
    SERVICE_SET_HVAC_MODE,
    SERVICE_SET_TEMPERATURE,
    HVACMode,
)
from homeassistant.const import (
    ATTR_ENTITY_ID,
    ATTR_TEMPERATURE,
    EVENT_CALL_SERVICE,
    STATE_UNAVAILABLE,
)
from homeassistant.core import HomeAssistant, State
from homeassistant.setup import async_setup_component
from pytest_homeassistant_custom_component.common import (
    async_fire_time_changed,
    async_mock_service,
    mock_restore_cache,
    mock_restore_cache_with_extra_data,
)

from custom_components.ulstruplund.const import DOMAIN

ENTITY = "climate.office_heating"
ROOM = "sensor.room"
ROOM_2 = "sensor.room_2"
WEATHER = "weather.home"
TRVS = ["office_trv_1", "office_trv_2", "office_trv_3", "office_trv_4"]

CONFIG = {
    DOMAIN: {
        "room_heating": [
            {
                "id": "office",
                "name": "Office heating",
                "room_temp": [ROOM, ROOM_2],
                "target": 22.5,
                "weather": WEATHER,
                "radiators": [
                    {"trv": "office_trv_1", "name": "TRV 1", "draught_min": 8},
                    {"trv": "office_trv_2", "name": "TRV 2", "draught_min": 8},
                    {"trv": "office_trv_3", "name": "TRV 3"},
                    {"trv": "office_trv_4", "name": "TRV 4"},
                ],
            }
        ]
    }
}

# 5.3 °C and 4.7 m/s: draught factor 0.627, so a draught minimum of 8 gives 5 %
WEATHER_ATTRIBUTES = {
    "temperature": 5.3,
    "temperature_unit": "°C",
    "wind_speed": 16.92,
    "wind_speed_unit": "km/h",
}


def position_entity(trv: str) -> str:
    return f"number.{trv}_valve_position"


def manual_entity(trv: str) -> str:
    return f"switch.{trv}_manual_mode"


class Calls:
    """Service calls made to the TRVs."""

    def __init__(self, hass: HomeAssistant) -> None:
        self.events: list = []
        hass.bus.async_listen(EVENT_CALL_SERVICE, self.events.append)

    def _calls(self, domain: str, service: str) -> list[dict]:
        return [
            event.data["service_data"]
            for event in self.events
            if event.data["domain"] == domain and event.data["service"] == service
        ]

    def positions(self) -> dict[str, list[int]]:
        written: dict[str, list[int]] = {}
        for data in self._calls("number", "set_value"):
            trv = data[ATTR_ENTITY_ID].removeprefix("number.").removesuffix(
                "_valve_position"
            )
            written.setdefault(trv, []).append(data["value"])
        return written

    def manual(self, service: str) -> list[str]:
        return [data[ATTR_ENTITY_ID] for data in self._calls("switch", service)]

    def trv_setpoints(self) -> dict[str, float]:
        return {
            data[ATTR_ENTITY_ID]: data[ATTR_TEMPERATURE]
            for data in self._calls(CLIMATE_DOMAIN, SERVICE_SET_TEMPERATURE)
            if data[ATTR_ENTITY_ID] != ENTITY
        }

    def clear(self) -> None:
        self.events.clear()


async def setup(hass: HomeAssistant, *, room="22.5", manual="on", position="0",
                weather=True, config=None) -> Calls:
    hass.states.async_set(ROOM, room)
    hass.states.async_set(ROOM_2, "21.0")
    if weather:
        hass.states.async_set(WEATHER, "cloudy", WEATHER_ATTRIBUTES)
    for trv in TRVS:
        hass.states.async_set(manual_entity(trv), manual)
        hass.states.async_set(position_entity(trv), position)
    # The TRVs' services: number and climate are real (their entities do not
    # exist, so the calls do nothing), switch is mocked
    assert await async_setup_component(hass, "number", {})
    assert await async_setup_component(hass, CLIMATE_DOMAIN, {})
    async_mock_service(hass, "switch", "turn_on")
    async_mock_service(hass, "switch", "turn_off")
    calls = Calls(hass)
    assert await async_setup_component(hass, DOMAIN, config or CONFIG)
    await hass.async_block_till_done()
    return calls


def room_config(**options) -> dict:
    return {DOMAIN: {"room_heating": [{**CONFIG[DOMAIN]["room_heating"][0], **options}]}}


async def tick(hass: HomeAssistant, freezer, minutes: int = 1) -> None:
    for _ in range(minutes):
        freezer.tick(timedelta(minutes=1))
        async_fire_time_changed(hass)
        await hass.async_block_till_done()


async def report(hass: HomeAssistant, trv: str, position: int) -> None:
    hass.states.async_set(position_entity(trv), str(position))
    await hass.async_block_till_done()


async def test_writes_minimum_when_room_at_target(hass: HomeAssistant):
    calls = await setup(hass, room="22.5")
    assert calls.positions() == {
        "office_trv_1": [5],
        "office_trv_2": [5],
        "office_trv_3": [0],
        "office_trv_4": [0],
    }
    state = hass.states.get(ENTITY)
    assert state.state == HVACMode.HEAT
    assert state.attributes[ATTR_TEMPERATURE] == 22.5
    assert state.attributes["current_temperature"] == 22.5
    assert state.attributes["control_reason"] == "controlling"
    assert state.attributes["draught_factor"] == 0.63
    assert state.attributes["radiators"]["office_trv_1"]["minimum"] == 5.0


async def test_turns_on_manual_mode(hass: HomeAssistant, freezer):
    calls = await setup(hass, manual="off")
    assert sorted(calls.manual("turn_on")) == sorted(manual_entity(t) for t in TRVS)
    # Positions are only written in manual mode
    assert not calls.positions()

    # A sleeping TRV takes a while: it is not asked again at every step
    hass.states.async_set(manual_entity("office_trv_3"), "on")
    await hass.async_block_till_done()
    assert calls.positions() == {"office_trv_3": [0]}
    await tick(hass, freezer, 4)
    assert len(calls.manual("turn_on")) == 4
    # After 5 minutes, the ones still not in manual mode are asked again
    await tick(hass, freezer, 1)
    assert sorted(calls.manual("turn_on")[4:]) == [
        manual_entity("office_trv_1"),
        manual_entity("office_trv_2"),
        manual_entity("office_trv_4"),
    ]


async def test_heats_when_cold(hass: HomeAssistant, freezer):
    calls = await setup(hass, room="21.5")
    # 1 °C below target: kp 20 gives 20 %
    assert calls.positions()["office_trv_3"] == [20]
    assert calls.positions()["office_trv_1"] == [20]
    # The integral adds 20 % per hour: after 15 minutes 25 %, followed in
    # steps of at least 2 %, at most every 5 minutes
    await tick(hass, freezer, 15)
    assert calls.positions()["office_trv_3"] == [20, 22, 24]
    assert hass.states.get(ENTITY).attributes["integral"] == 5.0


async def test_max_position(hass: HomeAssistant, freezer):
    calls = await setup(hass, room="20.5", config=room_config(max_position=20))
    # 2 °C below target would be 40 %: capped at 20
    assert calls.positions()["office_trv_3"] == [20]
    await tick(hass, freezer, 30)
    assert calls.positions()["office_trv_3"] == [20]
    assert hass.states.get(ENTITY).attributes["integral"] <= 20
    assert hass.states.get(ENTITY).attributes["max_position"] == 20
    # Small steps below the cap: 2 % deadband by default
    hass.states.async_set(ROOM, "21.6")
    await tick(hass, freezer, 5)
    assert calls.positions()["office_trv_3"][-1] < 20


async def test_config_rejects_floor_raise_above_max_position(hass: HomeAssistant):
    config = room_config(max_position=10)
    config[DOMAIN]["room_heating"][0]["floor"] = {
        "thermostats": ["climate.office_floor_loop_1"],
        "comfort_min": 32,
        "max": 33,
    }
    assert not await async_setup_component(hass, DOMAIN, config)


async def test_no_draught_minimum_without_weather_data_uses_configured(hass: HomeAssistant):
    calls = await setup(hass, weather=False)
    assert calls.positions()["office_trv_1"] == [8]


async def test_override_by_hand(hass: HomeAssistant, freezer):
    calls = await setup(hass, room="22.5")
    await tick(hass, freezer, 3)
    await report(hass, "office_trv_1", 30)
    state = hass.states.get(ENTITY)
    assert state.attributes["radiators"]["office_trv_1"]["override_until"] is not None
    calls.clear()

    # Colder: the others follow, the overridden one is left alone
    hass.states.async_set(ROOM, "21.0")
    await tick(hass, freezer, 10)
    assert "office_trv_1" not in calls.positions()
    assert calls.positions()["office_trv_2"]

    # After 2 hours, the controller takes over again
    await tick(hass, freezer, 120)
    assert calls.positions()["office_trv_1"]


async def test_turn_off_hands_trvs_back(hass: HomeAssistant):
    calls = await setup(hass)
    calls.clear()
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        SERVICE_SET_HVAC_MODE,
        {ATTR_ENTITY_ID: ENTITY, "hvac_mode": HVACMode.OFF},
        blocking=True,
    )
    await hass.async_block_till_done()
    assert sorted(calls.manual("turn_off")) == sorted(manual_entity(t) for t in TRVS)
    assert calls.trv_setpoints() == {f"climate.{t}": 22.5 for t in TRVS}
    assert not calls.positions()
    assert hass.states.get(ENTITY).attributes["control_reason"] == "off"

    # On again: manual mode, and the positions are written again
    calls.clear()
    hass.states.async_set(manual_entity("office_trv_1"), "off")
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        SERVICE_SET_HVAC_MODE,
        {ATTR_ENTITY_ID: ENTITY, "hvac_mode": HVACMode.HEAT},
        blocking=True,
    )
    await hass.async_block_till_done()
    assert calls.manual("turn_on") == [manual_entity("office_trv_1")]
    assert sorted(calls.positions()) == ["office_trv_2", "office_trv_3", "office_trv_4"]
    hass.states.async_set(manual_entity("office_trv_1"), "on")
    await hass.async_block_till_done()
    assert calls.positions()["office_trv_1"] == [5]


async def test_room_sensor_fallback(hass: HomeAssistant, freezer):
    calls = await setup(hass, room="22.5")
    hass.states.async_set(ROOM, STATE_UNAVAILABLE)
    await tick(hass, freezer, 1)
    state = hass.states.get(ENTITY)
    assert state.attributes["room_sensor"] == ROOM_2
    assert state.attributes["current_temperature"] == 21.0

    # Neither: wait 15 minutes, then hand the TRVs back
    hass.states.async_set(ROOM_2, STATE_UNAVAILABLE)
    await tick(hass, freezer, 14)
    assert not calls.manual("turn_off")
    assert (
        hass.states.get(ENTITY).attributes["control_reason"]
        == "room_sensor_unavailable_waiting"
    )
    await tick(hass, freezer, 2)
    assert len(calls.manual("turn_off")) == 4
    assert hass.states.get(ENTITY).attributes["control_reason"] == "room_sensor_unavailable"


async def test_draught_minimum_number(hass: HomeAssistant):
    calls = await setup(hass)
    state = hass.states.get("number.office_heating_trv_1_draught_minimum")
    assert float(state.state) == 8.0
    calls.clear()

    await hass.services.async_call(
        "number",
        "set_value",
        {ATTR_ENTITY_ID: "number.office_heating_trv_3_draught_minimum", "value": 16},
        blocking=True,
    )
    await hass.async_block_till_done()
    # 16 · 0.627 = 10 %, from the minimum: written at once
    assert calls.positions()["office_trv_3"] == [10]


async def test_trv_comes_back(hass: HomeAssistant, freezer):
    calls = await setup(hass)
    await report(hass, "office_trv_1", 5)
    calls.clear()
    hass.states.async_set(position_entity("office_trv_1"), STATE_UNAVAILABLE)
    hass.states.async_set(manual_entity("office_trv_1"), STATE_UNAVAILABLE)
    await tick(hass, freezer, 30)
    assert not calls.positions()

    # Back after a battery change, in auto mode, recalibrating
    hass.states.async_set(manual_entity("office_trv_1"), "off")
    await report(hass, "office_trv_1", 97)
    assert manual_entity("office_trv_1") in calls.manual("turn_on")
    assert not calls.positions()
    hass.states.async_set(manual_entity("office_trv_1"), "on")
    await hass.async_block_till_done()
    assert calls.positions()["office_trv_1"] == [5]
    # Calibration reports are not an override
    await tick(hass, freezer, 3)
    await report(hass, "office_trv_1", 60)
    assert hass.states.get(ENTITY).attributes["radiators"]["office_trv_1"][
        "override_until"
    ] is None


async def test_restores_target_mode_and_integral(hass: HomeAssistant):
    mock_restore_cache_with_extra_data(
        hass,
        [
            (
                State(ENTITY, HVACMode.HEAT, {ATTR_TEMPERATURE: 21.0}),
                {"pi": {"integral": 12.0}, "trvs": {}},
            )
        ],
    )
    calls = await setup(hass, room="21.0")
    state = hass.states.get(ENTITY)
    assert state.attributes[ATTR_TEMPERATURE] == 21.0
    assert state.attributes["integral"] == 12.0
    assert calls.positions()["office_trv_3"] == [12]


async def test_restores_off(hass: HomeAssistant):
    mock_restore_cache(hass, [State(ENTITY, HVACMode.OFF, {ATTR_TEMPERATURE: 22.0})])
    calls = await setup(hass)
    assert hass.states.get(ENTITY).state == HVACMode.OFF
    assert not calls.positions()
    assert len(calls.manual("turn_off")) == 4


async def test_restores_draught_minimum(hass: HomeAssistant):
    mock_restore_cache_with_extra_data(
        hass,
        [
            (
                State("number.office_heating_trv_3_draught_minimum", "16.0"),
                {
                    "native_max_value": 100,
                    "native_min_value": 0,
                    "native_step": 1,
                    "native_unit_of_measurement": "%",
                    "native_value": 16.0,
                },
            )
        ],
    )
    calls = await setup(hass)
    assert calls.positions()["office_trv_3"] == [10]


BOILER = "sensor.boiler_temperature"


async def test_radiators_closed_while_heat_source_cold(hass: HomeAssistant, freezer):
    hass.states.async_set(BOILER, "72.0")
    calls = await setup(
        hass, room="21.5", config=room_config(heat_source_temp=BOILER)
    )
    assert calls.positions()["office_trv_3"] == [20]
    assert hass.states.get(ENTITY).attributes["heat_source_low"] is False
    await tick(hass, freezer, 15)
    integral = hass.states.get(ENTITY).attributes["integral"]
    assert integral == 5.0

    # Out of pellets: below 50 °C the radiators are closed, the draught
    # minimum too, and the controller stops winding up
    calls.clear()
    hass.states.async_set(BOILER, "49.9")
    await hass.async_block_till_done()
    assert calls.positions() == {trv: [0] for trv in TRVS}
    state = hass.states.get(ENTITY)
    assert state.attributes["control_reason"] == "heat_source_low"
    assert state.attributes["heat_source_low"] is True
    await tick(hass, freezer, 60)
    assert calls.positions() == {trv: [0] for trv in TRVS}
    assert hass.states.get(ENTITY).attributes["integral"] == integral

    # A missing reading changes nothing; warm again only from 55 °C
    hass.states.async_set(BOILER, STATE_UNAVAILABLE)
    await tick(hass, freezer, 1)
    hass.states.async_set(BOILER, "54.9")
    await tick(hass, freezer, 1)
    assert hass.states.get(ENTITY).attributes["control_reason"] == "heat_source_low"
    calls.clear()
    hass.states.async_set(BOILER, "55.0")
    await hass.async_block_till_done()
    assert hass.states.get(ENTITY).attributes["control_reason"] == "controlling"
    assert calls.positions()["office_trv_3"] == [25]
    assert calls.positions()["office_trv_1"] == [25]


async def test_heat_source_cold_restored(hass: HomeAssistant, freezer):
    """A restart while the boiler is cold, and its temperature not yet read."""
    mock_restore_cache_with_extra_data(
        hass,
        [
            (
                State(ENTITY, HVACMode.HEAT, {ATTR_TEMPERATURE: 22.5}),
                {"pi": {"integral": 12.0}, "trvs": {}, "heat_source_low": True},
            )
        ],
    )
    hass.states.async_set(BOILER, STATE_UNAVAILABLE)
    calls = await setup(
        hass, room="21.5", config=room_config(heat_source_temp=BOILER)
    )
    assert calls.positions() == {trv: [0] for trv in TRVS}
    assert hass.states.get(ENTITY).attributes["control_reason"] == "heat_source_low"


async def test_floor_left_alone_while_heat_source_cold(hass: HomeAssistant, freezer):
    hass.states.async_set(BOILER, "40.0")
    config = floor_config()
    config[DOMAIN]["room_heating"][0]["heat_source_temp"] = BOILER
    await setup_floor(hass, room="22.0", config=config)
    for trv in TRVS:
        await report(hass, trv, 40)
    await tick(hass, freezer, 240)
    # The radiators would raise the floor setpoint, but they are closed
    assert floor_setpoints(hass) == [32.5, 32.5]
    assert hass.states.get(ENTITY).attributes["floor_reason"] == "heat_source_low"


# Floor loop: real floor thermostats from the same integration

LOOPS = ["climate.office_floor_loop_1", "climate.office_floor_loop_2"]
COMFORT = "number.office_heating_floor_comfort_minimum"


def floor_config(**floor) -> dict:
    room = dict(CONFIG[DOMAIN]["room_heating"][0])
    room["floor"] = {"thermostats": LOOPS, "comfort_min": 32, "max": 33, **floor}
    return {
        DOMAIN: {
            "floor_heating": [
                {
                    "id": f"loop_{n}",
                    "name": f"Office floor loop {n}",
                    "floor_temp": f"sensor.floor_{n}",
                    "valve": f"valve.loop_{n}",
                    "setpoint": 32.5,
                }
                for n in (1, 2)
            ],
            "room_heating": [room],
        }
    }


async def setup_floor(hass: HomeAssistant, *, room="23.1", config=None) -> Calls:
    for n in (1, 2):
        hass.states.async_set(f"sensor.floor_{n}", "32.5")
        hass.states.async_set(f"valve.loop_{n}", "closed")
    async_mock_service(hass, "valve", "open_valve")
    async_mock_service(hass, "valve", "close_valve")
    hass.states.async_set(ROOM, room)
    hass.states.async_set(ROOM_2, "21.0")
    hass.states.async_set(WEATHER, "cloudy", WEATHER_ATTRIBUTES)
    for trv in TRVS:
        hass.states.async_set(manual_entity(trv), "on")
        hass.states.async_set(position_entity(trv), "0")
    assert await async_setup_component(hass, "number", {})
    async_mock_service(hass, "switch", "turn_on")
    async_mock_service(hass, "switch", "turn_off")
    calls = Calls(hass)
    assert await async_setup_component(hass, DOMAIN, config or floor_config())
    await hass.async_block_till_done()
    return calls


def floor_setpoints(hass: HomeAssistant) -> list[float]:
    return [hass.states.get(loop).attributes[ATTR_TEMPERATURE] for loop in LOOPS]


async def test_floor_lowered_when_room_warm(hass: HomeAssistant, freezer):
    await setup_floor(hass, room="23.1")
    state = hass.states.get(ENTITY)
    assert state.attributes["floor_setpoint"] == 32.5
    assert state.attributes["floor_comfort_min"] == 32.0
    assert state.attributes["floor_max"] == 33
    assert state.attributes["floor_raise_above"] == 15.0
    assert float(hass.states.get(COMFORT).state) == 32.0

    # Radiators at their minimum and the room 0.6 °C above target: lowered
    # after 2 hours, then every 2 hours, down to the comfort minimum
    await tick(hass, freezer, 119)
    assert floor_setpoints(hass) == [32.5, 32.5]
    await tick(hass, freezer, 1)
    assert floor_setpoints(hass) == [32.3, 32.3]
    assert hass.states.get(ENTITY).attributes["floor_reason"] == "lower"
    await tick(hass, freezer, 120)
    assert floor_setpoints(hass) == [32.1, 32.1]
    await tick(hass, freezer, 120)
    assert floor_setpoints(hass) == [32.0, 32.0]
    await tick(hass, freezer, 120)
    assert floor_setpoints(hass) == [32.0, 32.0]
    assert hass.states.get(ENTITY).attributes["floor_reason"] == "at_comfort_min"


async def test_floor_raised_when_radiators_work(hass: HomeAssistant, freezer):
    await setup_floor(hass, room="22.0")
    # The radiators are well open: 40 % against minimums of 5, 5, 0, 0
    for trv in TRVS:
        await report(hass, trv, 40)
    await tick(hass, freezer, 120)
    assert floor_setpoints(hass) == [32.7, 32.7]
    assert hass.states.get(ENTITY).attributes["floor_reason"] == "raise"
    for _ in range(3):
        await tick(hass, freezer, 120)
    assert floor_setpoints(hass) == [33.0, 33.0]


async def test_floor_kept_when_room_at_target(hass: HomeAssistant, freezer):
    await setup_floor(hass, room="22.5")
    await tick(hass, freezer, 120)
    assert floor_setpoints(hass) == [32.5, 32.5]
    assert hass.states.get(ENTITY).attributes["floor_reason"] == "keep"


async def test_floor_follows_raised_comfort_minimum(hass: HomeAssistant):
    await setup_floor(hass)
    await hass.services.async_call(
        "number", "set_value", {ATTR_ENTITY_ID: COMFORT, "value": 32.8}, blocking=True
    )
    await hass.async_block_till_done()
    assert floor_setpoints(hass) == [32.8, 32.8]
    assert hass.states.get(ENTITY).attributes["floor_reason"] == "comfort_min_raised"


async def test_floor_below_comfort_minimum_at_start(hass: HomeAssistant):
    mock_restore_cache(hass, [State(LOOPS[0], HVACMode.HEAT, {ATTR_TEMPERATURE: 31.0})])
    await setup_floor(hass)
    assert floor_setpoints(hass) == [32.0, 32.0]


async def test_floor_setpoint_changed_by_hand_is_overwritten(hass: HomeAssistant, freezer):
    await setup_floor(hass, room="22.5")
    await tick(hass, freezer, 15)
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        SERVICE_SET_TEMPERATURE,
        {ATTR_ENTITY_ID: LOOPS[1], ATTR_TEMPERATURE: 30.0},
        blocking=True,
    )
    assert floor_setpoints(hass) == [32.5, 30.0]
    await tick(hass, freezer, 1)
    assert floor_setpoints(hass) == [32.5, 32.5]


async def test_floor_left_alone_when_off(hass: HomeAssistant, freezer):
    mock_restore_cache(hass, [State(ENTITY, HVACMode.OFF, {ATTR_TEMPERATURE: 22.5})])
    await setup_floor(hass, room="23.1")
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        SERVICE_SET_TEMPERATURE,
        {ATTR_ENTITY_ID: LOOPS[1], ATTR_TEMPERATURE: 30.0},
        blocking=True,
    )
    await tick(hass, freezer, 240)
    assert floor_setpoints(hass) == [32.5, 30.0]
    assert hass.states.get(ENTITY).attributes["floor_reason"] == "waiting"


async def test_floor_restored(hass: HomeAssistant, freezer):
    mock_restore_cache_with_extra_data(
        hass,
        [
            (
                State(ENTITY, HVACMode.HEAT, {ATTR_TEMPERATURE: 22.5}),
                {
                    "pi": {"integral": 0.0},
                    "trvs": {},
                    "floor": {"setpoint": 32.3, "last_change": None},
                },
            ),
            (
                State(COMFORT, "31.5"),
                {
                    "native_max_value": 35,
                    "native_min_value": 15,
                    "native_step": 0.1,
                    "native_unit_of_measurement": "°C",
                    "native_value": 31.5,
                },
            ),
        ],
    )
    await setup_floor(hass, room="23.1")
    assert floor_setpoints(hass) == [32.3, 32.3]
    assert hass.states.get(ENTITY).attributes["floor_comfort_min"] == 31.5
    for _ in range(5):
        await tick(hass, freezer, 120)
    assert floor_setpoints(hass) == [31.5, 31.5]


async def test_config_rejects_comfort_min_above_max(hass: HomeAssistant):
    assert not await async_setup_component(
        hass, DOMAIN, floor_config(comfort_min=34)
    )
