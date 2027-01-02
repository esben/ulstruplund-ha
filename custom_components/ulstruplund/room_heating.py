"""Room heating: keeps a room at a target temperature with radiators.

The TRVs are put in manual mode, and their valve positions are set from a PI
controller on the room temperature, never below each radiator's draught
minimum. See docs/room-heating.md.
"""

import asyncio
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
from homeassistant.const import (
    ATTR_ENTITY_ID,
    ATTR_TEMPERATURE,
    CONF_ID,
    CONF_NAME,
    SERVICE_TURN_OFF,
    SERVICE_TURN_ON,
    STATE_OFF,
    STATE_ON,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
    UnitOfSpeed,
    UnitOfTemperature,
)
from homeassistant.core import (
    CALLBACK_TYPE,
    Event,
    EventStateChangedData,
    HomeAssistant,
    callback,
)
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.event import (
    async_track_state_change_event,
    async_track_time_interval,
)
from homeassistant.helpers.restore_state import (
    ExtraStoredData,
    RestoredExtraData,
    RestoreEntity,
)
from homeassistant.helpers.start import async_at_started
from homeassistant.helpers.typing import ConfigType
from homeassistant.util import dt as dt_util
from homeassistant.util.unit_conversion import SpeedConverter, TemperatureConverter

from .const import (
    CONF_COMFORT_MIN,
    CONF_DRAUGHT_CAP,
    CONF_DRAUGHT_MIN,
    CONF_DRAUGHT_OFF_TEMP,
    CONF_DRAUGHT_REF_TEMP,
    CONF_DRAUGHT_REF_WIND,
    CONF_FLOOR,
    CONF_HEAT_SOURCE_MIN,
    CONF_HEAT_SOURCE_TEMP,
    CONF_INTEGRAL_TIME,
    CONF_INTERVAL,
    CONF_KP,
    CONF_LOWER_MARGIN,
    CONF_MAX,
    CONF_MAX_POSITION,
    CONF_MAX_TEMP,
    CONF_MIN_TEMP,
    CONF_MIN_WRITE_INTERVAL,
    CONF_OVERRIDE_DURATION,
    CONF_POSITION_DEADBAND,
    CONF_RADIATORS,
    CONF_RAISE_ABOVE,
    CONF_ROOM_TEMP,
    CONF_STEP,
    CONF_TARGET,
    CONF_THERMOSTATS,
    CONF_TRV,
    CONF_WEATHER,
    DOMAIN,
)
from .floor_model import History, time_weighted_mean
from .room_control import (
    DraughtSettings,
    FloorReason,
    FloorSettings,
    PiController,
    Reason,
    TrvTracker,
    draught_factor,
    draught_minimum,
    floor_decision,
)

_LOGGER = logging.getLogger(__name__)

STEP = timedelta(minutes=1)
# How long all room sensors may be unavailable before the TRVs are handed back
ROOM_SENSOR_GRACE = timedelta(minutes=15)
# The outdoor temperature and wind speed are averaged over this window
WEATHER_WINDOW = timedelta(hours=1)
# Without weather data, the last draught factor is used for this long
WEATHER_GRACE = timedelta(hours=3)
# How long to wait before asking a TRV again to go into manual mode
MANUAL_RETRY = timedelta(minutes=5)
# A floor thermostat whose setpoint differs from the floor setpoint is set
# again after this long, e.g. when it did not take it
FLOOR_RESEND = timedelta(minutes=10)
# How long to wait for the number entities to restore the draught minimums
SETTINGS_TIMEOUT = 60
# The heat source counts as warm again this much above its minimum, so that
# it is not switched back and forth while it hovers around the minimum.
HEAT_SOURCE_HYSTERESIS = 5.0


COMFORT_MIN_KEY = "floor_comfort_min"


class RadiatorSettings:
    """A radiator's TRV and its draught minimum (changeable in the UI)."""

    def __init__(self, conf: ConfigType) -> None:
        self.trv: str = conf[CONF_TRV]
        self.name: str = conf.get(CONF_NAME, self.trv)
        self.draught_min: float = conf[CONF_DRAUGHT_MIN]

    @property
    def manual_mode_entity(self) -> str:
        return f"switch.{self.trv}_manual_mode"

    @property
    def position_entity(self) -> str:
        return f"number.{self.trv}_valve_position"

    @property
    def climate_entity(self) -> str:
        return f"climate.{self.trv}"


class RoomSettings:
    """Settings of a room shared by its climate and number entities."""

    def __init__(self, conf: ConfigType) -> None:
        self.conf = conf
        self.id: str = conf[CONF_ID]
        self.name: str = conf.get(CONF_NAME, self.id)
        self.radiators = [RadiatorSettings(radiator) for radiator in conf[CONF_RADIATORS]]
        self.floor: ConfigType | None = conf.get(CONF_FLOOR)
        # Comfort minimum for the floor (changeable in the UI)
        self.comfort_min: float | None = (
            self.floor[CONF_COMFORT_MIN] if self.floor is not None else None
        )
        self._listeners: list[CALLBACK_TYPE] = []
        # Set when the number entities have restored their values
        self.restored = asyncio.Event()
        self._pending = {radiator.trv for radiator in self.radiators}
        if self.floor is not None:
            self._pending.add(COMFORT_MIN_KEY)

    @callback
    def async_restored(self, key: str) -> None:
        """A number entity has restored its value (key: TRV or COMFORT_MIN_KEY)."""
        self._pending.discard(key)
        if not self._pending:
            self.restored.set()

    def async_add_listener(self, listener: CALLBACK_TYPE) -> CALLBACK_TYPE:
        self._listeners.append(listener)
        return lambda: self._listeners.remove(listener)

    @callback
    def async_changed(self) -> None:
        for listener in list(self._listeners):
            listener()


class RoomHeating(ClimateEntity, RestoreEntity):
    """Keeps a room at a target temperature by setting radiator valve positions."""

    _attr_should_poll = False
    _attr_hvac_modes = [HVACMode.HEAT, HVACMode.OFF]
    _attr_supported_features = (
        ClimateEntityFeature.TARGET_TEMPERATURE
        | ClimateEntityFeature.TURN_ON
        | ClimateEntityFeature.TURN_OFF
    )
    _attr_temperature_unit = UnitOfTemperature.CELSIUS
    _attr_target_temperature_step = 0.1

    def __init__(self, settings: RoomSettings) -> None:
        conf = settings.conf
        self._settings = settings
        self._attr_unique_id = f"{DOMAIN}_room_{settings.id}"
        self._attr_name = settings.name
        self._room_entities: list[str] = conf[CONF_ROOM_TEMP]
        self._weather_entity: str | None = conf.get(CONF_WEATHER)
        self._heat_source_entity: str | None = conf.get(CONF_HEAT_SOURCE_TEMP)
        self._heat_source_min: float = conf[CONF_HEAT_SOURCE_MIN]
        self._heat_source_low = False
        self._attr_min_temp = conf[CONF_MIN_TEMP]
        self._attr_max_temp = conf[CONF_MAX_TEMP]
        self._attr_target_temperature = conf[CONF_TARGET]
        self._attr_hvac_mode = HVACMode.HEAT
        self._max_position: int = conf[CONF_MAX_POSITION]
        self._pi = PiController(
            conf[CONF_KP], conf[CONF_INTEGRAL_TIME], self._max_position
        )
        self._draught = DraughtSettings(
            off_temp=conf[CONF_DRAUGHT_OFF_TEMP],
            ref_temp=conf[CONF_DRAUGHT_REF_TEMP],
            ref_wind=conf[CONF_DRAUGHT_REF_WIND],
            cap=conf[CONF_DRAUGHT_CAP],
        )
        self._deadband: int = conf[CONF_POSITION_DEADBAND]
        self._min_write_interval: timedelta = conf[CONF_MIN_WRITE_INTERVAL]
        self._override_duration: timedelta = conf[CONF_OVERRIDE_DURATION]
        self._trackers = {radiator.trv: TrvTracker() for radiator in settings.radiators}
        # Whether a TRV has been handed back to its own control (auto mode)
        self._released = {radiator.trv: False for radiator in settings.radiators}
        self._available = {radiator.trv: False for radiator in settings.radiators}
        # When a TRV was last asked to go into manual mode, until it is in it
        self._manual_requested: dict[str, datetime] = {}
        self._outdoor_temp: History[float | None] = History()
        self._wind_speed: History[float | None] = History()
        self._factor = 1.0
        self._factor_at: datetime | None = None
        self._last_tick: datetime | None = None
        self._room_unavailable_since: datetime | None = None
        self._reason = Reason.OFF
        self._started = False
        floor = settings.floor
        self._floor_thermostats: list[str] = floor[CONF_THERMOSTATS] if floor else []
        self._floor_max: float | None = floor[CONF_MAX] if floor else None
        self._floor_interval: timedelta = floor[CONF_INTERVAL] if floor else timedelta(0)
        self._floor_settings = (
            FloorSettings(
                step=floor[CONF_STEP],
                raise_above=floor[CONF_RAISE_ABOVE],
                lower_margin=floor[CONF_LOWER_MARGIN],
            )
            if floor
            else FloorSettings()
        )
        self._floor_setpoint: float | None = None
        self._floor_last_change: datetime | None = None
        self._floor_reason = FloorReason.WAITING
        # Start of the window the next floor decision averages over
        self._floor_window_start: datetime | None = None
        self._excess: History[float | None] = History()
        self._room_history: History[float | None] = History()
        # What was last sent to each floor thermostat, and when
        self._floor_sent: dict[str, tuple[float, datetime]] = {}

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        if (last_state := await self.async_get_last_state()) is not None:
            if (temp := last_state.attributes.get(ATTR_TEMPERATURE)) is not None:
                self._attr_target_temperature = float(temp)
            if last_state.state in self._attr_hvac_modes:
                self._attr_hvac_mode = HVACMode(last_state.state)
        if (extra := await self.async_get_last_extra_data()) is not None:
            data = extra.as_dict()
            self._pi.restore(data.get("pi", {}))
            for trv, saved in data.get("trvs", {}).items():
                if trv in self._trackers and (until := saved.get("override_until")):
                    self._trackers[trv].override_until = dt_util.parse_datetime(until)
            floor = data.get("floor", {})
            if (setpoint := floor.get("setpoint")) is not None:
                self._floor_setpoint = float(setpoint)
            if last_change := floor.get("last_change"):
                self._floor_last_change = dt_util.parse_datetime(last_change)
            # The boiler temperature may not be read for a while after a
            # restart: a cold boiler stays cold until it is read warm.
            if self._heat_source_entity is not None:
                self._heat_source_low = bool(data.get("heat_source_low", False))
        self.async_on_remove(async_at_started(self.hass, self._async_at_started))

    @callback
    def _async_at_started(self, hass: HomeAssistant) -> None:
        task = self.hass.async_create_task(self._async_start())
        self.async_on_remove(task.cancel)

    async def _async_start(self) -> None:
        # Start once the number entities have restored the draught minimums
        try:
            async with asyncio.timeout(SETTINGS_TIMEOUT):
                await self._settings.restored.wait()
        except TimeoutError:
            _LOGGER.warning(
                "%s: draught minimums not restored, using the configured ones",
                self.entity_id,
            )
        self._started = True
        now = dt_util.utcnow()
        self._last_tick = now
        if self._weather_entity is not None:
            self._record_weather(now)
        for radiator in self._settings.radiators:
            self._available[radiator.trv] = self._position(radiator) is not None
        self.async_on_remove(
            async_track_state_change_event(
                self.hass, self._watched_entities, self._async_state_changed
            )
        )
        self.async_on_remove(
            async_track_time_interval(
                self.hass, self._async_tick, STEP, cancel_on_shutdown=True
            )
        )
        self.async_on_remove(self._settings.async_add_listener(self._async_settings_changed))
        self.hass.async_create_task(self._async_control(now))

    @property
    def extra_restore_state_data(self) -> ExtraStoredData:
        return RestoredExtraData(
            {
                "pi": self._pi.as_dict(),
                "heat_source_low": self._heat_source_low,
                "trvs": {trv: tracker.as_dict() for trv, tracker in self._trackers.items()},
                "floor": {
                    "setpoint": self._floor_setpoint,
                    "last_change": self._floor_last_change.isoformat()
                    if self._floor_last_change
                    else None,
                },
            }
        )

    @property
    def _watched_entities(self) -> list[str]:
        entities = list(self._room_entities)
        if self._weather_entity is not None:
            entities.append(self._weather_entity)
        if self._heat_source_entity is not None:
            entities.append(self._heat_source_entity)
        for radiator in self._settings.radiators:
            entities += [radiator.manual_mode_entity, radiator.position_entity]
        return entities

    @property
    def _room_sensor(self) -> str | None:
        """The first room sensor with a value."""
        for entity in self._room_entities:
            if self._float_state(entity) is not None:
                return entity
        return None

    @property
    def current_temperature(self) -> float | None:
        if (entity := self._room_sensor) is None:
            return None
        return self._float_state(entity)

    @property
    def hvac_action(self) -> HVACAction:
        if self._attr_hvac_mode == HVACMode.OFF:
            return HVACAction.OFF
        if any(
            (position := self._position(radiator)) is not None and position > 0
            for radiator in self._settings.radiators
        ):
            return HVACAction.HEATING
        return HVACAction.IDLE

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        now = dt_util.utcnow()
        return {
            "room_sensor": self._room_sensor,
            "control_reason": self._reason,
            "demand": round(self._pi.demand, 1),
            "integral": round(self._pi.integral, 1),
            "draught_factor": round(self._factor, 2),
            "heat_source_low": self._heat_source_low,
            "max_position": self._max_position,
            "outdoor_temperature": self._outdoor_temp.state_at(now),
            "wind_speed": self._wind_speed.state_at(now),
            "radiators": {
                radiator.trv: self._radiator_attributes(radiator, now)
                for radiator in self._settings.radiators
            },
            **(self._floor_attributes(now) if self._settings.floor else {}),
        }

    def _floor_attributes(self, now: datetime) -> dict:
        start = self._floor_window_start
        excess = time_weighted_mean(self._excess, start, now) if start else None
        return {
            "floor_setpoint": self._floor_setpoint,
            "floor_comfort_min": self._settings.comfort_min,
            "floor_max": self._floor_max,
            "floor_raise_above": self._floor_settings.raise_above,
            "floor_reason": self._floor_reason,
            "floor_excess": round(excess, 1) if excess is not None else None,
            "floor_last_change": self._floor_last_change.isoformat()
            if self._floor_last_change
            else None,
            "floor_next_decision": (start + self._floor_interval).isoformat()
            if start
            else None,
        }

    def _radiator_attributes(self, radiator: RadiatorSettings, now: datetime) -> dict:
        tracker = self._trackers[radiator.trv]
        return {
            "minimum": round(self._minimum(radiator), 1),
            "position": self._position(radiator),
            "override_until": (
                tracker.override_until.isoformat()
                if tracker.override_until and tracker.overridden(now)
                else None
            ),
        }

    async def async_set_temperature(self, **kwargs: Any) -> None:
        if (hvac_mode := kwargs.get(ATTR_HVAC_MODE)) is not None:
            self._attr_hvac_mode = HVACMode(hvac_mode)
        if (temp := kwargs.get(ATTR_TEMPERATURE)) is not None:
            self._attr_target_temperature = float(temp)
        await self._async_control(dt_util.utcnow())

    async def async_set_hvac_mode(self, hvac_mode: HVACMode) -> None:
        self._attr_hvac_mode = hvac_mode
        await self._async_control(dt_util.utcnow())

    @callback
    def _async_settings_changed(self) -> None:
        self.hass.async_create_task(self._async_control(dt_util.utcnow()))

    @callback
    def _async_tick(self, now: datetime) -> None:
        self.hass.async_create_task(self._async_control(dt_util.utcnow(), tick=True))

    @callback
    def _async_state_changed(self, event: Event[EventStateChangedData]) -> None:
        entity_id = event.data["entity_id"]
        now = dt_util.utcnow()
        if entity_id == self._weather_entity:
            self._record_weather(now)
            return
        if entity_id in self._room_entities:
            self.async_write_ha_state()
            return
        if entity_id == self._heat_source_entity:
            # Act at once when it crosses its minimum, not at the next step
            self.hass.async_create_task(self._async_control(now))
            return
        for radiator in self._settings.radiators:
            if entity_id == radiator.position_entity:
                self._position_changed(radiator, now)
            elif entity_id == radiator.manual_mode_entity:
                self.hass.async_create_task(self._async_control(now))

    def _position_changed(self, radiator: RadiatorSettings, now: datetime) -> None:
        tracker = self._trackers[radiator.trv]
        position = self._position(radiator)
        if position is None:
            self._available[radiator.trv] = False
            self.async_write_ha_state()
            return
        if not self._available[radiator.trv]:
            # Back after being unavailable, e.g. a battery change
            self._available[radiator.trv] = True
            tracker.came_back(now)
            _LOGGER.info("%s: %s is back", self.entity_id, radiator.trv)
            self.hass.async_create_task(self._async_control(now))
        elif (
            not self._released[radiator.trv]
            and self._attr_hvac_mode == HVACMode.HEAT
            and tracker.reported(position, now, self._override_duration)
        ):
            _LOGGER.info(
                "%s: %s set to %d %% by hand, overridden until %s",
                self.entity_id,
                radiator.trv,
                position,
                tracker.override_until,
            )
        self.async_write_ha_state()

    def _record_weather(self, now: datetime) -> None:
        temp = wind = None
        if (state := self.hass.states.get(self._weather_entity)) is not None:
            attributes = state.attributes
            temp = _convert(
                attributes.get("temperature"),
                attributes.get("temperature_unit", UnitOfTemperature.CELSIUS),
                TemperatureConverter,
                UnitOfTemperature.CELSIUS,
            )
            wind = _convert(
                attributes.get("wind_speed"),
                attributes.get("wind_speed_unit", UnitOfSpeed.KILOMETERS_PER_HOUR),
                SpeedConverter,
                UnitOfSpeed.METERS_PER_SECOND,
            )
        self._outdoor_temp.add(now, temp)
        self._wind_speed.add(now, wind)

    def _update_draught_factor(self, now: datetime) -> None:
        if self._weather_entity is None:
            return
        self._outdoor_temp.prune(now - WEATHER_WINDOW)
        self._wind_speed.prune(now - WEATHER_WINDOW)
        temp = time_weighted_mean(self._outdoor_temp, now - WEATHER_WINDOW, now)
        wind = time_weighted_mean(self._wind_speed, now - WEATHER_WINDOW, now)
        if temp is not None and wind is not None:
            self._factor = draught_factor(temp, wind, self._draught)
            self._factor_at = now
        elif self._factor_at is None or now - self._factor_at > WEATHER_GRACE:
            self._factor = 1.0

    def _update_heat_source(self) -> None:
        """Whether the heat source is too cold to heat the room.

        An unavailable heat source temperature leaves it as it was, as the
        boiler display camera can miss readings for a while.
        """
        if self._heat_source_entity is None:
            return
        temp = self._float_state(self._heat_source_entity)
        if temp is None:
            return
        if self._heat_source_low:
            low = temp < self._heat_source_min + HEAT_SOURCE_HYSTERESIS
        else:
            low = temp < self._heat_source_min
        if low != self._heat_source_low:
            _LOGGER.warning(
                "%s: heat source %s at %.1f °C",
                self.entity_id,
                "too cold, radiators closed" if low else "warm again",
                temp,
            )
        self._heat_source_low = low

    def _minimum(self, radiator: RadiatorSettings) -> float:
        return min(
            draught_minimum(radiator.draught_min, self._factor, self._draught),
            self._max_position,
        )

    async def _async_control(self, now: datetime, tick: bool = False) -> None:
        if not self._started:
            return
        dt = now - self._last_tick if tick and self._last_tick else timedelta(0)
        if tick:
            self._last_tick = now
        self._update_draught_factor(now)
        self._update_heat_source()
        room_temp = self.current_temperature
        if room_temp is None:
            if self._room_unavailable_since is None:
                self._room_unavailable_since = now
        else:
            self._room_unavailable_since = None

        if self._attr_hvac_mode != HVACMode.HEAT:
            reason = Reason.OFF
        elif self._heat_source_low:
            reason = Reason.HEAT_SOURCE_LOW
        elif room_temp is None:
            if now - self._room_unavailable_since < ROOM_SENSOR_GRACE:
                reason = Reason.ROOM_SENSOR_UNAVAILABLE_WAITING
            else:
                reason = Reason.ROOM_SENSOR_UNAVAILABLE
        else:
            reason = Reason.CONTROLLING
        if reason != self._reason:
            _LOGGER.info("%s: %s", self.entity_id, reason)
        self._reason = reason

        if reason == Reason.CONTROLLING:
            self._pi.update(self._attr_target_temperature - room_temp, dt)
            for radiator in self._settings.radiators:
                await self._async_control_radiator(radiator, now)
            if self._settings.floor is not None:
                await self._async_control_floor(now, room_temp)
        elif reason == Reason.HEAT_SOURCE_LOW:
            # The water cannot heat the room: close the radiators instead of
            # opening them further, and leave the floor setpoint and the
            # controller as they are, so they carry on where they left off
            # once the heat source is warm again.
            for radiator in self._settings.radiators:
                await self._async_control_radiator(radiator, now, closed=True)
            self._floor_window_start = None
            self._floor_reason = FloorReason.HEAT_SOURCE_LOW
        else:
            # The floor setpoint is left as it is, and the next decision
            # averages over a full interval after control resumes
            self._floor_window_start = None
            self._floor_reason = FloorReason.WAITING
        if reason in (Reason.OFF, Reason.ROOM_SENSOR_UNAVAILABLE):
            for radiator in self._settings.radiators:
                await self._async_release(radiator)
        self.async_write_ha_state()

    async def _async_control_radiator(
        self, radiator: RadiatorSettings, now: datetime, closed: bool = False
    ) -> None:
        tracker = self._trackers[radiator.trv]
        if self._position(radiator) is None:
            return
        if self._released[radiator.trv]:
            self._released[radiator.trv] = False
            tracker.came_back(now)
        manual = self._state(radiator.manual_mode_entity)
        if manual != STATE_ON:
            # The position is only written once the TRV is in manual mode. A
            # sleeping TRV can take a while to take a command, so it is not
            # repeated at every step.
            requested = self._manual_requested.get(radiator.trv)
            if manual == STATE_OFF and (
                requested is None or now - requested >= MANUAL_RETRY
            ):
                self._manual_requested[radiator.trv] = now
                tracker.came_back(now)
                await self._async_call(
                    "switch", SERVICE_TURN_ON, radiator.manual_mode_entity
                )
            return
        self._manual_requested.pop(radiator.trv, None)
        minimum = 0.0 if closed else self._minimum(radiator)
        target = 0 if closed else round(max(self._pi.demand, minimum))
        position = tracker.next_write(
            target, round(minimum), now, self._deadband, self._min_write_interval
        )
        if position is not None:
            tracker.written(position, now)
            await self._async_call(
                "number", "set_value", radiator.position_entity, {"value": position}
            )

    def _current_excess(self) -> float | None:
        """Average over the radiators of how far they are open above their minimum."""
        excesses = [
            max(0.0, position - self._minimum(radiator))
            for radiator in self._settings.radiators
            if (position := self._position(radiator)) is not None
        ]
        return sum(excesses) / len(excesses) if excesses else None

    async def _async_control_floor(self, now: datetime, room_temp: float) -> None:
        comfort_min = self._settings.comfort_min
        maximum = self._floor_max
        assert comfort_min is not None and maximum is not None
        if self._floor_setpoint is None:
            self._floor_setpoint = self._floor_thermostat_setpoint() or comfort_min
        self._excess.add(now, self._current_excess())
        self._room_history.add(now, room_temp)
        start = self._floor_window_start
        if start is None:
            start = self._floor_window_start = now

        if self._floor_setpoint < comfort_min:
            # The comfort minimum was raised: follow it at once
            self._set_floor(comfort_min, FloorReason.COMFORT_MIN_RAISED, now)
        elif self._floor_setpoint > maximum:
            self._set_floor(maximum, FloorReason.AT_MAX, now)
        elif now - start >= self._floor_interval:
            excess = time_weighted_mean(self._excess, start, now)
            room_mean = time_weighted_mean(self._room_history, start, now)
            if excess is not None and room_mean is not None:
                setpoint, reason = floor_decision(
                    setpoint=self._floor_setpoint,
                    comfort_min=comfort_min,
                    maximum=maximum,
                    excess=excess,
                    room_temp=room_mean,
                    target=self._attr_target_temperature,
                    settings=self._floor_settings,
                )
                _LOGGER.info(
                    "%s: floor %s to %.1f (radiators %.1f %% above minimum, room %.2f)",
                    self.entity_id,
                    reason,
                    setpoint,
                    excess,
                    room_mean,
                )
                self._set_floor(setpoint, reason, now)
            self._floor_window_start = now
        self._excess.prune(self._floor_window_start)
        self._room_history.prune(self._floor_window_start)
        await self._async_apply_floor(now)

    def _set_floor(self, setpoint: float, reason: FloorReason, now: datetime) -> None:
        self._floor_reason = reason
        if setpoint != self._floor_setpoint:
            self._floor_setpoint = setpoint
            self._floor_last_change = now
            # The next decision averages over the time after this change
            self._floor_window_start = now

    def _floor_thermostat_setpoint(self) -> float | None:
        for entity in self._floor_thermostats:
            state = self.hass.states.get(entity)
            if state is not None and (temp := state.attributes.get(ATTR_TEMPERATURE)) is not None:
                return float(temp)
        return None

    async def _async_apply_floor(self, now: datetime) -> None:
        """Send the floor setpoint to the floor thermostats that do not have it."""
        setpoint = self._floor_setpoint
        for entity in self._floor_thermostats:
            state = self.hass.states.get(entity)
            if state is None or state.state in (STATE_UNAVAILABLE, STATE_UNKNOWN):
                continue
            current = state.attributes.get(ATTR_TEMPERATURE)
            if current is not None and abs(float(current) - setpoint) < 0.01:
                continue
            sent = self._floor_sent.get(entity)
            if sent is not None and sent[0] == setpoint and now - sent[1] < FLOOR_RESEND:
                continue
            self._floor_sent[entity] = (setpoint, now)
            await self._async_call(
                "climate", "set_temperature", entity, {ATTR_TEMPERATURE: setpoint}
            )

    async def _async_release(self, radiator: RadiatorSettings) -> None:
        """Hand a TRV back to its own control, with the room target."""
        if self._released[radiator.trv] or self._position(radiator) is None:
            return
        self._released[radiator.trv] = True
        self._manual_requested.pop(radiator.trv, None)
        _LOGGER.info("%s: handing %s back to auto mode", self.entity_id, radiator.trv)
        await self._async_call("switch", SERVICE_TURN_OFF, radiator.manual_mode_entity)
        await self._async_call(
            "climate",
            "set_temperature",
            radiator.climate_entity,
            {ATTR_TEMPERATURE: self._attr_target_temperature},
        )

    async def _async_call(
        self, domain: str, service: str, entity_id: str, data: dict | None = None
    ) -> None:
        try:
            await self.hass.services.async_call(
                domain,
                service,
                {ATTR_ENTITY_ID: entity_id, **(data or {})},
                blocking=False,
                context=self._context,
            )
        except HomeAssistantError as err:
            _LOGGER.warning(
                "%s: %s.%s on %s failed: %s", self.entity_id, domain, service, entity_id, err
            )

    def _position(self, radiator: RadiatorSettings) -> int | None:
        value = self._float_state(radiator.position_entity)
        return None if value is None else round(value)

    def _state(self, entity_id: str) -> str | None:
        state = self.hass.states.get(entity_id)
        if state is None or state.state in (STATE_UNAVAILABLE, STATE_UNKNOWN):
            return None
        return state.state

    def _float_state(self, entity_id: str) -> float | None:
        if (state := self._state(entity_id)) is None:
            return None
        try:
            return float(state)
        except ValueError:
            return None


def _convert(
    value: Any, unit: str, converter: type, to_unit: str
) -> float | None:
    if value is None:
        return None
    try:
        return converter.convert(float(value), unit, to_unit)
    except (TypeError, ValueError, HomeAssistantError):
        return None

