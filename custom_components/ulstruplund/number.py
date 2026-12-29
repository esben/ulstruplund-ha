"""Number entities for room heating settings changeable in the UI."""

from homeassistant.components.number import NumberMode, RestoreNumber
from homeassistant.const import PERCENTAGE
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.typing import ConfigType, DiscoveryInfoType

from .const import DOMAIN
from .room_heating import RadiatorSettings, RoomSettings


async def async_setup_platform(
    hass: HomeAssistant,
    config: ConfigType,
    async_add_entities: AddEntitiesCallback,
    discovery_info: DiscoveryInfoType | None = None,
) -> None:
    """Set up number entities from the integration's YAML config."""
    if discovery_info is None:
        return
    async_add_entities(
        DraughtMinimumNumber(room, radiator)
        for room in discovery_info["rooms"]
        for radiator in room.radiators
    )


class DraughtMinimumNumber(RestoreNumber):
    """A radiator's draught minimum at the reference conditions, in %."""

    _attr_should_poll = False
    _attr_native_min_value = 0
    _attr_native_max_value = 100
    _attr_native_step = 1
    _attr_native_unit_of_measurement = PERCENTAGE
    _attr_mode = NumberMode.BOX
    _attr_icon = "mdi:radiator"

    def __init__(self, room: RoomSettings, radiator: RadiatorSettings) -> None:
        self._room = room
        self._radiator = radiator
        self._attr_unique_id = f"{DOMAIN}_room_{room.id}_{radiator.trv}_draught_min"
        self._attr_name = f"{room.name} {radiator.name} draught minimum"

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        if (
            last := await self.async_get_last_number_data()
        ) is not None and last.native_value is not None:
            self._radiator.draught_min = float(last.native_value)
        self._room.async_radiator_restored(self._radiator.trv)

    @property
    def native_value(self) -> float:
        return self._radiator.draught_min

    async def async_set_native_value(self, value: float) -> None:
        self._radiator.draught_min = value
        self.async_write_ha_state()
        self._room.async_changed()
