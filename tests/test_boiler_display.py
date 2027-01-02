"""Tests for the boiler sensors read from the display camera."""

from datetime import timedelta
from io import BytesIO
from pathlib import Path
from unittest.mock import AsyncMock, patch

from freezegun.api import FrozenDateTimeFactory
from PIL import Image as PILImage
import pytest

from homeassistant.components.camera import Image
from homeassistant.const import EVENT_HOMEASSISTANT_FINAL_WRITE
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.setup import async_setup_component
from pytest_homeassistant_custom_component.common import async_fire_time_changed

from homeassistant.util import dt as dt_util

from custom_components.ulstruplund.const import DOMAIN

FIXTURES = Path(__file__).parent / "fixtures" / "boiler_display"
CONFIG = {DOMAIN: {"boiler_display": {"camera": "camera.boiler_display"}}}
PROBLEM = "binary_sensor.boiler_display_camera"
MODULE = "custom_components.ulstruplund.boiler_display"


def jpeg(name: str) -> Image:
    return Image("image/jpeg", (FIXTURES / name).read_bytes())


@pytest.fixture
def get_image():
    with patch(f"{MODULE}.camera.async_get_image", AsyncMock()) as mock:
        mock.return_value = jpeg("running_72.4C.jpg")
        yield mock


@pytest.fixture
def notifications():
    with (
        patch(f"{MODULE}.persistent_notification.async_create") as create,
        patch(f"{MODULE}.persistent_notification.async_dismiss") as dismiss,
    ):
        yield create, dismiss


async def setup(hass: HomeAssistant) -> None:
    assert await async_setup_component(hass, DOMAIN, CONFIG)
    await hass.async_block_till_done()
    await hass.async_start()
    await hass.async_block_till_done(wait_background_tasks=True)


async def tick(hass: HomeAssistant, freezer: FrozenDateTimeFactory, minutes: int):
    for _ in range(minutes):
        freezer.tick(timedelta(minutes=1))
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)


async def test_sensors(hass, get_image, notifications):
    await setup(hass)
    assert hass.states.get("sensor.boiler_state").state == "Træpiller Drift"
    assert hass.states.get("sensor.boiler_output").state == "34"
    temperature = hass.states.get("sensor.boiler_temperature")
    assert temperature.state == "72.4"
    assert temperature.attributes["unit_of_measurement"] == "°C"
    assert hass.states.get("sensor.boiler_flue_gas_oxygen").state == "12.1"
    assert hass.states.get("sensor.boiler_feed_pulse").state == "0.31"
    assert hass.states.get(PROBLEM).state == "off"


async def test_updates(hass, freezer, get_image, notifications):
    await setup(hass)
    get_image.return_value = jpeg("running_71.7C.jpg")
    await tick(hass, freezer, 1)
    assert hass.states.get("sensor.boiler_temperature").state == "71.7"


async def test_camera_problem(hass, freezer, get_image, notifications):
    create, dismiss = notifications
    await setup(hass)
    get_image.side_effect = HomeAssistantError("camera offline")

    # Values are kept for a while, then become unavailable
    await tick(hass, freezer, 5)
    assert hass.states.get("sensor.boiler_temperature").state == "72.4"
    assert hass.states.get(PROBLEM).state == "off"
    await tick(hass, freezer, 6)
    assert hass.states.get("sensor.boiler_temperature").state == "unavailable"

    # The camera is reported after 15 minutes
    await tick(hass, freezer, 4)
    problem = hass.states.get(PROBLEM)
    assert problem.state == "on"
    assert problem.attributes["reason"] == "camera_unavailable"
    create.assert_called_once()

    get_image.side_effect = None
    await tick(hass, freezer, 1)
    assert hass.states.get(PROBLEM).state == "off"
    assert hass.states.get("sensor.boiler_temperature").state == "72.4"
    dismiss.assert_called_once()


async def test_display_not_visible(hass, freezer, get_image, notifications):
    create, _ = notifications
    await setup(hass)
    # The camera was pushed: the right part of the display is out of the picture
    img = PILImage.open(FIXTURES / "running_72.4C.jpg").convert("RGB")
    img = img.transform(
        img.size, PILImage.Transform.AFFINE, (1, 0, -600, 0, 1, 0), fillcolor=(90, 90, 90)
    )
    buf = BytesIO()
    img.save(buf, "JPEG", quality=90)
    get_image.return_value = Image("image/jpeg", buf.getvalue())
    await tick(hass, freezer, 15)
    problem = hass.states.get(PROBLEM)
    assert problem.state == "on"
    assert problem.attributes["reason"] == "display_not_fully_visible"
    assert "not fully in the picture" in create.call_args.args[1]


async def test_refill_needed(hass, freezer, get_image, notifications):
    create, dismiss = notifications
    refill = "binary_sensor.boiler_refill_needed"
    await setup(hass)
    assert hass.states.get(refill).state == "off"

    # Out of pellets, the boiler cooled down and stopped.
    get_image.return_value = jpeg("min_temp_stop_35.7C.jpg")
    await tick(hass, freezer, 1)
    assert hass.states.get("sensor.boiler_state").state == "Min temp, Stop"
    state = hass.states.get(refill)
    assert state.state == "on"
    assert state.attributes["reason"] == "stopped"
    assert create.call_args.kwargs["title"] == "Boiler needs pellets"

    # The state line blinks; it stays on in between.
    get_image.return_value = jpeg("min_temp_stop_blank.jpg")
    await tick(hass, freezer, 5)
    assert hass.states.get(refill).state == "on"

    # Refilled and running again.
    get_image.return_value = jpeg("running_72.4C.jpg")
    await tick(hass, freezer, 15)
    assert hass.states.get(refill).state == "off"
    dismiss.assert_called_with(hass, "ulstruplund_camera.boiler_display_pellets")


GRID = [[127.6, 486.3], [1629.9, 435.0], [66.3, 903.3], [1667.2, 875.0]]


async def test_grid_stored_for_restart(hass, freezer, get_image, notifications, hass_storage):
    """After a restart in daylight, the display is read where it last was."""
    hass_storage["ulstruplund.boiler_display"] = {
        "version": 1,
        "key": "ulstruplund.boiler_display",
        "data": {"camera.boiler_display": {"grid": GRID}},
    }
    get_image.return_value = jpeg("daylight_min_temp_stop.jpg")
    await setup(hass)
    assert hass.states.get("sensor.boiler_temperature").state == "33.3"
    assert hass.states.get("sensor.boiler_state").state == "Min temp, Stop"


async def test_grid_saved(hass, freezer, get_image, notifications, hass_storage):
    await setup(hass)
    # Written when Home Assistant stops, or after the save delay
    hass.bus.async_fire(EVENT_HOMEASSISTANT_FINAL_WRITE)
    await hass.async_block_till_done()
    grid = hass_storage["ulstruplund.boiler_display"]["data"]["camera.boiler_display"]
    assert len(grid["grid"]) == 4


async def test_pellet_level(hass, freezer, get_image, notifications, hass_storage):
    create, dismiss = notifications
    # The magazine holds 20 pulse hours, 15 are used, at 0.31 s over the last
    # day: 5 left, for 16 hours.
    now = dt_util.utcnow()
    hass_storage["ulstruplund.boiler_display"] = {
        "version": 1,
        "key": "ulstruplund.boiler_display",
        "data": {
            "camera.boiler_display": {
                # Where the display was while it was refilled
                "grid": GRID,
                "pellets": {
                    "total": 15.0,
                    "time": now.isoformat(),
                    "history": [[(now - timedelta(hours=24)).isoformat(), 15.0 - 0.31 * 24]],
                    "refilled": (now - timedelta(days=3)).isoformat(),
                    "refill_total": 0.0,
                    "capacities": [20.0],
                    # Learned from already, as the first reading is stopped
                    "ran_empty": True,
                },
            }
        },
    }
    get_image.return_value = jpeg("daylight_min_temp_stop.jpg")
    await setup(hass)
    assert hass.states.get("sensor.boiler_state").state == "Min temp, Stop"
    left = hass.states.get("sensor.boiler_pellets_left")
    assert left.state == "25"
    assert left.attributes["rate_per_day"] == pytest.approx(7.44)
    empty_at = dt_util.parse_datetime(hass.states.get("sensor.boiler_pellets_empty_at").state)
    assert abs(empty_at - now - timedelta(hours=5 / 0.31)) < timedelta(minutes=2)
    # Warned a day before.
    assert hass.states.get("binary_sensor.boiler_refill_soon").state == "on"
    titles = [call.kwargs["title"] for call in create.call_args_list]
    assert "Boiler needs pellets soon" in titles
    assert hass.states.get("sensor.boiler_pellets_left").attributes["capacities"] == [20.0]

    # The magazine's lid opened to refill it.
    get_image.return_value = jpeg("fejl_sikkerhed.jpg")
    await tick(hass, freezer, 1)
    assert hass.states.get("sensor.boiler_state").state == "FEJL: Sikkerhed"
    assert hass.states.get("sensor.boiler_pellets_left").state == "100"
    assert hass.states.get("binary_sensor.boiler_refill_soon").state == "off"
    dismiss.assert_called_with(hass, "ulstruplund_camera.boiler_display_pellet_level")


async def test_refilled_button(hass, freezer, get_image, notifications):
    await setup(hass)
    left = hass.states.get("sensor.boiler_pellets_left")
    assert left.state == "unknown"
    assert left.attributes["refilled"] is None
    await hass.services.async_call(
        "button", "press", {"entity_id": "button.boiler_refilled"}, blocking=True
    )
    assert hass.states.get("sensor.boiler_pellets_left").attributes["refilled"] is not None


async def test_pellet_level_saved(hass, freezer, get_image, notifications, hass_storage):
    await setup(hass)
    await hass.services.async_call(
        "button", "press", {"entity_id": "button.boiler_refilled"}, blocking=True
    )
    await tick(hass, freezer, 30)
    hass.bus.async_fire(EVENT_HOMEASSISTANT_FINAL_WRITE)
    await hass.async_block_till_done()
    stored = hass_storage["ulstruplund.boiler_display"]["data"]["camera.boiler_display"]
    # 30 minutes at 0.31 s
    assert stored["pellets"]["refilled"] is not None
    assert stored["pellets"]["total"] == pytest.approx(0.31 / 2, abs=0.01)
