"""Floor heating thermostats driving an on/off valve."""

from datetime import datetime, timedelta
import logging
from typing import Any

from homeassistant.components.climate import (
    ATTR_HVAC_MODE,
    ClimateEntity,
    ClimateEntityFeature,
    HVACAction,
    HVACMode,
)
from homeassistant.components.valve import ValveState
from homeassistant.const import (
    ATTR_ENTITY_ID,
    ATTR_TEMPERATURE,
    CONF_ID,
    CONF_NAME,
    SERVICE_CLOSE_VALVE,
    SERVICE_OPEN_VALVE,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
    UnitOfTemperature,
)
from homeassistant.core import Event, EventStateChangedData, HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.event import (
    async_track_state_change_event,
    async_track_time_interval,
)
from homeassistant.helpers.restore_state import (
    ExtraStoredData,
    RestoredExtraData,
    RestoreEntity,
)
from homeassistant.helpers.typing import ConfigType, DiscoveryInfoType
from homeassistant.util import dt as dt_util

from .const import (
    CONF_ADAPTIVE,
    CONF_COLD_TOLERANCE,
    CONF_CONTROL,
    CONF_COOLING_COEFFICIENT,
    CONF_DEAD_TIME,
    CONF_FLOOR_TEMP,
    CONF_HEATING_COEFFICIENT,
    CONF_HOT_TOLERANCE,
    CONF_INFLOW_TEMP,
    CONF_LAG,
    CONF_MAX_TEMP,
    CONF_MIN_SWITCH_INTERVAL,
    CONF_MIN_TEMP,
    CONF_OUTFLOW_TEMP,
    CONF_REVERSE_FLOW_MARGIN,
    CONF_INFLOW_MARGIN,
    CONF_ROOM_TEMP,
    CONF_SETPOINT,
    CONF_VALVE,
    CONTROL_PREDICTIVE,
    DOMAIN,
    INFLOW_ADVICE_DUTY,
)
from .floor_control import Decision, Forecast, ValveCommand, decide
from .room_heating import RoomHeating
from .floor_model import (
    STEP,
    FloorModel,
    History,
    Measurements,
    RateEstimator,
    forecast,
    required_inflow,
    time_weighted_mean,
)

_LOGGER = logging.getLogger(__name__)

# How long the floor sensor may be unavailable before closing the valve
SENSOR_GRACE = timedelta(minutes=5)
# Inflow and outflow temperatures are averaged over this window for the reverse
# flow check. The sensors update a moment apart, so a quick inflow drop looks
# like reverse flow until the outflow sensor catches up.
FLOW_WINDOW = timedelta(minutes=5)
# The forecast assumes the inflow and room temperatures stay at their mean over
# this window (the inflow while the valve was open)
INPUT_WINDOW = timedelta(minutes=30)
# Histories kept across restarts: (key in the saved data, Measurements field)
SAVED_HISTORIES = (
    ("valve_history", "valves"),
    ("floor_temp_history", "floor"),
    ("inflow_history", "inflow"),
    ("room_temp_history", "room"),
)


async def async_setup_platform(
    hass: HomeAssistant,
    config: ConfigType,
    async_add_entities: AddEntitiesCallback,
    discovery_info: DiscoveryInfoType | None = None,
) -> None:
    """Set up floor thermostats and room heating from the integration's YAML config."""
    if discovery_info is None:
        return
    entities: list[ClimateEntity] = [
        FloorThermostat(conf) for conf in discovery_info["floor_heating"]
    ]
    entities.extend(RoomHeating(room) for room in discovery_info["rooms"])
    async_add_entities(entities)


class FloorThermostat(ClimateEntity, RestoreEntity):
    """Thermostat keeping a floor at a setpoint by opening/closing a valve."""

    _attr_should_poll = False
    _attr_hvac_modes = [HVACMode.HEAT, HVACMode.OFF]
    _attr_supported_features = (
        ClimateEntityFeature.TARGET_TEMPERATURE
        | ClimateEntityFeature.TURN_ON
        | ClimateEntityFeature.TURN_OFF
    )
    _attr_temperature_unit = UnitOfTemperature.CELSIUS
    _attr_target_temperature_step = 0.1

    def __init__(self, conf: ConfigType) -> None:
        self._attr_unique_id = f"{DOMAIN}_floor_{conf[CONF_ID]}"
        self._attr_name = conf.get(CONF_NAME, conf[CONF_ID])
        self._floor_temp_entity: str = conf[CONF_FLOOR_TEMP]
        self._valve_entity: str = conf[CONF_VALVE]
        self._inflow_entity: str | None = conf.get(CONF_INFLOW_TEMP)
        self._outflow_entity: str | None = conf.get(CONF_OUTFLOW_TEMP)
        self._room_entity: str | None = conf.get(CONF_ROOM_TEMP)
        self._cold_tolerance: float = conf[CONF_COLD_TOLERANCE]
        self._hot_tolerance: float = conf[CONF_HOT_TOLERANCE]
        self._reverse_flow_margin: float = conf[CONF_REVERSE_FLOW_MARGIN]
        self._inflow_margin: float = conf[CONF_INFLOW_MARGIN]
        self._attr_min_temp = conf[CONF_MIN_TEMP]
        self._attr_max_temp = conf[CONF_MAX_TEMP]
        self._attr_target_temperature = conf[CONF_SETPOINT]
        self._attr_hvac_mode = HVACMode.HEAT
        self._decision: Decision | None = None
        self._forecast: Forecast | None = None
        self._required_inflow: float | None = None
        self._model: FloorModel | None = None
        if conf[CONF_CONTROL] == CONTROL_PREDICTIVE:
            self._model = FloorModel(
                dead_time=conf[CONF_DEAD_TIME],
                lag=conf[CONF_LAG],
                heating_coefficient=conf[CONF_HEATING_COEFFICIENT],
                cooling_coefficient=conf[CONF_COOLING_COEFFICIENT],
            )
        self._min_switch_interval = conf[CONF_MIN_SWITCH_INTERVAL]
        self._measured = Measurements()
        self._estimator: RateEstimator | None = None
        if self._model is not None and conf[CONF_ADAPTIVE]:
            self._estimator = RateEstimator(self._model)
        self._last_sample: datetime | None = None
        self._floor_unavailable_since: datetime | None = None
        self._outflow: History[float | None] = History()

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()

        if (last_state := await self.async_get_last_state()) is not None:
            if (temp := last_state.attributes.get(ATTR_TEMPERATURE)) is not None:
                self._attr_target_temperature = float(temp)
            if last_state.state in self._attr_hvac_modes:
                self._attr_hvac_mode = HVACMode(last_state.state)
        if (extra := await self.async_get_last_extra_data()) is not None:
            data = extra.as_dict()
            for key, history in SAVED_HISTORIES:
                if key in data:
                    setattr(self._measured, history, _parse_history(data[key]))
            if self._estimator is not None and "estimator" in data:
                self._estimator.restore(data["estimator"])
        if (state := self.hass.states.get(self._valve_entity)) is not None:
            self._record_valve(state.state, state.last_changed)
        if (state := self.hass.states.get(self._floor_temp_entity)) is not None:
            self._measured.floor.add(state.last_changed, self.current_temperature)
        for entity, history in self._sensor_histories:
            if (state := self.hass.states.get(entity)) is not None:
                history.add(state.last_changed, self._float_state(entity))

        self.async_on_remove(
            async_track_state_change_event(
                self.hass, self._watched_entities, self._async_state_changed
            )
        )
        # The forecast changes with time, not only with sensor updates, and an
        # unavailable sensor needs to be acted on after SENSOR_GRACE
        self.async_on_remove(
            async_track_time_interval(
                self.hass, self._async_tick, STEP, cancel_on_shutdown=True
            )
        )
        await self._async_control()

    @property
    def extra_restore_state_data(self) -> ExtraStoredData:
        data: dict[str, Any] = {
            key: _dump_history(getattr(self._measured, history))
            for key, history in SAVED_HISTORIES
        }
        if self._estimator is not None:
            data["estimator"] = self._estimator.as_dict()
        return RestoredExtraData(data)

    @property
    def _watched_entities(self) -> list[str]:
        return [
            entity
            for entity in (
                self._floor_temp_entity,
                self._valve_entity,
                self._inflow_entity,
                self._outflow_entity,
                self._room_entity,
            )
            if entity is not None
        ]

    @property
    def _sensor_histories(self) -> list[tuple[str, History[float | None]]]:
        return [
            (entity, history)
            for entity, history in (
                (self._inflow_entity, self._measured.inflow),
                (self._outflow_entity, self._outflow),
                (self._room_entity, self._measured.room),
            )
            if entity is not None
        ]

    @property
    def current_temperature(self) -> float | None:
        return self._float_state(self._floor_temp_entity)

    @property
    def hvac_action(self) -> HVACAction:
        if self._attr_hvac_mode == HVACMode.OFF:
            return HVACAction.OFF
        if self._valve_state() == ValveState.OPEN:
            return HVACAction.HEATING
        return HVACAction.IDLE

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return {
            "valve": self._valve_entity,
            "inflow_temperature": self._float_state(self._inflow_entity),
            "outflow_temperature": self._float_state(self._outflow_entity),
            "room_temperature": self._float_state(self._room_entity),
            "required_inflow_temperature": (
                round(self._required_inflow, 1) if self._required_inflow else None
            ),
            "control_reason": self._decision.reason if self._decision else None,
            **(
                {
                    "forecast_max_if_closed": round(self._forecast.max_if_closed, 2),
                    "forecast_min_if_open": round(self._forecast.min_if_open, 2),
                }
                if self._forecast
                else {}
            ),
            **(
                {
                    "estimated_heating_coefficient": round(
                        self._estimator.heating_coefficient, 4
                    ),
                    "estimated_cooling_coefficient": round(
                        self._estimator.cooling_coefficient, 4
                    ),
                }
                if self._estimator
                else {}
            ),
        }

    async def async_set_temperature(self, **kwargs: Any) -> None:
        if (hvac_mode := kwargs.get(ATTR_HVAC_MODE)) is not None:
            self._attr_hvac_mode = HVACMode(hvac_mode)
        if (temp := kwargs.get(ATTR_TEMPERATURE)) is not None:
            self._attr_target_temperature = float(temp)
        await self._async_control()

    async def async_set_hvac_mode(self, hvac_mode: HVACMode) -> None:
        self._attr_hvac_mode = hvac_mode
        await self._async_control()

    @callback
    def _async_state_changed(self, event: Event[EventStateChangedData]) -> None:
        if event.data["entity_id"] == self._valve_entity and (
            new_state := event.data["new_state"]
        ):
            self._record_valve(new_state.state, new_state.last_changed)
        if event.data["entity_id"] == self._floor_temp_entity and (
            new_state := event.data["new_state"]
        ):
            self._measured.floor.add(new_state.last_changed, self.current_temperature)
        for entity, history in self._sensor_histories:
            if event.data["entity_id"] == entity and (
                new_state := event.data["new_state"]
            ):
                history.add(new_state.last_changed, self._float_state(entity))
        self.hass.async_create_task(self._async_control())

    @callback
    def _async_tick(self, now: datetime) -> None:
        if self._estimator is not None and (
            self._last_sample is None
            or now - self._last_sample >= RateEstimator.INTERVAL
        ):
            self._last_sample = now
            if self._estimator.sample(self._measured, now):
                _LOGGER.debug(
                    "%s: estimated heating %.4f, cooling %.4f per hour",
                    self.entity_id,
                    self._estimator.heating_coefficient,
                    self._estimator.cooling_coefficient,
                )
        self.hass.async_create_task(self._async_control())

    def _record_valve(self, state: str, when: datetime) -> None:
        if state in (ValveState.OPEN, ValveState.OPENING):
            self._measured.valves.add(when, True)
        elif state in (ValveState.CLOSED, ValveState.CLOSING):
            self._measured.valves.add(when, False)

    def _prune(self, now: datetime) -> None:
        """Forget history that is no longer needed."""
        self._outflow.prune(now - FLOW_WINDOW)
        if self._model is None:
            self._measured.prune(now - max(FLOW_WINDOW, INPUT_WINDOW))
            return
        # The estimator's window, or the time since the last valve change, plus
        # the model's memory before that
        keep = max(self._min_switch_interval, RateEstimator.WINDOW, INPUT_WINDOW)
        self._measured.prune(now - self._model.memory - keep)

    def _make_forecast(self, now: datetime, floor_temp: float | None) -> Forecast | None:
        if self._model is None or floor_temp is None:
            return None
        model = self._estimator.model if self._estimator else self._model
        valve_open = self._measured.valves.state_at(now)
        inflow_temp = self._measured.effective_inflow(now, INPUT_WINDOW)
        room_temp = time_weighted_mean(self._measured.room, now - INPUT_WINDOW, now)
        if valve_open is None or inflow_temp is None or room_temp is None:
            return None
        last_change = self._measured.valves.last_change

        def run(assume_open: bool) -> tuple[float, float]:
            return forecast(
                model, self._measured, now, floor_temp, inflow_temp, room_temp, assume_open
            )

        return Forecast(
            valve_open=valve_open,
            max_if_closed=run(False)[1],
            min_if_open=run(True)[0],
            can_switch=last_change is None
            or now - last_change >= self._min_switch_interval,
        )

    def _make_required_inflow(self, now: datetime) -> float | None:
        """Inflow temperature needed to hold the setpoint, with some headroom."""
        if self._model is None or self._attr_hvac_mode != HVACMode.HEAT:
            return None
        room_temp = time_weighted_mean(self._measured.room, now - INPUT_WINDOW, now)
        if room_temp is None:
            return None
        model = self._estimator.model if self._estimator else self._model
        return required_inflow(
            model, self._attr_target_temperature, room_temp, INFLOW_ADVICE_DUTY
        )

    async def _async_control(self) -> None:
        now = dt_util.utcnow()
        if self.current_temperature is None:
            if self._floor_unavailable_since is None:
                self._floor_unavailable_since = now
        else:
            self._floor_unavailable_since = None
        self._prune(now)
        inflow_temp = time_weighted_mean(self._measured.inflow, now - FLOW_WINDOW, now)
        outflow_temp = time_weighted_mean(self._outflow, now - FLOW_WINDOW, now)
        self._forecast = self._make_forecast(now, self.current_temperature)
        self._required_inflow = self._make_required_inflow(now)
        decision = decide(
            enabled=self._attr_hvac_mode == HVACMode.HEAT,
            setpoint=self._attr_target_temperature,
            floor_temp=self.current_temperature,
            inflow_temp=inflow_temp,
            outflow_temp=outflow_temp,
            cold_tolerance=self._cold_tolerance,
            hot_tolerance=self._hot_tolerance,
            reverse_flow_margin=self._reverse_flow_margin,
            inflow_margin=self._inflow_margin,
            forecast=self._forecast,
            wait_for_sensor=self._floor_unavailable_since is not None
            and now - self._floor_unavailable_since < SENSOR_GRACE,
        )
        if decision != self._decision:
            _LOGGER.info("%s: %s (%s)", self.entity_id, decision.command, decision.reason)
        self._decision = decision
        self.async_write_ha_state()

        valve_state = self._valve_state()
        if valve_state is None:
            _LOGGER.debug("%s: %s unavailable", self.entity_id, self._valve_entity)
            return
        if decision.command == ValveCommand.OPEN and valve_state not in (
            ValveState.OPEN,
            ValveState.OPENING,
        ):
            await self._async_call_valve(SERVICE_OPEN_VALVE)
        elif decision.command == ValveCommand.CLOSE and valve_state not in (
            ValveState.CLOSED,
            ValveState.CLOSING,
        ):
            await self._async_call_valve(SERVICE_CLOSE_VALVE)

    async def _async_call_valve(self, service: str) -> None:
        await self.hass.services.async_call(
            "valve",
            service,
            {ATTR_ENTITY_ID: self._valve_entity},
            blocking=False,
            context=self._context,
        )

    def _valve_state(self) -> str | None:
        state = self.hass.states.get(self._valve_entity)
        if state is None or state.state in (STATE_UNAVAILABLE, STATE_UNKNOWN):
            return None
        return state.state

    def _float_state(self, entity_id: str | None) -> float | None:
        if entity_id is None:
            return None
        state = self.hass.states.get(entity_id)
        if state is None:
            return None
        try:
            return float(state.state)
        except ValueError:
            return None


def _parse_history[T](data: list) -> History[T]:
    return History(
        [
            (when, value)
            for timestamp, value in data
            if (when := dt_util.parse_datetime(timestamp)) is not None
        ]
    )


def _dump_history(history: History) -> list:
    return [(when.isoformat(), value) for when, value in history.as_list()]
