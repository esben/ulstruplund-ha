"""Tests for reading the boiler's display from camera images."""

from pathlib import Path

import numpy as np
from PIL import Image
import pytest

from custom_components.ulstruplund.display_reader import (
    Status,
    find_window,
    read_display,
)
from custom_components.ulstruplund.twin_heat import BoilerStatus, parse

FIXTURES = Path(__file__).parent / "fixtures" / "boiler_display"

EXPECTED = {
    "running_72.4C.jpg": BoilerStatus("Træpiller Drift", 34, 72.4, 12.1, 0.31),
    "running_71.7C.jpg": BoilerStatus("Træpiller Drift", 36, 71.7, 12.2, 0.44),
    "running_72.5C.jpg": BoilerStatus("Træpiller Drift", 35, 72.5, 10.0, 0.0),
    "dark_71.6C.jpg": BoilerStatus("Træpiller Drift", 43, 71.6, 11.6, 0.41),
}

# Sun from the window washes out the display; (temperature, oxygen, feed pulse)
SUNLIT = {
    "sunlit_73.4C.jpg": (73.4, 9.0, 0.0),
    "sunlit_72.5C.jpg": (72.5, 11.4, 0.32),
    "sunlit_71.9C.jpg": (71.9, 9.0, 0.3),
}


def image(name: str) -> Image.Image:
    return Image.open(FIXTURES / name).convert("RGB")


def moved(img: Image.Image, rotate=0.0, dx=0, dy=0, zoom=1.0) -> Image.Image:
    """The image as if the camera had been pushed."""
    w, h = img.size
    img = img.rotate(
        rotate, Image.Resampling.BICUBIC, translate=(dx, dy), fillcolor=(90, 90, 90)
    )
    if zoom != 1.0:
        cw, ch = int(w / zoom), int(h / zoom)
        left, top = (w - cw) // 2, (h - ch) // 2
        img = img.crop((left, top, left + cw, top + ch)).resize((w, h))
    return img


@pytest.mark.parametrize("name", EXPECTED)
def test_reads_main_screen(name):
    reading = read_display(image(name))
    assert reading.status is Status.OK
    assert reading.lines[1].startswith("▶Temperatur")
    assert parse(reading) == EXPECTED[name]


@pytest.mark.parametrize(
    "movement",
    [
        {"rotate": 5},
        {"rotate": -8},
        {"dx": -100, "dy": -200},
        {"zoom": 0.7},
        {"rotate": 4, "dx": 60, "dy": -80, "zoom": 1.1},
    ],
)
def test_finds_moved_display(movement):
    name = "running_71.7C.jpg"
    reading = read_display(moved(image(name), **movement))
    assert parse(reading) == EXPECTED[name]


@pytest.mark.parametrize(
    "movement", [{"dx": 300}, {"dy": 250}, {"zoom": 1.4}, {"rotate": 25}]
)
def test_display_partly_outside(movement):
    reading = read_display(moved(image("running_71.7C.jpg"), **movement))
    assert reading.status is Status.NOT_VISIBLE
    assert parse(reading) is None


def test_no_display():
    reading = read_display(Image.new("RGB", (1920, 1080), (100, 100, 100)))
    assert reading.status is Status.NOT_FOUND
    assert parse(reading) is None


@pytest.mark.parametrize("name", SUNLIT)
def test_finds_display_in_sunlight(name):
    assert find_window(np.asarray(image(name)))[0] is Status.OK


@pytest.mark.parametrize("name", SUNLIT)
def test_reads_in_sunlight_from_earlier_grid(name):
    grid = read_display(image("dark_71.6C.jpg")).grid
    boiler = parse(read_display(image(name), grid))
    assert (boiler.temperature, boiler.oxygen, boiler.feed_pulse) == SUNLIT[name]


def test_out_of_focus():
    assert parse(read_display(image("out_of_focus.jpg"))) is None


def test_hint_is_used_when_close():
    first = read_display(image("running_72.4C.jpg"))
    again = read_display(image("running_71.7C.jpg"), first.grid)
    assert parse(again) == EXPECTED["running_71.7C.jpg"]


def test_values_use_field_alphabet():
    reading = read_display(image("running_72.4C.jpg"))
    # The "t" of "Drift" is no digit, so it is unclear in a value field
    assert reading.text(0, 14, 20, "0123456789%. ") == "?  34%"
