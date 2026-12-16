"""Binary sensor reporting when the boiler display camera needs attention."""

from typing import Any

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.typing import ConfigType, DiscoveryInfoType

from .boiler_display import REASONS, BoilerDisplay
from .const import DOMAIN


async def async_setup_platform(
    hass: HomeAssistant,
    config: ConfigType,
    async_add_entities: AddEntitiesCallback,
    discovery_info: DiscoveryInfoType | None = None,
) -> None:
    """Set up binary sensors from the integration's YAML config."""
    if discovery_info is None:
        return
    async_add_entities([BoilerDisplayProblem(discovery_info["boiler"])])


class BoilerDisplayProblem(BinarySensorEntity):
    """On when the boiler's display has not been readable for a while."""

    _attr_should_poll = False
    _attr_device_class = BinarySensorDeviceClass.PROBLEM

    def __init__(self, boiler: BoilerDisplay) -> None:
        self._boiler = boiler
        self._attr_unique_id = f"{DOMAIN}_boiler_display_problem"
        self._attr_name = f"{boiler.name} display camera"

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self.async_on_remove(
            self._boiler.async_add_listener(self.async_write_ha_state)
        )

    @property
    def is_on(self) -> bool:
        return self._boiler.problem

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        reason = self._boiler.reason
        return {
            "camera": self._boiler.camera,
            "reason": reason,
            "description": REASONS.get(reason) if reason else None,
            "text": self._boiler.lines,
        }
