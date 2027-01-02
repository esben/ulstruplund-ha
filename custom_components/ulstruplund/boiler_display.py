"""Read the boiler's values from a camera watching its display."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from io import BytesIO
import logging
from typing import Any

from PIL import Image

from homeassistant.components import camera, persistent_notification
from homeassistant.const import CONF_NAME
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from .const import CONF_CAMERA, CONF_SCAN_INTERVAL, DOMAIN
from .display_reader import UNKNOWN, Quad, Status, read_display
from .pellet_level import PelletLevel
from .pellets import PelletMonitor
from .twin_heat import BoilerStatus, parse

_LOGGER = logging.getLogger(__name__)

# A value is shown this long after it was last read.
STALE_AFTER = timedelta(minutes=10)
# The camera is reported as a problem after this long without a reading.
PROBLEM_AFTER = timedelta(minutes=15)
CAMERA_TIMEOUT = 30
# Where the display's characters were last read is stored, so that a restart
# does not have to find the display from scratch, which fails in daylight. So
# are the pellets fed since the magazine was refilled.
STORAGE_VERSION = 1
STORAGE_KEY = f"{DOMAIN}.boiler_display"
SAVE_DELAY = 600

CAMERA_UNAVAILABLE = "camera_unavailable"
OTHER_SCREEN = "other_screen"

# Plausible ranges; readings outside them are ignored.
RANGES: dict[str, tuple[float, float]] = {
    "output": (0, 100),
    "temperature": (0, 110),
    "oxygen": (0, 21),
    "feed_pulse": (0, 10),
}

REASONS = {
    CAMERA_UNAVAILABLE: "no image from the camera",
    Status.NOT_FOUND: "the display is not in the picture",
    Status.NOT_VISIBLE: "the display is not fully in the picture",
    Status.UNREADABLE: "the text on the display is not readable",
    OTHER_SCREEN: "the display is not showing the main screen",
}


@dataclass
class _Value:
    value: Any
    time: datetime


def _read(
    content: bytes, hint: Quad | None
) -> tuple[Status, Quad | None, BoilerStatus | None, list[str]]:
    """Read an image; runs in an executor."""
    with Image.open(BytesIO(content)) as image:
        reading = read_display(image, hint)
    return reading.status, reading.grid, parse(reading), reading.lines


class BoilerDisplay:
    """Polls the camera and keeps the latest values read from the display."""

    def __init__(self, hass: HomeAssistant, conf: dict[str, Any]) -> None:
        self.hass = hass
        self.name: str = conf[CONF_NAME]
        self.camera: str = conf[CONF_CAMERA]
        self._interval: timedelta = conf[CONF_SCAN_INTERVAL]
        self._values: dict[str, _Value] = {}
        self._grid: Quad | None = None
        self._store: Store[dict[str, Any]] = Store(hass, STORAGE_VERSION, STORAGE_KEY)
        self._loaded = False
        self._last_success = dt_util.utcnow()
        self._busy = False
        self.reason: str | None = None
        self.lines: list[str] = []
        self.problem = False
        self.pellets = PelletMonitor()
        self.level = PelletLevel()
        self._listeners: list[Callable[[], None]] = []

    @callback
    def async_start(self) -> CALLBACK_TYPE:
        """Start polling the camera."""
        self._last_success = dt_util.utcnow()
        self.hass.async_create_task(self._async_poll(dt_util.utcnow()))
        return async_track_time_interval(self.hass, self._async_poll, self._interval)

    @callback
    def async_add_listener(self, listener: Callable[[], None]) -> CALLBACK_TYPE:
        """Call listener whenever the values or the problem state change."""
        self._listeners.append(listener)
        return lambda: self._listeners.remove(listener)

    def value(self, key: str) -> Any:
        """The latest value read, or None if it is stale."""
        if (v := self._values.get(key)) is None:
            return None
        if dt_util.utcnow() - v.time > STALE_AFTER:
            return None
        return v.value

    async def _async_poll(self, now: datetime) -> None:
        if self._busy:
            return
        self._busy = True
        try:
            await self._async_update(dt_util.utcnow())
        finally:
            self._busy = False
        for listener in list(self._listeners):
            listener()

    async def _async_load(self) -> None:
        self._loaded = True
        data = await self._store.async_load() or {}
        stored = data.get(self.camera, {})
        grid = stored.get("grid")
        if grid and self._grid is None:
            self._grid = tuple((float(x), float(y)) for x, y in grid)  # type: ignore[assignment]
        if (level := stored.get("pellets")) is not None:
            self.level = PelletLevel.from_dict(level)

    def _save(self) -> dict[str, Any]:
        return {
            self.camera: {
                "grid": [list(point) for point in self._grid or ()],
                "pellets": self.level.as_dict(),
            }
        }

    async def async_refilled(self) -> None:
        """The magazine was refilled, as told by the user."""
        if not self._loaded:
            await self._async_load()
        self.level.refill(dt_util.utcnow())
        self._store.async_delay_save(self._save, SAVE_DELAY)
        self._notify_level()
        for listener in list(self._listeners):
            listener()

    async def _async_update(self, now: datetime) -> None:
        if not self._loaded:
            await self._async_load()
        try:
            image = await camera.async_get_image(
                self.hass, self.camera, timeout=CAMERA_TIMEOUT
            )
        except HomeAssistantError as err:
            _LOGGER.debug("No image from %s: %s", self.camera, err)
            self._failed(now, CAMERA_UNAVAILABLE)
            return
        status, grid, boiler, self.lines = await self.hass.async_add_executor_job(
            _read, image.content, self._grid
        )
        if status is not Status.OK:
            self._failed(now, status)
            return
        if boiler is None:
            text = "".join(self.lines)
            unclear = text.count(UNKNOWN) > len(text) / 4
            self._failed(now, Status.UNREADABLE if unclear else OTHER_SCREEN)
            return
        read = False
        values: dict[str, Any] = {}
        for key in ("state", *RANGES):
            value = getattr(boiler, key)
            if value is None:
                continue
            if key in RANGES and not RANGES[key][0] <= value <= RANGES[key][1]:
                continue
            self._values[key] = _Value(value, now)
            values[key] = value
            read = True
        if self.pellets.update(
            now, values.get("state"), values.get("feed_pulse"), values.get("oxygen")
        ):
            self._notify_pellets()
        if self.level.update(
            now, values.get("state"), values.get("feed_pulse"), self.pellets.empty
        ):
            self._notify_level()
        if read:
            # Only a grid that read values is good to start from next time.
            self._grid = grid
            self._store.async_delay_save(self._save, SAVE_DELAY)
            self._last_success = now
            self.reason = None
            self._set_problem(False)
        else:
            self._failed(now, Status.UNREADABLE)

    def _failed(self, now: datetime, reason: str) -> None:
        self.reason = reason
        if now - self._last_success >= PROBLEM_AFTER:
            self._set_problem(True)

    def _set_problem(self, problem: bool) -> None:
        if problem == self.problem:
            return
        self.problem = problem
        notification_id = f"{DOMAIN}_{self.camera}"
        if problem:
            _LOGGER.warning(
                "Cannot read the %s display: %s", self.name, REASONS.get(self.reason or "")
            )
            persistent_notification.async_create(
                self.hass,
                f"The {self.name.lower()} display has not been readable for "
                f"{int(PROBLEM_AFTER.total_seconds() // 60)} minutes: "
                f"{REASONS.get(self.reason or '', self.reason)}. "
                f"Check that {self.camera} shows the whole display.",
                title=f"{self.name} display camera",
                notification_id=notification_id,
            )
        else:
            persistent_notification.async_dismiss(self.hass, notification_id)

    def _notify_pellets(self) -> None:
        notification_id = f"{DOMAIN}_{self.camera}_pellets"
        if not self.pellets.empty:
            persistent_notification.async_dismiss(self.hass, notification_id)
            return
        _LOGGER.warning("The %s is running out of pellets", self.name.lower())
        persistent_notification.async_create(
            self.hass,
            f"The {self.name.lower()} is running out of pellets: it feeds at full "
            "output, but less and less burns. Refill the magazine; if the display "
            'shows "Min temp, Stop", restart the boiler as well.',
            title=f"{self.name} needs pellets",
            notification_id=notification_id,
        )

    def _notify_level(self) -> None:
        notification_id = f"{DOMAIN}_{self.camera}_pellet_level"
        empty_at = self.level.empty_at
        if not self.level.warn or empty_at is None:
            persistent_notification.async_dismiss(self.hass, notification_id)
            return
        when = dt_util.as_local(empty_at).strftime("%A %H:%M")
        _LOGGER.info("The %s magazine is expected to run empty %s", self.name.lower(), when)
        persistent_notification.async_create(
            self.hass,
            f"The {self.name.lower()}'s pellet magazine is expected to run empty "
            f"around {when}. Refill it before then.",
            title=f"{self.name} needs pellets soon",
            notification_id=notification_id,
        )
