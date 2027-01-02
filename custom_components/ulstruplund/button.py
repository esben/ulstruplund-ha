"""A button to tell that the boiler's pellet magazine was refilled."""

from homeassistant.components.button import ButtonEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.typing import ConfigType, DiscoveryInfoType

from .boiler_display import BoilerDisplay
from .const import DOMAIN


async def async_setup_platform(
    hass: HomeAssistant,
    config: ConfigType,
    async_add_entities: AddEntitiesCallback,
    discovery_info: DiscoveryInfoType | None = None,
) -> None:
    """Set up the button from the integration's YAML config."""
    if discovery_info is None:
        return
    async_add_entities([BoilerRefilled(discovery_info["boiler"])])


class BoilerRefilled(ButtonEntity):
    """Tells that the magazine was refilled, for when the display was not
    read while its lid was open."""

    _attr_icon = "mdi:grain"

    def __init__(self, boiler: BoilerDisplay) -> None:
        self._boiler = boiler
        self._attr_unique_id = f"{DOMAIN}_boiler_refilled"
        self._attr_name = f"{boiler.name} refilled"

    async def async_press(self) -> None:
        await self._boiler.async_refilled()
