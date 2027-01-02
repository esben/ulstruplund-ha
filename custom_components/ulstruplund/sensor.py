"""Sensors showing (and persisting) the state of light controls, advice on
the floor heating inflow temperature, and the values on the boiler's display."""

from datetime import datetime
from typing import Any

from homeassistant.components.climate import HVACAction, HVACMode
from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorStateClass,
)
from homeassistant.const import PERCENTAGE, Platform, UnitOfTemperature, UnitOfTime
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.helpers.restore_state import RestoreEntity
from homeassistant.helpers.typing import ConfigType, DiscoveryInfoType
from homeassistant.util import dt as dt_util

from .boiler_display import BoilerDisplay
from .const import DOMAIN
from .inflow_advice import Advice, InflowAdvisor, Sample
from .light_control import Mode
from .lights import LightControl

ATTR_MANUAL = "manual"
ATTR_TIMEOUT = "timeout"


async def async_setup_platform(
    hass: HomeAssistant,
    config: ConfigType,
    async_add_entities: AddEntitiesCallback,
    discovery_info: DiscoveryInfoType | None = None,
) -> None:
    """Set up sensors from the integration's YAML config."""
    if discovery_info is None:
        return
    entities: list[SensorEntity] = [
        LightControlSensor(control) for control in discovery_info["lights"]
    ]
    entities.extend(
        InflowAdviceSensor(inflow, thermostats)
        for inflow, thermostats in discovery_info["inflows"].items()
    )
    if (boiler := discovery_info.get("boiler")) is not None:
        entities.extend(
            BoilerSensor(boiler, key, name, **kwargs)
            for key, name, kwargs in BOILER_SENSORS
        )
        entities.extend([PelletsLeftSensor(boiler), PelletsEmptyAtSensor(boiler)])
    async_add_entities(entities)


class LightControlSensor(SensorEntity, RestoreEntity):
    """Shows whether a light is off, manually on or on due to motion."""

    _attr_should_poll = False
    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options = [mode.value for mode in Mode]

    def __init__(self, control: LightControl) -> None:
        self._control = control
        object_id = control.light_entity.split(".", 1)[1]
        self._attr_unique_id = f"{DOMAIN}_light_{object_id}"
        self._attr_name = f"{control.name} control"

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self.async_on_remove(
            self._control.async_add_update_listener(self.async_write_ha_state)
        )
        if (last_state := await self.async_get_last_state()) is not None:
            timeout = last_state.attributes.get(ATTR_TIMEOUT)
            self._control.async_restore(
                manual=bool(last_state.attributes.get(ATTR_MANUAL)),
                timeout=dt_util.parse_datetime(timeout) if timeout else None,
            )

    @property
    def native_value(self) -> str:
        return self._control.controller.mode

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        controller = self._control.controller
        return {
            "light": self._control.light_entity,
            ATTR_MANUAL: controller.manual,
            ATTR_TIMEOUT: controller.timeout.isoformat() if controller.timeout else None,
            "motion_detected": controller.motion_detected,
        }


class InflowAdviceSensor(SensorEntity, RestoreEntity):
    """Advises to raise or lower the inflow temperature of the floor loops.

    The required inflow temperature is the highest one required by the floor
    thermostats sharing the inflow sensor that are on.
    """

    _attr_should_poll = False
    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options = [advice.value for advice in Advice]

    def __init__(self, inflow_entity: str, thermostat_ids: list[str]) -> None:
        self._inflow_entity = inflow_entity
        self._unique_ids = [f"{DOMAIN}_floor_{id_}" for id_ in thermostat_ids]
        object_id = inflow_entity.split(".", 1)[1]
        self._attr_unique_id = f"{DOMAIN}_inflow_advice_{object_id}"
        self._attr_name = "Floor inflow advice"
        self._advisor = InflowAdvisor()
        self._required: float | None = None
        self._limiting: str | None = None

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        if (last_state := await self.async_get_last_state()) is not None and (
            last_state.state in self._attr_options
        ):
            self._advisor.advice = Advice(last_state.state)
        self.async_on_remove(
            async_track_time_interval(
                self.hass, self._async_tick, InflowAdvisor.INTERVAL, cancel_on_shutdown=True
            )
        )

    @callback
    def _async_tick(self, now: datetime) -> None:
        self._required, self._limiting = self._required_inflow()
        # Only the inflow with a valve open reaches the floors
        inflow = self._float_state(self._inflow_entity) if self._heating() else None
        if self._required is not None:
            self._advisor.add(Sample(now, inflow, self._required))
        self._advisor.update(now)
        self.async_write_ha_state()

    def _thermostats(self) -> list[str]:
        registry = er.async_get(self.hass)
        return [
            entity_id
            for unique_id in self._unique_ids
            if (
                entity_id := registry.async_get_entity_id(
                    Platform.CLIMATE, DOMAIN, unique_id
                )
            )
            is not None
        ]

    def _heating(self) -> bool:
        """Whether any of the thermostats has its valve open."""
        return any(
            (state := self.hass.states.get(entity_id)) is not None
            and state.attributes.get("hvac_action") == HVACAction.HEATING
            for entity_id in self._thermostats()
        )

    def _required_inflow(self) -> tuple[float | None, str | None]:
        """Highest required inflow temperature, and the thermostat requiring it."""
        best: tuple[float | None, str | None] = (None, None)
        for entity_id in self._thermostats():
            if (state := self.hass.states.get(entity_id)) is None:
                continue
            required = state.attributes.get("required_inflow_temperature")
            if state.state != HVACMode.HEAT or required is None:
                continue
            if best[0] is None or required > best[0]:
                best = (required, entity_id)
        return best

    def _float_state(self, entity_id: str) -> float | None:
        state = self.hass.states.get(entity_id)
        try:
            return float(state.state) if state is not None else None
        except ValueError:
            return None

    @property
    def native_value(self) -> str:
        return self._advisor.advice

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        now = dt_util.utcnow()
        inflow = self._advisor.inflow(now)
        suggested = (
            self._required + InflowAdvisor.TARGET_MARGIN
            if self._required is not None
            else None
        )
        return {
            "inflow_sensor": self._inflow_entity,
            "inflow_temperature": round(inflow, 1) if inflow is not None else None,
            "required_inflow_temperature": self._required,
            "suggested_inflow_temperature": (
                round(suggested, 1) if suggested is not None else None
            ),
            # Rounded to 0.5 °C, as that is about what can be set by hand
            "change": (
                round((suggested - inflow) * 2) / 2
                if suggested is not None and inflow is not None
                else None
            ),
            "limiting_thermostat": self._limiting,
        }


BOILER_SENSORS: list[tuple[str, str, dict[str, Any]]] = [
    ("state", "state", {}),
    (
        "output",
        "output",
        {"unit": PERCENTAGE, "state_class": SensorStateClass.MEASUREMENT},
    ),
    (
        "temperature",
        "temperature",
        {
            "unit": UnitOfTemperature.CELSIUS,
            "device_class": SensorDeviceClass.TEMPERATURE,
            "state_class": SensorStateClass.MEASUREMENT,
        },
    ),
    (
        "oxygen",
        "flue gas oxygen",
        {"unit": PERCENTAGE, "state_class": SensorStateClass.MEASUREMENT},
    ),
    (
        "feed_pulse",
        "feed pulse",
        {
            "unit": UnitOfTime.SECONDS,
            "device_class": SensorDeviceClass.DURATION,
            "state_class": SensorStateClass.MEASUREMENT,
        },
    ),
]


class BoilerSensor(SensorEntity):
    """A value read from the boiler's display."""

    _attr_should_poll = False

    def __init__(
        self,
        boiler: BoilerDisplay,
        key: str,
        name: str,
        unit: str | None = None,
        device_class: SensorDeviceClass | None = None,
        state_class: SensorStateClass | None = None,
    ) -> None:
        self._boiler = boiler
        self._key = key
        self._attr_unique_id = f"{DOMAIN}_boiler_{key}"
        self._attr_name = f"{boiler.name} {name}"
        self._attr_native_unit_of_measurement = unit
        self._attr_device_class = device_class
        self._attr_state_class = state_class
        if device_class == SensorDeviceClass.DURATION:
            self._attr_suggested_display_precision = 2

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self.async_on_remove(
            self._boiler.async_add_listener(self.async_write_ha_state)
        )

    @property
    def available(self) -> bool:
        return self._boiler.value(self._key) is not None

    @property
    def native_value(self) -> Any:
        return self._boiler.value(self._key)


class _PelletLevelSensor(SensorEntity):
    """Estimates of the pellets left in the boiler's magazine."""

    _attr_should_poll = False
    _attr_icon = "mdi:grain"

    def __init__(self, boiler: BoilerDisplay, key: str, name: str) -> None:
        self._boiler = boiler
        self._attr_unique_id = f"{DOMAIN}_boiler_{key}"
        self._attr_name = f"{boiler.name} {name}"

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self.async_on_remove(
            self._boiler.async_add_listener(self.async_write_ha_state)
        )

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        level = self._boiler.level
        rate = level.rate
        used = level.used
        capacity = level.capacity
        return {
            "refilled": level.refilled,
            # Pellets fed, in feed pulse seconds times hours
            "used": round(used, 2) if used is not None else None,
            "capacity": round(capacity, 2) if capacity is not None else None,
            "capacities": [round(c, 2) for c in level.capacities],
            "rate_per_day": round(rate * 24, 2) if rate is not None else None,
        }


class PelletsLeftSensor(_PelletLevelSensor):
    """The estimated fraction of pellets left in the magazine."""

    _attr_native_unit_of_measurement = PERCENTAGE
    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(self, boiler: BoilerDisplay) -> None:
        super().__init__(boiler, "pellets_left", "pellets left")

    @property
    def native_value(self) -> float | None:
        level = self._boiler.level.level
        return round(level * 100) if level is not None else None


class PelletsEmptyAtSensor(_PelletLevelSensor):
    """When the magazine is expected to run empty."""

    _attr_device_class = SensorDeviceClass.TIMESTAMP

    def __init__(self, boiler: BoilerDisplay) -> None:
        super().__init__(boiler, "pellets_empty_at", "pellets empty at")

    @property
    def native_value(self) -> datetime | None:
        empty_at = self._boiler.level.empty_at
        # Whole minutes, so the state does not change with every reading
        return empty_at.replace(second=0, microsecond=0) if empty_at else None
